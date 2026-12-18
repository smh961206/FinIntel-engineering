"""只读查看 Fake ASR 的异常和恢复候选，绝不派发任务或读媒体文件。"""

from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import Select, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentRun,
    MediaHold,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database
from finintel.runtime.service import TaskRuntime

from .checkpoint import KEY, verify_response
from .persistence import Input, _media


class ReviewItem(BaseModel):
    model_config = ConfigDict(frozen=True)
    task_id: UUID
    state: str
    issues: tuple[str, ...]


class ReviewPage(BaseModel):
    model_config = ConfigDict(frozen=True)
    items: tuple[ReviewItem, ...]
    next_cursor: UUID | None


async def _reconciled_id(db: AsyncSession, latest: TaskAttempt | None, spec: Input) -> UUID | None:
    """仅核对最新一次失败或失联尝试的 Fake 对账凭据。"""
    if not latest or latest.state not in ("FAILED", "LOST") or not latest.ended_at:
        return None
    ids = (
        await db.scalars(
            select(UsageLedger.id)
            .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
            .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
            .where(
                AgentRun.task_attempt_id == latest.id,
                AgentRun.agent_kind == "asr",
                AgentRun.state == "UNKNOWN_EXTERNAL",
                AgentRun.finished_at.is_not(None),
                AgentRun.input_manifest == spec.model_dump(mode="json"),
                AgentRun.model_snapshot.contains({"signature": spec.signature, "simulated": True}),
                UsageReservation.state == "settled",
                UsageReservation.request_key.startswith(f"asr:{latest.id}:"),
                UsageLedger.entry_key == UsageReservation.request_key + ":reconcile",
                UsageLedger.provider == "fake",
                UsageLedger.quality == "reconciled",
                UsageLedger.usage.contains({"simulated": True, "real_supplier_spend": False}),
            )
            .limit(2)
        )
    ).all()
    return ids[0] if len(ids) == 1 else None


