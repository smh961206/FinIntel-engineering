"""任务中心的关注状态。与删除、放弃媒体、重做和实际交付完全分离。"""

from dataclasses import dataclass
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import Nullable, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentRun,
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    Setting,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database
from finintel.history import visible
from finintel.live_health import reconciliation_clause
from finintel.live_policy import LIVE_REVIEW_KINDS
from finintel.runtime.exception_receipts import REVIEW_KEY, receipts
from finintel.runtime.ledger_usage import reservation_runs
from finintel.runtime.models import ExceptionStatus
from finintel.runtime.task_delivery import recovered_failure_clause
from finintel.runtime.task_reconciliation import CLOSURE_KEY, classifications
from finintel.task_stages import STAGE_LABELS, task_stage


@dataclass(frozen=True)
class Review:
    status: ExceptionStatus
    archived: bool = False
    tag: str | None = None


def _prompt_failure(task: Task) -> bool:
    failure = task.result_manifest.get("failure")
    return (
        task.kind in LIVE_REVIEW_KINDS.values()
        and task.control_reason in ("PROMPT_REVIEW_INCOMPLETE", "PROMPT_REVIEW_SOURCE_UNAVAILABLE")
        and isinstance(failure, dict)
        and failure.get("code") == task.control_reason
        and failure.get("side_effect_state") in ("not_sent", "confirmed")
        and not task.result_manifest.get("manual_reconciliation_required")
    )


