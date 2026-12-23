"""对当前冻结报告执行单阶段重算，保留旧报告并复用已发布的主题引用。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.errors import AIError, ProviderNotFound
from finintel.ai.models import AgentOutcomeKind
from finintel.db.models import AgentRun, Document, Task, TaskAttempt, UsageReservation
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from .analysis import AnalysisHandler, Plan
from .final_store import current, publish_report, rebuild_timeline
from .hierarchy import SummaryNode
from .transcript_final import (
    ReplayReport,
    assemble_report,
    freeze_report,
    ready_coverage,
    summary_payload,
    validate_summary,
)


class ManualReport(AnalysisHandler):
    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        if not context.manifest.get("manual_live"):
            return await super().execute(context)
        try:
            return await self._manual(context)
        except ProviderNotFound:
            return ExecutionOutcome(
                TaskState.WAITING_AUTH, {"wait_reason": "analysis_model_unavailable"}
            )
        except (ValueError, KeyError, AIError) as exc:
            raise WorkerExecutionError(
                "INVALID_ANALYSIS",
                "重算范围、配置或证据不匹配",
                retryable=False,
                side_effect_state="none",
            ) from exc

    async def _manual(self, context: ExecutionContext) -> ExecutionOutcome:
        spec = context.manifest["semantic_inputs"]
        if not isinstance(spec, dict):
            raise ValueError("缺少独立重算范围")
        session = self.session(UUID(str(spec["session_id"])))
        base = UUID(str(spec["report"]))
        topics = context.task_kind == "live.topics"
        task = (await context.runtime.get_task(context.claim.task_id)).task
        cid = task.content_id
        if not cid or not task.rerun_of_task_id or task.kind not in ("live.summary", "live.topics"):
            raise ValueError("重算任务不匹配")

        async def check(db: AsyncSession, lock: bool = False) -> tuple[ReplayReport, UUID]:
            context.lease.check()
            if await self.allowed(db, session, topics, lock=lock) != cid:
                raise ValueError("场次准入变化")
            _, head = await current(db, session, cid, lock=lock)
            if (
                not head
                or head.id != base
                or not head.agent_run_id
                or head.input_hash != spec["digest"]
            ):
                raise ValueError("总结基线变化")
            old = ReplayReport.model_validate(
                {k: head.payload[k] for k in ReplayReport.model_fields}
            )
            if old.coverage != await ready_coverage(db, session, lock=lock):
                raise ValueError("覆盖变化")
            if topics:
                q = select(Document.current_version_id).where(
                    Document.content_id == cid,
                    Document.kind == "timeline",
                    Document.state == "active",
                )
                if str(await db.scalar(q.with_for_update() if lock else q)) != spec["timeline"]:
                    raise ValueError("时间轴基线已变化")
            return old, head.agent_run_id

        async with context.runtime.database.session() as db:
            old, _ = await check(db)
            if await db.scalar(
                select(UsageReservation.id)
                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                .where(TaskAttempt.task_id == task.id, UsageReservation.state != "released")
                .limit(1)
            ):
                raise WorkerExecutionError(
                    "ANALYSIS_PRIOR_USAGE",
                    "请先核对费用",
                    retryable=False,
                    side_effect_state="unknown",
                )
        if topics:

            async def local(db: AsyncSession, locked: Task) -> dict[str, object]:
                report, run = await check(db, True)
                version = await rebuild_timeline(db, report, run)
                if not version:
                    raise ValueError("无法替换人工时间轴")
                return {"result_version_ids": [str(version)]}

            return ExecutionOutcome(TaskState.SUCCESS, {}, publish=local)
        frozen = await freeze_report(self.stack, session)
        if frozen.digest != old.input_hash:
            raise ValueError("提示词或输入变化")
        finals = ({"entries": list(old.timeline), "coverage_notes": list(old.coverage_notes)},)
        node = SummaryNode(
            old.coverage.lines, summary_payload(old.coverage, finals, old.coverage.lines), True
        )
        draft = TaskDraft(
            kind=task.kind,
            queue="batch_analysis",
            workflow_key="live_summary",
            workflow_version="1",
            scope_key=str(session),
            node_id="PT-010",
            semantic_inputs=spec,
            config_signature=str(context.manifest["config_signature"]),
        )
        plan = Plan(
            draft,
            frozen.summary,
            cid,
            frozen=frozen,
            finals=finals,
            node=node,
            base=base,
            chapters=old.chapters,
        )
        request = await plan.request(self.stack, context, self.pilot)

        async def before_send() -> None:
            async with context.runtime.database.session() as db:
                await check(db)
            await context.runtime.record_side_effect_state(context.claim, "submitted")

        async def authority() -> None:
            context.lease.check()

        result = await self.stack.runtime.run(
            request,
            context.claim,
            authority_check=authority,
            before_send=before_send,
            frozen_snapshot=frozen.summary,
        )
        if result.kind == AgentOutcomeKind.WAITING_BUDGET:
            return ExecutionOutcome(TaskState.WAITING_BUDGET, {"wait_reason": "budget_waiting"})
        if (
            result.kind != AgentOutcomeKind.VALIDATED
            or not result.output
            or result.trace.simulated_cost
            or result.trace.cost_unknown
        ):
            raise WorkerExecutionError(
                "ANALYSIS_FAILED",
                "总结未通过验证或费用待核对",
                retryable=False,
                side_effect_state="unknown" if result.trace.cost_unknown else "none",
            )
        validate_summary(
            self.stack, frozen.summary, old.coverage, node.lines, node.payload, result.output
        )
        report = await assemble_report(self.stack, frozen, finals, result.output, old.chapters)

        async def promote(db: AsyncSession, locked: Task) -> dict[str, object]:
            await check(db, True)
            return await publish_report(db, report, base, locked.id, result.trace.agent_run_id)

        return ExecutionOutcome(
            TaskState.PARTIAL_SUCCESS if report.coverage.partial else TaskState.SUCCESS,
            {},
            publish=promote,
        )
