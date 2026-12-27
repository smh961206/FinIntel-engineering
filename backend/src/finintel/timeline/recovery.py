"""失败增量只生成本地原文摘录，不再次调用模型。"""

from collections.abc import Sequence
from dataclasses import replace
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import (
    AgentRun,
    RecordingRun,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.runtime.service import TaskDraft, TaskRuntime

from .delta import Batch


def topic_digest(batch: Batch, versions: Sequence[str]) -> str:
    """保留原任务键。模板或录制换代后仍须重新核对当前输入。"""
    return canonical_sha256({"batch": batch.model_dump(mode="json"), "versions": list(versions)})


def topic_window_hash(batch: Batch) -> str:
    """只用于跨任务核账。保留场次、基线、有序锚点、校对版本和实体快照。"""
    return canonical_sha256(batch.model_dump(mode="json", exclude={"fence"}))


async def pending_topic_sources(db: AsyncSession, draft: TaskDraft, batch: Batch) -> set[UUID]:
    """查同一业务窗口其他任务的未决预留。本任务的首轮、修复轮和重发批准单独核验。"""
    spec = Task.input_manifest["semantic_inputs"]
    rows = await db.execute(
        select(
            Task.id,
            Task.input_manifest["topic_window_hash"].astext,
            spec["digest"].astext,
            AgentRun.input_manifest["prompt_version_ids"],
        )
        .select_from(Task)
        .join(TaskAttempt, TaskAttempt.task_id == Task.id)
        .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .where(
            Task.content_id == draft.content_id,
            Task.kind.in_(("live.topics", "live.analysis")),
            Task.idempotency_key != draft.idempotency_key(),
            spec["code"].astext == "PT-003",
            spec["session_id"].astext == str(batch.session_id),
            spec["base"].astext.is_not_distinct_from(batch.delta["base_version_ref"]),
            AgentRun.agent_kind == "PT-003",
            UsageReservation.state.in_(("reserved", "submitted", "unknown")),
        )
    )
    window = topic_window_hash(batch)
    matches: set[UUID] = set()
    fences: set[int] | None = None
    for task_id, saved, digest, versions in rows:
        if saved is not None:
            if saved == window:
                matches.add(task_id)
            continue
        # 旧任务只保存了含录制 fence 和提示词版本的完整摘要。运行清单中的
        # fence 属于 Worker 尝试，须从同场录制历史取值，不能按场次直接合并。
        if fences is None:
            fences = set(
                await db.scalars(
                    select(RecordingRun.fence).where(RecordingRun.session_id == batch.session_id)
                )
            )
            fences.add(batch.fence)
        if not isinstance(versions, list) or len(versions) != 3:
            raise ValueError("旧主题未决请求缺少提示词版本，无法核对窗口")
        if any(
            topic_digest(batch.model_copy(update={"fence": fence}), versions) == digest
            for fence in fences
        ):
            matches.add(task_id)
    return matches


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


async def recoverable(
    db: AsyncSession, draft: TaskDraft, *, source_id: UUID | None = None
) -> UUID | None:
    source = await db.scalar(
        select(Task).where(
            Task.id == source_id if source_id else Task.idempotency_key == draft.idempotency_key(),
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


async def topic_draft(db: AsyncSession, draft: TaskDraft, batch: Batch) -> TaskDraft | None:
    """同键沿用原恢复规则。换键遇到未决费用时只允许经复核的本地摘录。"""
    failed = await recoverable(db, draft)
    if failed:
        return excerpt_draft(draft, failed)
    pending = await pending_topic_sources(db, draft, batch)
    if not pending:
        return draft
    if len(pending) == 1:
        failed = await recoverable(db, draft, source_id=next(iter(pending)))
        if failed:
            return excerpt_draft(draft, failed)
    return None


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