async def _issues(db: AsyncSession, task: Task) -> tuple[str, ...]:
    spec = Input.model_validate(task.input_manifest["semantic_inputs"])
    if (
        spec.content_id != task.content_id
        or spec.signature != task.input_manifest["config_signature"]
    ):
        return ("INPUT_INVALID",)
    held = await db.scalar(
        select(MediaHold.id).where(
            MediaHold.task_id == task.id,
            MediaHold.artifact_id == spec.artifact_id,
            MediaHold.reason == "asr",
            MediaHold.released_at.is_(None),
        )
    )
    approved = task.result_manifest.get("asr_resend_ledger_id")
    has_approval = "asr_resend_ledger_id" in task.result_manifest
    if has_approval and (task.state != "QUEUED" or KEY in task.result_manifest):
        return ("RESEND_LEDGER_INVALID",)
    if task.state == "SUCCESS":
        return ("HOLD_RETAINED",) if held else ()

    terminal = task.state in ("FAILED", "CANCELLED", "PARTIAL_SUCCESS")
    issues: list[str] = []
    if not held and not terminal:
        issues.append("HOLD_MISSING")
    if held:
        try:
            content, _ = await _media(db, spec.artifact_id, spec.audio)
            if content != spec.content_id:
                issues.append("MEDIA_MISMATCH")
        except ValueError:
            issues.append("MEDIA_MISMATCH")
    if task.state == "WAITING_BUDGET":
        issues.append("BUDGET_WAIT")
    if task.control != "none":
        issues.append("CONTROLLED")
    if terminal and held:
        issues.append("TERMINAL_HOLD")

    latest = await db.scalar(
        select(TaskAttempt)
        .where(TaskAttempt.task_id == task.id)
        .order_by(TaskAttempt.attempt_no.desc())
        .limit(1)
    )
    if task.state == "RUNNING":
        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        if (
            not latest
            or latest.state != "RUNNING"
            or not latest.lease_expires_at
            or latest.lease_expires_at <= now
        ):
            issues.append("LEASE_EXPIRED")
        # 正常执行中的 submitted 是过渡态。
        return tuple(issues)

    pending = await db.scalar(
        select(UsageReservation.id)
        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(TaskAttempt.task_id == task.id, UsageReservation.state.in_(("submitted", "unknown")))
    )
    if pending:
        issues.append("UNKNOWN_COST")
    if has_approval:
        proof = await _reconciled_id(db, latest, spec)
        if pending or not proof or str(proof) != approved:
            issues.append("RESEND_LEDGER_INVALID")
    rows = (
        await db.execute(
            select(TaskAttempt, AgentRun, UsageReservation, UsageLedger)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(TaskAttempt.task_id == task.id, UsageLedger.quality == "reported")
            .limit(2)
        )
    ).all()
    if not rows:
        if KEY in task.result_manifest:
            issues.append("CHECKPOINT_UNSETTLED")
        elif not pending and TaskRuntime.asr_resend_required(task):
            if await TaskRuntime.reconciliation_required(db, task):
                issues.append("UNKNOWN_COST")
            elif await _reconciled_id(db, latest, spec):
                issues.append("RESEND_REVIEW")
            else:
                issues.append("RESEND_LEDGER_INVALID")
        elif not issues and task.state == "RETRY_WAITING":
            issues.append("RETRY_WAIT")
        return tuple(issues)

    if KEY not in task.result_manifest:
        issues.append("CHECKPOINT_MISSING")
    elif len(rows) != 1 or not latest:
        issues.append("CHECKPOINT_INVALID")
    elif task.state != "QUEUED":
        attempt, run, reservation, ledger = rows[0]
        try:
            verify_response(task, latest, attempt, run, reservation, ledger, recovering=True)
        except (TypeError, ValueError, KeyError, AttributeError):
            issues.append("CHECKPOINT_INVALID")
        else:
            exists = await db.scalar(
                select(TranscriptSegment.id).where(
                    TranscriptSegment.content_id == spec.content_id,
                    TranscriptSegment.part_no == 1,
                    (TranscriptSegment.sequence_no == spec.sequence_no)
                    | (TranscriptSegment.artifact_id == spec.artifact_id),
                )
            )
            if (
                not issues
                and not exists
                and task.state == "RETRY_WAITING"
                and latest.state == "LOST"
                and run.state == "VALIDATED"
                and run.finished_at
                and not TaskRuntime.asr_resend_required(task)
            ):
                issues.append("REPLAY_READY")
            else:
                issues.append("REPLAY_BLOCKED")
    return tuple(issues)


def _fake_tasks() -> Select[Task]:
    return select(Task).where(
        Task.kind == "live_segment.asr",
        Task.input_manifest["runtime_handler"].as_string() == "live_asr",
        Task.input_manifest["semantic_inputs"]["signature"]
        .as_string()
        .startswith("pcm16-v1:fake:"),
    )


async def review_asr(
    database: Database, *, after: UUID | None = None, limit: int = 32
) -> ReviewPage:
    """游标指向最后检查的任务。即使当前页无异常，仍可能有下一页。"""
    if not 1 <= limit <= 100:
        raise ValueError("分页大小应为 1 至 100")
    query = _fake_tasks().order_by(Task.id).limit(limit + 1)
    if after:
        query = query.where(Task.id > after)
    result = []
    async with database.session() as db, db.begin():
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        tasks = (await db.scalars(query)).all()
        for task in tasks[:limit]:
            try:
                issues = await _issues(db, task)
            except (TypeError, ValueError, KeyError, AttributeError):
                issues = ("INPUT_INVALID",)
            if issues:
                result.append(ReviewItem(task_id=task.id, state=task.state, issues=issues))
    return ReviewPage(
        items=tuple(result), next_cursor=tasks[limit - 1].id if len(tasks) > limit else None
    )
