"""从任务主键沿外键读取 Fake ASR 的证据，不从响应中获取关联标识。"""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, text

from finintel.db.models import AgentRun, MediaHold, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.db.session import Database

from .checkpoint import KEY
from .persistence import Input
from .review import ReviewItem, _fake_tasks, _issues


class AttemptEvidence(BaseModel):
    model_config = ConfigDict(frozen=True)
    attempt_id: UUID
    attempt_no: int
    state: str
    run_id: UUID | None
    reservation_id: UUID | None
    reservation_state: str | None
    ledger_id: UUID | None
    ledger_quality: str | None


class HoldEvidence(BaseModel):
    model_config = ConfigDict(frozen=True)
    hold_id: UUID
    artifact_id: UUID
    released: bool


class Evidence(ReviewItem):
    resend_ledger_id: UUID | None
    attempts: tuple[AttemptEvidence, ...]
    holds: tuple[HoldEvidence, ...]
    checkpoint: Literal["ABSENT", "UNCHECKED", "VERIFIED", "INVALID"]


async def inspect_asr(database: Database, task_id: UUID) -> Evidence:
    """账本允许追加对账条目，逐条展示并保留未提交的尝试。"""
    async with database.session() as db, db.begin():
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        task = await db.scalar(_fake_tasks().where(Task.id == task_id))
        if not task:
            raise ValueError("任务不在离线核查范围")
        spec = Input.model_validate(task.input_manifest["semantic_inputs"])
        issues = await _issues(db, task)
        if "INPUT_INVALID" in issues:
            raise ValueError("输入归属无效")
        attempts = []
        rows = await db.execute(
            select(TaskAttempt, AgentRun, UsageReservation, UsageLedger)
            .outerjoin(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .outerjoin(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(TaskAttempt.task_id == task_id)
            .order_by(
                TaskAttempt.attempt_no,
                AgentRun.id,
                UsageReservation.id,
                UsageLedger.created_at,
                UsageLedger.id,
            )
        )
        for attempt, run, reservation, ledger in rows:
            if run and (
                run.agent_kind != "asr"
                or run.input_manifest != task.input_manifest["semantic_inputs"]
                or run.model_snapshot.get("signature") != spec.signature
                or run.model_snapshot.get("simulated") is not True
            ):
                raise ValueError("运行归属无效")
            attempts.append(
                AttemptEvidence(
                    attempt_id=attempt.id,
                    attempt_no=attempt.attempt_no,
                    state=attempt.state,
                    run_id=run.id if run else None,
                    reservation_id=reservation.id if reservation else None,
                    reservation_state=reservation.state if reservation else None,
                    ledger_id=ledger.id if ledger else None,
                    ledger_quality=ledger.quality if ledger else None,
                )
            )
        holds = await db.scalars(
            select(MediaHold)
            .where(
                MediaHold.task_id == task_id,
                MediaHold.artifact_id == spec.artifact_id,
                MediaHold.reason == "asr",
            )
            .order_by(MediaHold.id)
        )
        checkpoint: Literal["ABSENT", "UNCHECKED", "VERIFIED", "INVALID"]
        if KEY not in task.result_manifest:
            checkpoint = "ABSENT"
        elif "CHECKPOINT_INVALID" in issues:
            checkpoint = "INVALID"
        elif "REPLAY_READY" in issues or "REPLAY_BLOCKED" in issues:
            checkpoint = "VERIFIED"
        else:
            checkpoint = "UNCHECKED"
        return Evidence(
            task_id=task.id,
            state=task.state,
            issues=issues,
            resend_ledger_id=(
                None
                if "RESEND_LEDGER_INVALID" in issues
                else task.result_manifest.get("asr_resend_ledger_id")
            ),
            attempts=tuple(attempts),
            holds=tuple(
                HoldEvidence(
                    hold_id=h.id, artifact_id=h.artifact_id, released=h.released_at is not None
                )
                for h in holds
            ),
            checkpoint=checkpoint,
        )
