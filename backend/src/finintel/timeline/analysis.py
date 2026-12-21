"""单场授权的实时增量与独立下播重建，扫描和执行都从本场重新装配输入。"""

from dataclasses import dataclass
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.bootstrap import AIStack
from finintel.ai.models import AgentLimits, AgentOutcomeKind, AgentRequest, RunMode
from finintel.ai.prompts import PromptSnapshot
from finintel.ai.resources import canonical_sha256
from finintel.config.models import AnalysisPilot
from finintel.db.models import Content, Creator, LiveSession, PlatformAccount, Task
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from .delta import Batch
from .final_store import current, publish_report
from .generation import prepare
from .live_window import next_window
from .persistence import active_session_content, publish
from .transcript_final import (
    NO_TOOLS,
    WORKFLOW,
    FrozenInput,
    analysis_envelope,
    freeze_report,
    page_payload,
    ready_coverage,
    replay_report,
    summary_payload,
    validate_page,
    windows,
)
from .trigger import covers_increment

KIND = "live.analysis"


async def eligible(db: AsyncSession, session: UUID, *, lock: bool = False) -> UUID | None:
    q = (
        active_session_content(session)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .where(
            Creator.active,
            Creator.archived_at.is_(None),
            PlatformAccount.archived_at.is_(None),
            PlatformAccount.live_enabled,
            LiveSession.room_id == func.coalesce(PlatformAccount.room_id, PlatformAccount.web_rid),
            PlatformAccount.room_binding_state == "VERIFIED",
            LiveSession.creator_id == Creator.id,
            Content.creator_id == Creator.id,
        )
    )
    return await db.scalar(q.with_for_update() if lock else q)


@dataclass(frozen=True)
class Plan:
    draft: TaskDraft
    snapshot: PromptSnapshot
    content: UUID
    batch: Batch | None = None
    frozen: FrozenInput | None = None
    finals: tuple[dict[str, Any], ...] = ()
    base: UUID | None = None

    async def request(
        self, stack: AIStack, ctx: ExecutionContext, pilot: AnalysisPilot
    ) -> AgentRequest:
        cap = (self.content, pilot.limit_cny, pilot.max_calls)
        if self.batch:
            req = await prepare(stack.runtime, ctx, self.batch, simulated=False)
            return req.model_copy(
                update={
                    "model_role": "live_analysis",
                    "analysis_content_cap": cap,
                    "limits": AgentLimits(max_rounds=1),
                }
            )
        assert self.frozen
        coverage = self.frozen.coverage
        code = self.snapshot.template.code
        if code == "PT-004":
            lines = windows(coverage)[len(self.finals)]
            payload = page_payload(lines)
        else:
            lines = coverage.lines
            payload = summary_payload(coverage, self.finals)
        versions = {
            key for line in lines for key in (line.raw_version_id, line.corrected_version_id) if key
        }
        return AgentRequest(
            task_code=code,
            model_role="live_analysis",
            mode=RunMode.PIPELINE,
            envelope=analysis_envelope(self.snapshot, coverage, lines, payload),
            limits=AgentLimits(max_rounds=1, max_input_tokens=46000, max_output_tokens=2500),
            approvals=NO_TOOLS,
            input_version_ids=tuple(sorted(versions)),
            analysis_content_cap=cap,
        )