async def _verified_prompts(db: AsyncSession, tasks: list[Task]) -> set[UUID]:
    """已发送必须有回报账本。逐项核对直接及工具调用，未发送可无预留。"""
    prompts = {
        t.id: t.result_manifest["failure"]["side_effect_state"] for t in tasks if _prompt_failure(t)
    }
    if not prompts:
        return set()
    blocked = set(
        await db.scalars(
            select(TaskAttempt.task_id)
            .outerjoin(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .where(
                TaskAttempt.task_id.in_(prompts.keys()),
                TaskAttempt.ended_at.is_(None)
                | (AgentRun.state.in_(("RUNNING", "UNKNOWN_EXTERNAL")))
                | (AgentRun.id.is_not(None) & AgentRun.finished_at.is_(None)),
            )
        )
    )
    rows = await db.execute(
        select(TaskAttempt.task_id, UsageReservation.state, Nullable(UsageLedger.quality))
        .select_from(reservation_runs())
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(TaskAttempt.task_id.in_(prompts.keys()))
    )
    reported = set()
    for key, state, quality in rows:
        if state == "released" and quality is None:
            continue
        if state == "settled" and quality == "reported":
            reported.add(key)
        else:
            blocked.add(key)
    return {
        key
        for key, side in prompts.items()
        if key not in blocked and (side == "confirmed") == (key in reported)
    }


def reviewable(task: Task) -> bool:
    return (
        task.state == "FAILED"
        and task.content_id is not None
        and (
            task_stage(task.kind, task.input_manifest) in STAGE_LABELS
            or _prompt_failure(task)
            or task_stage(task.kind, task.input_manifest) == "legacy.final_timeline"
            or (
                task.kind == "prompt.test.rebuild"
                and task.control_reason == "PROMPT_REVIEW_SOURCE_UNAVAILABLE"
            )
        )
    )


async def read_reviews(
    db: AsyncSession, tasks: list[Task], uncertain: set[UUID], recovered: set[UUID]
) -> dict[UUID, Review]:
    failed = [t for t in tasks if reviewable(t)]
    if not failed:
        return {}
    verified = await _verified_prompts(db, failed)
    failed = [t for t in failed if not _prompt_failure(t) or t.id in verified]
    if not failed:
        return {}
    ids = [t.id for t in failed]
    ended = set(
        await db.scalars(
            select(LiveSession.content_id).where(
                LiveSession.content_id.in_([t.content_id for t in failed]),
                LiveSession.state.in_(("CLOSED", "INTERRUPTED")),
            )
        )
    )
    # 提示词重建属于辅助任务，仅已删除直播的旧输入不可用时允许归档。
    # 始终保留已归档记录的撤销入口，不改变五阶段统计范围。
    rebuilds = [
        t.content_id for t in failed if t.kind == "prompt.test.rebuild" and t.content_id in ended
    ]
    deleted = (
        set(
            await db.scalars(
                select(LiveSession.content_id).where(
                    LiveSession.content_id.in_(rebuilds),
                    ~visible("live", LiveSession.id),
                    LiveSession.state.in_(("CLOSED", "INTERRUPTED")),
                )
            )
        )
        if rebuilds
        else set()
    )
    legacy_ids = [
        t.id for t in failed if task_stage(t.kind, t.input_manifest) == "legacy.final_timeline"
    ]
    if legacy_ids:
        verified = set(
            await db.scalars(
                select(receipts.c.task_id).where(
                    receipts.c.task_id.in_(legacy_ids), receipts.c.finding == "LOCAL_FAILURE"
                )
            )
        )
        failed = [t for t in failed if t.id not in legacy_ids or t.id in verified]
    markers = {
        r.key: r.value
        for r in await db.scalars(
            select(Setting).where(Setting.key.in_([REVIEW_KEY + str(i) for i in ids]))
        )
    }
    pending = (
        set(
            await db.scalars(
                select(receipts.c.task_id).where(
                    receipts.c.task_id.in_(ids), receipts.c.finding == "DELIVERED_PENDING"
                )
            )
        )
        if uncertain
        else set()
    )
    lost = (
        set(
            await db.scalars(
                select(MediaHold.task_id)
                .join(MediaArtifact, MediaArtifact.id == MediaHold.artifact_id)
                .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
                .where(
                    MediaHold.task_id.in_(ids),
                    MediaHold.reason == "asr",
                    MediaArtifact.released_at.is_not(None),
                    MediaBlob.state == "deleted",
                    MediaBlob.deleted_at.is_not(None),
                )
            )
        )
        if any(t.kind == "live_segment.asr" for t in failed)
        else set()
    )
    result = {}
    for t in failed:
        if t.id in uncertain:
            result[t.id] = Review("DELIVERED_PENDING" if t.id in pending else "REVIEW_REQUIRED")
        elif t.id in recovered:
            result[t.id] = Review("RECOVERED")
        else:
            marker = markers.get(REVIEW_KEY + str(t.id), {})
            archived = marker.get("revision") == t.revision and marker.get("archived") is True
            if t.kind == "prompt.test.rebuild" and t.content_id not in deleted and not archived:
                continue
            token = marker.get("token", "new")
            status: ExceptionStatus = "SOURCE_LOST" if t.id in lost else "REPROCESS"
            result[t.id] = Review(
                status,
                archived,
                f'"review-{t.id}-{t.revision}-{status}-{token}"' if t.content_id in ended else None,
            )
    return result


async def review_exception(
    database: Database, key: UUID, archived: bool, match: str, *, manual: bool = False
) -> None:
    async with database.session() as db, db.begin():
        if manual:
            await change_closure(db, key, archived, match)
        else:
            await change_review(db, key, archived, match)


async def change_closure(db: AsyncSession, key: UUID, closed: bool, match: str) -> None:
    """仅改变关注状态。沿用任务行锁并在取得锁后重新核对账本和版本。"""
    revision = await db.scalar(
        select(Task.revision).where(Task.id == key, visible("task", Task.id)).with_for_update()
    )
    if revision is None:
        raise HTTPException(404, "任务不存在")
    case = (
        await db.execute(select(classifications).where(classifications.c.task_id == key))
    ).one_or_none()
    if case is None or not case.tag or case.kind not in ("DELIVERY", "CLOSED"):
        raise HTTPException(409, "当前记录不支持人工结案，请刷新后核对费用和交付")
    if case.tag != match:
        raise HTTPException(412, "任务、账单或结案状态已变化，请刷新后再操作")
    before = case.kind == "CLOSED"
    if before == closed:
        return
    name = CLOSURE_KEY + str(key)
    marker = await db.scalar(select(Setting).where(Setting.key == name))
    value = {"closed": closed, "revision": revision, "ledger": case.ledger, "token": str(uuid4())}
    if marker:
        marker.value = value
        marker.updated_at = datetime.now(UTC)
    else:
        db.add(Setting(key=name, value=value))
    db.add(
        AuditLog(
            actor="local",
            operation="task.exception.manual_closure",
            object_id=key,
            changes={**value, "before": before, "status": case.kind},
        )
    )
    await db.flush()


async def change_review(db: AsyncSession, key: UUID, archived: bool, match: str) -> None:
    task = await db.scalar(
        select(Task).where(Task.id == key, visible("task", Task.id)).with_for_update()
    )
    if task is None:
        raise HTTPException(404, "任务不存在")
    if not reviewable(task) or not await db.scalar(
        select(LiveSession.id).where(
            LiveSession.content_id == task.content_id,
            LiveSession.state.in_(("CLOSED", "INTERRUPTED")),
        )
    ):
        raise HTTPException(409, "只可处理已结束直播的失败记录")
    held, recovered = (
        await db.execute(
            select(reconciliation_clause(), recovered_failure_clause())
            .select_from(Task)
            .where(Task.id == key)
        )
    ).one()
    if held or recovered:
        raise HTTPException(409, "任务已恢复或仍待核对，请刷新后查看")
    review = (await read_reviews(db, [task], set(), set())).get(key)
    if review is None or review.tag is None:
        raise HTTPException(409, "当前记录不支持归档，请刷新任务后核对")
    if review.tag != match:
        raise HTTPException(412, "任务或归档状态已变化，请刷新后再操作")
    if review.archived == archived:
        return
    name = REVIEW_KEY + str(key)
    marker = await db.scalar(select(Setting).where(Setting.key == name))
    value = {"archived": archived, "revision": task.revision, "token": str(uuid4())}
    if marker:
        marker.value = value
        marker.updated_at = datetime.now(UTC)
    else:
        db.add(Setting(key=name, value=value))
    db.add(
        AuditLog(
            actor="local",
            operation="task.exception.review",
            object_id=key,
            changes={**value, "before": review.archived, "status": review.status},
        )
    )
