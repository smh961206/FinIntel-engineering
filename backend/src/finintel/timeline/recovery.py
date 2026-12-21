"""只对同一输入、已结算的失败增量生成原文摘录，不再次调用模型。"""

from dataclasses import replace
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.service import TaskDraft, TaskRuntime


async def recoverable(db: AsyncSession, draft: TaskDraft) -> UUID | None:
    source = await db.scalar(
        select(Task).where(
            Task.idempotency_key == draft.idempotency_key(),
            Task.state == "FAILED",
            Task.kind == "live.topics",
            Task.content_id == draft.content_id,
            Task.control_reason.in_(("ANALYSIS_FAILED", "PUBLICATION_FAILED")),
        )
    )
    if not source:
        return None
    rows = (
        await db.execute(
            select(
                UsageReservation.state,
                UsageLedger.quality,
                AgentRun.state,
                TaskAttempt.attempt_no,
                AgentRun.agent_kind,
            )
            .select_from(TaskAttempt)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(TaskAttempt.task_id == source.id, UsageReservation.state != "released")
        )
    ).all()
    if not rows or any(
        state != "settled" or quality not in ("reported", "reconciled") or code != "PT-003"
        for state, quality, _, _, code in rows
    ):
        return None
    # 发布回滚会保守标记副作用未知。只在最后一次已有校验结果和完整账单时，
    # 允许另建纯本地摘录任务。原任务保持对账标记，仍禁止外部重发。
    if source.control_reason == "PUBLICATION_FAILED":
        last = await db.scalar(
            select(func.max(TaskAttempt.attempt_no)).where(TaskAttempt.task_id == source.id)
        )
        if not any(state == "VALIDATED" and number == last for _, _, state, number, _ in rows):
            return None
    elif await TaskRuntime.reconciliation_required(db, source):
        return None
    return source.id


def excerpt_draft(draft: TaskDraft, failed: UUID) -> TaskDraft:
    return replace(
        draft,
        external_side_effects=False,
        semantic_inputs={
            **draft.semantic_inputs,
            "excerpt_after": str(failed),
            "excerpt_revision": "packet-gap-v2",
        },
    )
