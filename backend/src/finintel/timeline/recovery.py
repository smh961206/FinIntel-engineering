"""失败增量只生成本地原文摘录，不再次调用模型。"""

from collections.abc import Sequence
from dataclasses import replace
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.service import TaskDraft, TaskRuntime


def excerpt_bills_ready(
    rows: Sequence[tuple[str, str | None, str, int, str]], *, publication: bool
) -> bool:
    """已结算且有账单，或分析失败后费用未知，都可以本地摘录。发布失败仍须校验通过。"""
    if not rows or any(code != "PT-003" for _, _, _, _, code in rows):
        return False
    settled = all(
        state == "settled" and quality in ("reported", "reconciled")
        for state, quality, _, _, _ in rows
    )
    unknown = all(state == "unknown" for state, _, _, _, _ in rows)
    if publication:
        return settled
    return settled or unknown


async def recoverable(db: AsyncSession, draft: TaskDraft) -> UUID | None:
    source = await db.scalar(
        select(Task).where(
            Task.idempotency_key == draft.idempotency_key(),
            Task.state == "FAILED",
            Task.kind.in_(("live.topics", "live.analysis")),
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
    publication = source.control_reason == "PUBLICATION_FAILED"
    if not excerpt_bills_ready(list(rows), publication=publication):
        return None
    # 发布回滚会保守标记副作用未知。只在最后一次已有校验结果和完整账单时，
    # 允许另建纯本地摘录任务。原任务保持对账标记，仍禁止外部重发。
    if publication:
        last = await db.scalar(
            select(func.max(TaskAttempt.attempt_no)).where(TaskAttempt.task_id == source.id)
        )
        if not any(state == "VALIDATED" and number == last for _, _, state, number, _ in rows):
            return None
    elif all(
        state == "settled" for state, *_rest in rows
    ) and await TaskRuntime.reconciliation_required(db, source):
        return None
    return source.id


def excerpt_draft(draft: TaskDraft, failed: UUID) -> TaskDraft:
    return replace(
        draft,
        external_side_effects=False,
        semantic_inputs={
            **draft.semantic_inputs,
            "excerpt_after": str(failed),
            "excerpt_revision": "packet-gap-v3",
        },
    )
