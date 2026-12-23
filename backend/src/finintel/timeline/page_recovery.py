"""只提取已结算、通过当前整页校验的历史主题，不复用旧场次覆盖率。"""

from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.bootstrap import AIStack
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.runtime.service import TaskDraft

from .transcript_final import FrozenInput, validate_page, windows

PAGE_REVISION = "close-v1"
PAGE_FAILURES = ("INVALID_ANALYSIS", "ANALYSIS_FAILED", "PUBLICATION_FAILED")


async def reusable_pages(
    db: AsyncSession, stack: AIStack, frozen: FrozenInput
) -> dict[int, dict[str, Any]]:
    coverage = frozen.coverage
    rows = await db.execute(
        select(Task, AgentRun, UsageReservation.state, UsageLedger.quality)
        .join(TaskAttempt, TaskAttempt.task_id == Task.id)
        .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
        .where(
            Task.content_id == coverage.content_id,
            Task.kind == "live.summary",
            Task.input_manifest["semantic_inputs"]["session_id"].astext == str(coverage.session_id),
            Task.input_manifest["semantic_inputs"]["code"].astext == "PT-004",
            UsageReservation.state != "released",
        )
        .order_by(Task.created_at.desc())
    )
    pages = windows(coverage)
    result = {}
    route = None
    for task, run, state, quality in rows:
        spec = task.input_manifest["semantic_inputs"]
        if spec["digest"] == frozen.digest:
            # 当前任务已有单独的费用检查，不把 before_send 中自己的预留当作历史欠账。
            continue
        if state != "settled" or quality not in ("reported", "reconciled"):
            raise ValueError("旧主题窗口尚未核实结算")
        if spec.get("base") or run.state != "VALIDATED" or run.agent_kind != "PT-004":
            continue
        if route is None:
            route = stack.providers.registration_for_role("live_analysis")
        if (
            not route.provider_config_id
            or str(run.provider_config_id) != route.provider_config_id
            or run.model_snapshot.get("model_id") != route.model_id
            or run.model_snapshot.get("config_version") != route.config_version
            or run.model_snapshot.get("runtime_revision") != route.runtime_revision
        ):
            continue
        index = spec["page"]
        if task.state != "SUCCESS" or index in result or not 0 <= index < len(pages):
            continue
        lines = pages[index]
        versions = sorted(
            {
                str(key)
                for line in lines
                for key in (line.raw_version_id, line.corrected_version_id)
                if key
            }
        )
        if (
            run.input_manifest.get("input_version_ids") != versions
            or run.input_manifest.get("prompt_version_ids")
            != [str(v.id) for v in frozen.rebuild.versions]
            or task.result_manifest.get("run_id") != str(run.id)
        ):
            continue
        try:
            validate_page(stack, frozen.rebuild, coverage, lines, task.result_manifest["output"])
        except (ValueError, KeyError, TypeError):
            continue
        result[index] = task.result_manifest
    return result


def page_revision_draft(draft: TaskDraft, failed: UUID) -> TaskDraft:
    return replace(
        draft,
        semantic_inputs={
            **draft.semantic_inputs,
            "page_revision": PAGE_REVISION,
            "page_after": str(failed),
        },
    )


def page_excerpt_draft(draft: TaskDraft, failed: UUID) -> TaskDraft:
    return replace(
        draft,
        external_side_effects=False,
        semantic_inputs={
            **draft.semantic_inputs,
            "page_revision": PAGE_REVISION,
            "page_excerpt_after": str(failed),
        },
    )


def successful_page(tasks: dict[str, Task], draft: TaskDraft) -> Task | None:
    prior = tasks.get(draft.idempotency_key())
    if prior and prior.state == "SUCCESS":
        return prior
    page = draft.semantic_inputs.get("page")
    digest = draft.semantic_inputs.get("digest")
    for task in tasks.values():
        spec = task.input_manifest.get("semantic_inputs") or {}
        if (
            task.state == "SUCCESS"
            and spec.get("code") == "PT-004"
            and spec.get("page") == page
            and spec.get("digest") == digest
            and ("page_after" in spec or "page_excerpt_after" in spec)
        ):
            return task
    return prior


async def settled_page_failure(db: AsyncSession, task: Task) -> bool:
    if (
        task.state != "FAILED"
        or task.kind not in ("live.summary", "live.analysis")
        or task.control_reason not in PAGE_FAILURES
        or (task.input_manifest.get("semantic_inputs") or {}).get("code") != "PT-004"
    ):
        return False
    rows = (
        await db.execute(
            select(UsageReservation.state, UsageLedger.quality)
            .select_from(TaskAttempt)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(TaskAttempt.task_id == task.id, UsageReservation.state != "released")
        )
    ).all()
    failure = (task.result_manifest or {}).get("failure")
    if (
        task.control_reason == "INVALID_ANALYSIS"
        and isinstance(failure, dict)
        and failure.get("code") == "INVALID_ANALYSIS"
        and failure.get("side_effect_state") == "none"
        and all(state == "released" for state, _quality in rows)
    ):
        # 本地输入/覆盖校验在首次模型运行前失败时不产生费用。修正宿主缺陷后
        # 用新任务身份恢复一次，不能复用已终止的失败幂等键。
        return True
    settled = bool(rows) and all(
        state == "settled" and quality in ("reported", "reconciled") for state, quality in rows
    )
    if not settled:
        return False
    if task.control_reason == "PUBLICATION_FAILED":
        latest_state = await db.scalar(
            select(AgentRun.state)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .where(TaskAttempt.task_id == task.id)
            .order_by(TaskAttempt.attempt_no.desc())
            .limit(1)
        )
        return latest_state == "VALIDATED"
    return True


async def recover_page_draft(db: AsyncSession, draft: TaskDraft) -> TaskDraft:
    original = await db.scalar(select(Task).where(Task.idempotency_key == draft.idempotency_key()))
    if original is None or original.state != "FAILED":
        return draft
    if original.control_reason == "PUBLICATION_FAILED":
        return (
            page_excerpt_draft(draft, original.id)
            if await settled_page_failure(db, original)
            else draft
        )
    revision = page_revision_draft(draft, original.id)
    revised = await db.scalar(
        select(Task).where(Task.idempotency_key == revision.idempotency_key())
    )
    if revised is None:
        return revision if await settled_page_failure(db, original) else draft
    if revised.state != "FAILED":
        return revision
    if await settled_page_failure(db, revised):
        return page_excerpt_draft(draft, revised.id)
    return revision
