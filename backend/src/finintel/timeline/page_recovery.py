"""只提取已结算、通过当前整页校验的历史主题，不复用旧场次覆盖率。"""

from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.bootstrap import AIStack
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation

from .transcript_final import FrozenInput, validate_page, windows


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
