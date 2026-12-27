"""单个整场任务内部的检查点编排。"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, cast
from uuid import UUID

from finintel.ai.errors import ProviderNotFound
from finintel.ai.models import AgentOutcomeKind
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from . import edition
from .analysis import AnalysisHandler, Plan
from .final_coalesce import final_timeline_entries
from .final_policy import FINAL_TIMELINE_POLICY
from .final_store import publish_report, rebuild_timeline_entries
from .hierarchy import SummaryNode, next_transcript_node, node_count
from .summary_view import partial_summary
from .transcript_final import (
    WORKFLOW,
    FrozenInput,
    ReplayReport,
    assemble_report,
    freeze_report,
    ready_coverage,
    transcript_page_payload,
    validate_page,
    validate_summary,
    windows,
)

WORKFLOW_STATE = "whole-session-parallel-v1"


class _Deferred(Exception):
    def __init__(self, state: TaskState, reason: str) -> None:
        super().__init__(reason)
        self.state = state
        self.reason = reason


class _Truncated(Exception):
    pass


class _SiblingStopped(RuntimeError):
    """另一分支已经失败或等待，本分支没有新的失败原因。"""


def _branch_error(results: Sequence[object]) -> BaseException | None:
    """两层并发都等兄弟步骤收尾。未决外呼优先，普通等待不能覆盖实际故障。"""
    errors = [item for item in results if isinstance(item, BaseException)]
    for error in errors:
        if isinstance(error, WorkerExecutionError) and error.side_effect_state in (
            "unknown",
            "submitted",
        ):
            return error
    for error in errors:
        if not isinstance(error, (_Deferred, _SiblingStopped)):
            return error
    return next((e for e in errors if isinstance(e, _Deferred)), errors[0] if errors else None)


class _Slots:
    """整场任务最多两个模型名额；时间轴活动时为它保留一个名额。"""

    def __init__(self) -> None:
        self._condition = asyncio.Condition()
        self._used = 0
        self._summary_used = 0
        self._timeline_active = True

    async def acquire(self, lane: str) -> None:
        async with self._condition:
            while self._used >= 2 or (
                lane == "summary" and self._timeline_active and self._summary_used >= 1
            ):
                await self._condition.wait()
            self._used += 1
            if lane == "summary":
                self._summary_used += 1

    async def release(self, lane: str) -> None:
        async with self._condition:
            self._used -= 1
            if lane == "summary":
                self._summary_used -= 1
            self._condition.notify_all()

    async def timeline_finished(self) -> None:
        async with self._condition:
            self._timeline_active = False
            self._condition.notify_all()


@dataclass(frozen=True)
class _Step:
    output: dict[str, Any]
    run_id: str


def _saved_steps(workflows: dict[str, Any], digest: str) -> dict[str, _Step]:
    state = workflows.get(WORKFLOW_STATE) or {}
    if state.get("digest") not in (None, digest):
        raise TaskSuperseded("整场检查点摘要不一致")
    steps: dict[str, _Step] = {}
    for key, value in (state.get("steps") or {}).items():
        if value.get("digest") != digest:
            raise TaskSuperseded("整场步骤检查点摘要不一致")
        steps[key] = _Step(dict(value["output"]), str(value["run_id"]))
    return steps


class WholeSessionRunner:
    def __init__(
        self,
        handler: AnalysisHandler,
        context: ExecutionContext,
        spec: dict[str, Any],
    ) -> None:
        self.handler = handler
        self.stack = handler.stack
        self.context = context
        self.spec = spec
        self.session = UUID(str(spec["session_id"]))
        self.content: UUID | None = None
        self.base: UUID | None = UUID(str(spec["base"])) if spec.get("base") else None
        self.frozen: FrozenInput | None = None
        self.steps: dict[str, _Step] = {}
        self.timeline_outputs: list[dict[str, Any]] = []
        self.timeline_ready = asyncio.Event()
        self.abort = asyncio.Event()
        self._timeline_error: BaseException | None = None
        self._slots = _Slots()

    def _draft(self, code: str, *, page: int = 0) -> TaskDraft:
        assert self.frozen is not None
        assert self.content is not None
        return TaskDraft(
            kind="live.summary",
            queue="batch_analysis",
            workflow_key=WORKFLOW,
            workflow_version="1",
            scope_key=str(self.session),
            node_id=code,
            content_id=self.content,
            handler="live.analysis",
            semantic_inputs={
                "session_id": str(self.session),
                "code": code,
                "digest": self.frozen.digest,
                "page": page,
                "base": str(self.base) if self.base else None,
                "source_mode": WORKFLOW_STATE,
            },
            config_signature="whole-session-checkpointed-v1",
            external_side_effects=True,
        )

    async def _prepare(self) -> None:
        versions = self.context.manifest.get("report_prompt_versions")
        if not isinstance(versions, dict):
            raise ValueError("整场任务缺少冻结提示词版本")

        def version_ids(value: object) -> tuple[UUID, UUID, UUID]:
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise ValueError("整场任务提示词版本无效")
            first, second, third = (UUID(str(item)) for item in value)
            return first, second, third

        rebuild = await self.stack.prompts.historical_snapshot(
            "PT-004", version_ids(versions.get("PT-004"))
        )
        summary = await self.stack.prompts.historical_snapshot(
            "PT-010", version_ids(versions.get("PT-010"))
        )
        frozen = await freeze_report(
            self.stack, self.session, rebuild=rebuild, summary=summary, recheck=True
        )
        if frozen.digest != self.spec.get("digest"):
            raise TaskSuperseded("下播总结输入已变化")
        async with self.stack.runtime.database.session() as db:
            content = await self.handler.allowed(db, self.session, False)
        if content is None:
            raise TaskSuperseded("下播总结授权已变化")
        self.content = content
        self.frozen = frozen
        current = await self.context.runtime.get_task(self.context.claim.task_id)
        resume = self.context.manifest.get("resume_workflows")
        inherited = _saved_steps(resume, frozen.digest) if isinstance(resume, dict) else {}
        persisted = _saved_steps(current.task.result_manifest.get("workflows") or {}, frozen.digest)
        # 首次恢复可能只落盘了部分继承页，后续尝试还可能已经完成了新页。
        if any(inherited[key] != persisted[key] for key in inherited.keys() & persisted.keys()):
            raise TaskSuperseded("同一整场步骤的检查点来源或输出冲突")
        self.steps = {**inherited, **persisted}
        await self.context.runtime.resume_workflow(self.context.claim, WORKFLOW_STATE)
        for key, step in inherited.items():
            if key in persisted:
                continue
            await self.context.runtime.save_workflow_checkpoint(
                self.context.claim,
                WORKFLOW_STATE,
                key,
                {
                    "digest": frozen.digest,
                    "output": step.output,
                    "run_id": step.run_id,
                },
                progress=len(self.steps) / max(1, self._total_steps()),
            )

    def _manifest_workflow(self) -> dict[str, object]:
        assert self.frozen is not None
        return {
            "digest": self.frozen.digest,
            "steps": {
                key: {
                    "digest": self.frozen.digest,
                    "output": step.output,
                    "run_id": step.run_id,
                }
                for key, step in self.steps.items()
            },
            "inflight": [],
        }

    async def _authority(self) -> None:
        self.context.lease.check()
        assert self.frozen is not None
        assert self.content is not None
        async with self.stack.runtime.database.session() as db:
            if await ready_coverage(db, self.session, frozen=True) != self.frozen.coverage:
                raise TaskSuperseded("下播覆盖已变化")

    def _total_steps(self) -> int:
        assert self.frozen is not None
        pages = len(windows(self.frozen.coverage))
        phases = (
            3
            if "专题版 v1.2" in self.frozen.summary.task.body
            and len(self.frozen.coverage.lines) > 3
            else 2
        )
        return pages + node_count(pages) + phases + 1

    async def _checkpoint(self, key: str, step: _Step) -> None:
        assert self.frozen is not None
        self.steps[key] = step
        progress = len(self.steps) / max(1, self._total_steps())
        await self.context.runtime.save_workflow_checkpoint(
            self.context.claim,
            WORKFLOW_STATE,
            key,
            {
                "digest": self.frozen.digest,
                "output": step.output,
                "run_id": step.run_id,
            },
            progress=progress,
        )

    async def _step(
        self,
        key: str,
        plan: Plan,
        *,
        validate: Any,
        restore: bool = False,
        lane: str = "summary",
    ) -> _Step:
        if saved := self.steps.get(key):
            return saved
        await self._authority()
        request = await plan.request(self.stack, self.context, self.handler.pilot)

        async def before_send() -> None:
            self.context.lease.check()

        await self._slots.acquire(lane)
        try:
            await self.context.runtime.begin_workflow_step(self.context.claim, WORKFLOW_STATE, key)
            result = await self.stack.runtime.run(
                request,
                self.context.claim,
                authority_check=self._authority,
                before_send=before_send,
                frozen_snapshot=plan.snapshot,
            )
        except ProviderNotFound as error:
            await self.context.runtime.abort_workflow_step(
                self.context.claim, WORKFLOW_STATE, key, side_effect_state="none"
            )
            raise _Deferred(TaskState.WAITING_AUTH, "analysis_model_unavailable") from error
        finally:
            await self._slots.release(lane)
        if result.trace.cost_unknown:
            raise WorkerExecutionError(
                "UNKNOWN_EXTERNAL_EFFECT",
                "内部模型调用费用未知，需先对账",
                retryable=False,
                side_effect_state="unknown",
            )
        if result.kind == AgentOutcomeKind.WAITING_BUDGET:
            await self.context.runtime.abort_workflow_step(
                self.context.claim, WORKFLOW_STATE, key, side_effect_state="none"
            )
            raise _Deferred(TaskState.WAITING_BUDGET, result.reason or "budget_waiting")
        if result.kind == AgentOutcomeKind.WAITING_AUTH:
            await self.context.runtime.abort_workflow_step(
                self.context.claim, WORKFLOW_STATE, key, side_effect_state="none"
            )
            raise _Deferred(TaskState.WAITING_AUTH, result.reason or "analysis_model_unavailable")
        if (
            result.kind != AgentOutcomeKind.VALIDATED
            or not result.output
            or result.trace.simulated_cost
        ):
            await self.context.runtime.abort_workflow_step(
                self.context.claim, WORKFLOW_STATE, key, side_effect_state="confirmed"
            )
            if request.task_code == "PT-010" and "finish_reason=length" in (result.reason or ""):
                raise _Truncated
            raise WorkerExecutionError(
                "ANALYSIS_FAILED",
                (result.reason or "分析未通过校验").strip()[:200],
                retryable=result.kind == AgentOutcomeKind.RETRYABLE_FAILURE,
                side_effect_state="confirmed",
            )
        output = result.output
        if restore:
            output = edition.restore(output, request.envelope)
        validate(output)
        saved = _Step(output, str(result.trace.agent_run_id))
        await self._checkpoint(key, saved)
        return saved

    def _timeline_plan(self, index: int) -> Plan:
        assert self.frozen is not None
        return Plan(
            self._draft("PT-004", page=index),
            self.frozen.rebuild,
            cast(UUID, self.content),
            frozen=self.frozen,
            base=self.base,
            page_index=index,
        )

    async def _timeline(self) -> None:
        try:
            assert self.frozen is not None
            pages = windows(self.frozen.coverage)
            for index, _lines in enumerate(pages):
                if self.abort.is_set():
                    raise _SiblingStopped("另一分支已停止")

                def validate(output: dict[str, Any], index: int = index) -> None:
                    assert self.frozen is not None
                    validate_page(
                        self.stack, self.frozen.rebuild, self.frozen.coverage, pages[index], output
                    )

                step = await self._step(
                    f"timeline.page.{index}",
                    self._timeline_plan(index),
                    validate=validate,
                    lane="timeline",
                )
                self.timeline_outputs.append(step.output)
            entries = final_timeline_entries(
                self.frozen.coverage,
                tuple(self.timeline_outputs),
                policy=FINAL_TIMELINE_POLICY,
            )
            publish_key = "timeline.publish"
            if publish_key not in self.steps:

                async def publish(db: Any) -> UUID:
                    assert self.frozen is not None
                    assert self.content is not None
                    if (
                        await ready_coverage(db, self.session, lock=True, frozen=True)
                        != self.frozen.coverage
                    ):
                        raise TaskSuperseded("下播覆盖已变化")
                    if (
                        await self.handler.allowed(db, self.session, False, lock=True)
                        != self.content
                    ):
                        raise TaskSuperseded("下播总结授权已变化")
                    version = await rebuild_timeline_entries(
                        db,
                        self.frozen.coverage,
                        entries,
                        UUID(self.steps[f"timeline.page.{len(pages) - 1}"].run_id),
                    )
                    if version is None:
                        raise ValueError("无法发布最终时间轴")
                    return version

                version = await self.context.runtime.local_write_with_authority(
                    self.context.claim, publish
                )
                await self._checkpoint(
                    publish_key,
                    _Step(
                        {"version_id": str(version)},
                        self.steps[f"timeline.page.{len(pages) - 1}"].run_id,
                    ),
                )
        except BaseException as error:
            self._timeline_error = error
            raise
        finally:
            await self._slots.timeline_finished()
            self.timeline_ready.set()

    async def _summary_page(self, index: int, node: SummaryNode) -> _Step:
        assert self.frozen is not None

        def validate(output: dict[str, Any]) -> None:
            assert self.frozen is not None
            validate_summary(
                self.stack,
                self.frozen.summary,
                self.frozen.coverage,
                node.lines,
                node.payload,
                output,
            )

        plan = Plan(
            self._draft("PT-010", page=index),
            self.frozen.summary,
            cast(UUID, self.content),
            frozen=self.frozen,
            base=self.base,
            node=node,
        )
        return await self._step(f"summary.page.{index}", plan, validate=validate, lane="summary")

    async def _editions(self, root: SummaryNode, chapters: tuple[dict[str, Any], ...]) -> _Step:
        assert self.frozen is not None
        tasks: dict[str, Any] = {}
        truncated: set[str] = set()
        final: _Step | None = None
        while final is None:
            step = edition.plan_edition(
                self.frozen,
                self._draft("PT-010"),
                root,
                chapters,
                tasks,
                truncated,
            )
            draft = step.pending.job
            node = step.pending.node
            phase = str(draft.semantic_inputs["edition"])
            key = f"summary.edition.{phase}"
            if saved := self.steps.get(key):
                if phase != edition.DETAIL:
                    tasks[draft.idempotency_key()] = SimpleNamespace(
                        state=TaskState.SUCCESS.value,
                        result_manifest={"output": saved.output, "run_id": saved.run_id},
                    )
                    continue
                final = _Step(
                    edition.combined(cast(dict[str, Any], step.overview), saved.output),
                    saved.run_id,
                )
                break

            def validate(output: dict[str, Any], node: SummaryNode = node) -> None:
                assert self.frozen is not None
                edition.validate_edition(output, node)
                validate_summary(
                    self.stack,
                    self.frozen.summary,
                    self.frozen.coverage,
                    node.lines,
                    node.payload,
                    output,
                )

            plan = Plan(
                draft,
                self.frozen.summary,
                cast(UUID, self.content),
                frozen=self.frozen,
                base=self.base,
                node=node,
                chapters=chapters,
                overview=step.overview,
            )
            try:
                saved = await self._step(key, plan, validate=validate, restore=True)
            except _Truncated as error:
                truncated.add(draft.idempotency_key())
                if draft.semantic_inputs.get("compact"):
                    raise WorkerExecutionError(
                        "SUMMARY_TRUNCATED",
                        "精简总结仍达到输出上限",
                        retryable=False,
                        side_effect_state="confirmed",
                    ) from error
                continue
            if phase != edition.DETAIL:
                tasks[draft.idempotency_key()] = SimpleNamespace(
                    state=TaskState.SUCCESS.value,
                    result_manifest={"output": saved.output, "run_id": saved.run_id},
                )
                continue
            final = _Step(
                edition.combined(cast(dict[str, Any], step.overview), saved.output), saved.run_id
            )
        return final

    async def _summary(self) -> tuple[ReplayReport, str]:
        assert self.frozen is not None
        coverage = self.frozen.coverage
        pages = windows(coverage)
        saved: list[dict[str, Any]] = []
        if len(pages) > 1:

            async def leaf(index: int) -> _Step:
                if self.abort.is_set():
                    raise _SiblingStopped("另一分支已停止")
                node = SummaryNode(
                    pages[index],
                    transcript_page_payload(coverage, pages[index]),
                    False,
                )
                return await self._summary_page(index, node)

            leaves = await asyncio.gather(
                *(leaf(index) for index in range(len(pages))), return_exceptions=True
            )
            error = _branch_error(leaves)
            if error is not None:
                raise error
            saved.extend(cast(_Step, item).output for item in leaves)
            while True:
                if self.abort.is_set():
                    raise _SiblingStopped("另一分支已停止")
                node = next_transcript_node(self.frozen.coverage, tuple(saved))
                if node.root:
                    break
                index = len(saved)
                key = f"summary.node.{index}"

                def validate(output: dict[str, Any], node: SummaryNode = node) -> None:
                    assert self.frozen is not None
                    validate_summary(
                        self.stack,
                        self.frozen.summary,
                        self.frozen.coverage,
                        node.lines,
                        node.payload,
                        output,
                    )

                plan = Plan(
                    self._draft("PT-010", page=index),
                    self.frozen.summary,
                    cast(UUID, self.content),
                    frozen=self.frozen,
                    base=self.base,
                    node=node,
                )
                saved.append((await self._step(key, plan, validate=validate)).output)
        else:
            node = next_transcript_node(self.frozen.coverage, ())

        await self.timeline_ready.wait()
        if self._timeline_error is not None:
            raise self._timeline_error
        if self.abort.is_set():
            raise _SiblingStopped("另一分支已停止")
        final = await self._editions(node, tuple(saved[: len(pages)]))
        assert self.frozen is not None
        report = await assemble_report(
            self.stack,
            self.frozen,
            tuple(self.timeline_outputs),
            final.output,
            tuple(saved[: len(pages)]),
        )
        return report, final.run_id

    async def execute(self) -> ExecutionOutcome:
        await self._prepare()
        assert self.frozen is not None

        async def guarded(callback: Any) -> Any:
            try:
                return await callback()
            except BaseException:
                self.abort.set()
                self.timeline_ready.set()
                raise

        timeline = asyncio.create_task(guarded(self._timeline))
        summary = asyncio.create_task(guarded(self._summary))
        results = await asyncio.gather(timeline, summary, return_exceptions=True)
        error = _branch_error(results)
        if isinstance(error, _Deferred):
            return ExecutionOutcome(
                error.state,
                {
                    "wait_reason": error.reason,
                    "workflows": {WORKFLOW_STATE: self._manifest_workflow()},
                },
            )
        if error is not None:
            raise error
        report, final_run = cast(tuple[ReplayReport, str], results[1])
        assert self.content is not None

        async def promote(db: Any, task: Any) -> dict[str, object]:
            if await self.handler.allowed(db, self.session, False, lock=True) != self.content:
                raise TaskSuperseded("下播总结授权已变化")
            return await publish_report(db, report, self.base, task.id, UUID(final_run))

        state = TaskState.PARTIAL_SUCCESS if partial_summary(report) else TaskState.SUCCESS
        return ExecutionOutcome(
            state,
            {"workflows": {WORKFLOW_STATE: self._manifest_workflow()}},
            publish=promote,
        )