class AnalysisHandler:
    def __init__(self, stack: AIStack, pilot: AnalysisPilot):
        self.stack = stack
        self.pilot = pilot

    async def plan(self, *, live: bool) -> Plan | None:
        session = self.pilot.session_id
        async with self.stack.runtime.database.session() as db:
            content = await eligible(db, session)
            if not content:
                return None
            window = await next_window(db, session, simulated=False) if live else None
            if not live and await db.scalar(
                select(LiveSession.state).where(LiveSession.id == session)
            ) not in ("FINALIZING", "CLOSED"):
                return None

        def draft(code: str, digest: str, page: int, base: UUID | None) -> TaskDraft:
            return TaskDraft(
                kind=KIND,
                handler=KIND,
                queue="realtime_analysis" if live else "batch_analysis",
                workflow_key="live_timeline" if live else WORKFLOW,
                workflow_version="1",
                scope_key=str(session),
                node_id=code,
                content_id=content,
                semantic_inputs={
                    "session_id": str(session),
                    "code": code,
                    "digest": digest,
                    "page": page,
                    "base": str(base) if base else None,
                },
                config_signature="live-analysis-v1",
                external_side_effects=True,
            )

        if live:
            if not window:
                return None
            batch = window.replay({"base_version_ref": str(window.base) if window.base else None})
            snapshot = await self.stack.prompts.published_snapshot("PT-003")
            digest = canonical_sha256(
                {
                    "batch": batch.model_dump(mode="json"),
                    "versions": [str(v.id) for v in snapshot.versions],
                }
            )
            return Plan(draft("PT-003", digest, 0, window.base), snapshot, content, batch=batch)
        frozen = await freeze_report(self.stack, session)
        if frozen.coverage.content_id != content:
            raise ValueError("场次已变更")
        finals: list[dict[str, Any]] = []
        async with self.stack.runtime.database.session() as db:
            _, head = await current(db, session, content)
            if head and head.input_hash == frozen.digest:
                return None
            base = head.id if head else None
            for i, _ in enumerate(windows(frozen.coverage)):
                job = draft("PT-004", frozen.digest, i, base)
                task = await db.scalar(
                    select(Task).where(Task.idempotency_key == job.idempotency_key())
                )
                if not task or task.state != TaskState.SUCCESS:
                    return Plan(
                        job, frozen.rebuild, content, frozen=frozen, finals=tuple(finals), base=base
                    )
                finals.append(task.result_manifest["output"])
        return Plan(
            draft("PT-010", frozen.digest, len(finals), base),
            frozen.summary,
            content,
            frozen=frozen,
            finals=tuple(finals),
            base=base,
        )

    async def scan(self, runtime: TaskRuntime, *, live: bool) -> UUID | None:
        plan = await self.plan(live=live)
        return (await runtime.create_task(plan.draft)).task.id if plan else None

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        spec = context.manifest["semantic_inputs"]

        async def resolve() -> Plan:
            context.lease.check()
            if context.task_kind != KIND or not isinstance(spec, dict):
                raise ValueError("任务类型错误")
            plan = await self.plan(live=spec.get("code") == "PT-003")
            if not plan or plan.draft.semantic_inputs != spec:
                raise ValueError("场次输入已变化")
            task = (await context.runtime.get_task(context.claim.task_id)).task
            if (
                task.content_id != plan.content
                or task.idempotency_key != plan.draft.idempotency_key()
            ):
                raise ValueError("任务范围不匹配")
            return plan

        async def check() -> None:
            context.lease.check()

        async def before_send() -> None:
            await resolve()

        try:
            plan = await resolve()
            request = await plan.request(self.stack, context, self.pilot)
            result = await self.stack.runtime.run(
                request,
                context.claim,
                authority_check=check,
                before_send=before_send,
                frozen_snapshot=plan.snapshot,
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
                    "分析未通过校验或费用待核对",
                    retryable=False,
                    side_effect_state="unknown" if result.trace.cost_unknown else "none",
                )
            output = result.output
            report = None
            if plan.frozen:
                if request.task_code == "PT-004":
                    coverage = plan.frozen.coverage
                    validate_page(
                        self.stack,
                        plan.snapshot,
                        coverage,
                        windows(coverage)[len(plan.finals)],
                        output,
                    )
                else:
                    report = await replay_report(
                        self.stack, plan.frozen, finals=plan.finals, report=output
                    )
        except (ValueError, KeyError) as exc:
            raise WorkerExecutionError(
                "INVALID_ANALYSIS",
                "场次、配置或证据不匹配",
                retryable=False,
                side_effect_state="none",
            ) from exc
        run = result.trace.agent_run_id

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if (
                task.content_id != plan.content
                or task.input_manifest != context.manifest
                or await eligible(db, self.pilot.session_id, lock=True) != plan.content
            ):
                raise ValueError("发布范围已失效")
            if plan.batch:
                batch = plan.batch.model_copy(update={"delta": output})
                if not covers_increment(batch):
                    raise ValueError("实时主题未覆盖输入")
                version = await publish(db, batch, plan.content, agent_run_id=run, simulated=False)
                return {"result_version_ids": [str(version)]}
            if report:
                return await publish_report(db, report, plan.base, task.id, run)
            if (
                not plan.frozen
                or await ready_coverage(db, self.pilot.session_id, lock=True)
                != plan.frozen.coverage
            ):
                raise ValueError("重建窗口已失效")
            return {"output": output, "run_id": str(run)}

        return ExecutionOutcome(
            TaskState.PARTIAL_SUCCESS if report and report.coverage.partial else TaskState.SUCCESS,
            {},
            publish=promote,
        )
