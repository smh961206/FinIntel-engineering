"""PT-010 三个独立的业务任务。只有本阶段的请求共用租约和检查点。"""

import asyncio
from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.errors import ProviderNotFound
from finintel.ai.models import AgentOutcomeKind
from finintel.ai.scene_routing import FrozenRoute
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageReservation
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from . import edition
from .analysis import AnalysisHandler, Plan
from .coverage import Coverage, Line
from .final_store import publish_report
from .hierarchy import SummaryNode
from .transcript_final import (
    FrozenInput,
    assemble_report,
    ready_coverage,
    summary_payload,
    transcript_page_payload,
    validate_summary,
)

type Output = dict[str, Any]
WORKFLOW = "summary-v1"


def next_stage(
    draft: TaskDraft, frozen: FrozenInput, base: UUID | None, records: list[Task]
) -> Plan | None:
    tasks = {task.idempotency_key: task for task in records}
    chapters: tuple[Output, ...] = ()
    leaves: tuple[Output, ...] = ()
    overview = None
    runs: list[str] = []
    for stage in ("chapters", "overview", "detail"):
        job = replace(
            draft,
            semantic_inputs={
                **draft.semantic_inputs,
                "summary_stage": stage,
                **(
                    {"edition": "详述" if stage == "detail" else "概览"}
                    if stage != "chapters"
                    else {}
                ),
            },
        )
        task = tasks.get(job.idempotency_key())
        if not task or task.state not in ("SUCCESS", "PARTIAL_SUCCESS"):
            return Plan(
                job,
                frozen.summary,
                frozen.coverage.content_id,
                frozen=frozen,
                base=base,
                chapters=chapters,
                leaf_chapters=leaves,
                overview=overview,
                source_runs=tuple(runs),
            )
        result = task.result_manifest
        if stage == "chapters":
            chapters = tuple(result["chapters"])
            steps = result["workflows"][WORKFLOW]["steps"]
            leaves = tuple(
                steps[f"chapter_page:{i}"]["output"]
                for i in range(sum(key.startswith("chapter_page:") for key in steps))
            )
        elif stage == "overview":
            overview = result["output"]
        runs.extend(result["run_ids"])
    return None


def pack_pages(
    coverage: Coverage, output_limit: int, *, adaptive: bool = False
) -> list[tuple[Line, ...]]:
    """按序装箱，预算包含 JSON、原始锚点、最终稿、引用和固定提示词开销。"""
    pages: list[tuple[Line, ...]] = []
    current: list[Line] = []
    size = 0
    for line in coverage.lines:
        cost = len(line.text.encode()) + len(line.raw_text.encode()) + 320
        gap = current and any(
            g.reason != "CORRECTION_MISSING"
            and g.start_ms < line.start_ms
            and (g.end_ms is None or g.end_ms > current[-1].end_ms)
            for g in coverage.gaps
        )
        if current and (
            gap
            or size + cost > 38000 * 4
            or len(current) >= (500 if adaptive else 32)
            or 300 + (size + cost) // 32 > output_limit
        ):
            pages.append(tuple(current))
            current, size = [], 0
        if cost > 38000 * 4 or 300 + cost // 32 > output_limit:
            raise ValueError("单条逐字稿超过分章预算")
        current.append(line)
        size += cost
    if current:
        pages.append(tuple(current))
    if not pages:
        raise ValueError("缺少最终逐字稿")
    return pages


def navigation(
    coverage: Coverage, chapters: tuple[Output, ...], *, full: bool = False
) -> SummaryNode:
    entries = [
        {
            "heading": ch["title"],
            "summary": ch["brief"],
            "anchor_refs": ch["brief_anchor_refs"],
            "state": "closed",
        }
        for ch in chapters
    ]
    refs = {ref for e in entries for ref in e["anchor_refs"]}
    lines = tuple(line for line in coverage.lines if full or str(line.anchor_id) in refs)
    if not lines or not refs.issubset({str(line.anchor_id) for line in lines}):
        raise ValueError("分章引用已失效")
    payload = summary_payload(coverage, ({"entries": entries, "coverage_notes": []},), lines)
    return SummaryNode(lines, payload, False)


class Waiting(Exception):
    def __init__(self, state: TaskState, reason: str):
        self.state, self.reason = state, reason


class SummaryStage:
    def __init__(self, handler: AnalysisHandler, context: ExecutionContext, plan: Plan):
        assert plan.frozen
        self.handler, self.context, self.plan = handler, context, plan
        self.frozen = plan.frozen
        self.coverage = self.frozen.coverage
        self.route = FrozenRoute.model_validate(context.manifest["chat_policy"]).route
        self.saved: dict[str, Output] = {}
        config = context.runtime.config
        self.width = config.queues.queues["batch_analysis"].concurrency if config else 1

    async def authority(self) -> None:
        self.context.lease.check()
        async with self.handler.stack.runtime.database.session() as db:
            if (
                await self.handler.allowed(db, self.coverage.session_id, False) != self.plan.content
                or await ready_coverage(db, self.coverage.session_id) != self.coverage
            ):
                raise TaskSuperseded("总结授权或冻结输入已变化")

    async def call(self, key: str, node: SummaryNode) -> Output:
        if key in self.saved:
            return dict(self.saved[key]["output"])
        ctx, stack = self.context, self.handler.stack
        await self.authority()
        request = await replace(self.plan, node=node).request(stack, ctx, self.handler.pilot)
        request = request.model_copy(
            update={"extra_metadata": {"request_profile": key.split(":")[0]}}
        )

        async def before_send() -> None:
            await ctx.runtime.begin_workflow_step(ctx.claim, WORKFLOW, key)

        try:
            result = await stack.runtime.run(
                request,
                ctx.claim,
                authority_check=self.authority,
                before_send=before_send,
                frozen_snapshot=self.plan.snapshot,
            )
        except ProviderNotFound as exc:
            raise Waiting(TaskState.WAITING_AUTH, "analysis_model_unavailable") from exc
        if result.trace.cost_unknown:
            raise WorkerExecutionError(
                "UNKNOWN_EXTERNAL_EFFECT",
                "费用未知，须先对账",
                retryable=False,
                side_effect_state="unknown",
            )
        if (
            result.kind != AgentOutcomeKind.VALIDATED
            or not result.output
            or result.trace.simulated_cost
        ):
            await ctx.runtime.abort_workflow_step(
                ctx.claim,
                WORKFLOW,
                key,
                side_effect_state="confirmed" if result.trace.reservation_ids else "none",
            )
            if result.kind == AgentOutcomeKind.WAITING_BUDGET:
                raise Waiting(TaskState.WAITING_BUDGET, result.reason or "budget_waiting")
            if result.kind == AgentOutcomeKind.WAITING_AUTH:
                raise Waiting(TaskState.WAITING_AUTH, "analysis_model_unavailable")
            raise WorkerExecutionError(
                "ANALYSIS_FAILED",
                result.reason or "总结校验失败",
                retryable=result.kind == AgentOutcomeKind.RETRYABLE_FAILURE,
                retry_after_seconds=result.retry_after_seconds,
                side_effect_state="confirmed",
            )
        output = result.output
        if "edition" in node.payload:
            output = edition.restore(output, request.envelope)
            edition.validate_edition(output, node)
        validate_summary(stack, self.plan.snapshot, self.coverage, node.lines, node.payload, output)
        if key.startswith("chapter_page:"):
            cited = {ref for section in output["sections"] for ref in section["anchor_refs"]}
            if cited != {str(line.anchor_id) for line in node.lines}:
                raise ValueError("分章引用未覆盖本页完整原文")
        checkpoint: Output = {
            "digest": self.frozen.digest,
            "run_id": str(result.trace.agent_run_id),
            "output": output,
        }
        await ctx.runtime.save_workflow_checkpoint(ctx.claim, WORKFLOW, key, checkpoint)
        self.saved[key] = checkpoint
        return output

    async def layer(self, profile: str, nodes: list[SummaryNode]) -> tuple[Output, ...]:
        outputs: list[Output] = []
        for start in range(0, len(nodes), self.width):
            batch = await asyncio.gather(
                *(
                    self.call(f"{profile}:{i}", nodes[i])
                    for i in range(start, min(start + self.width, len(nodes)))
                ),
                return_exceptions=True,
            )
            # 所有兄弟都写完检查点后才释放租约；未知费用优先于预算等待。
            for value in batch:
                if isinstance(value, WorkerExecutionError) and value.side_effect_state == "unknown":
                    raise value
            for value in batch:
                if isinstance(value, BaseException):
                    raise value
                outputs.append(value)
        return tuple(outputs)

    async def chapters(self) -> tuple[Output, ...]:
        pages = pack_pages(
            self.coverage,
            self.route.resolve("chapter_page").max_tokens,
            adaptive=self.route.adaptive_pages,
        )
        chapters = await self.layer(
            "chapter_page",
            [
                SummaryNode(lines, transcript_page_payload(self.coverage, lines), False)
                for lines in pages
            ],
        )
        level = 0
        while not fits(navigation(self.coverage, chapters)):
            level += 1
            groups: list[SummaryNode] = []
            start = 0
            while start < len(chapters):
                end = start + 1
                limit = self.route.resolve("chapter_merge").max_tokens
                while (
                    end < len(chapters)
                    and (end - start + 1) * 180 + 300 <= limit
                    and fits(navigation(self.coverage, chapters[start : end + 1]))
                ):
                    end += 1
                groups.append(navigation(self.coverage, chapters[start:end]))
                start = end
            if len(groups) >= len(chapters):
                raise ValueError("归并预算不足")
            chapters = await self.layer(f"chapter_merge:{level}", groups)
        return chapters

    def detail_source(self, full: SummaryNode, topics: list[Output]) -> SummaryNode:
        if fits(full):
            return full
        # 长场在一次详述内优先带齐所选主题的完整分章，不只截取被引用的单句。
        refs = {ref for item in topics for ref in item["anchor_refs"]}
        evidence: set[str] = set()
        for chapter in self.plan.leaf_chapters:
            anchors = {ref for section in chapter["sections"] for ref in section["anchor_refs"]}
            if not anchors.isdisjoint(refs):
                evidence.update(anchors)
        lines = tuple(line for line in self.coverage.lines if str(line.anchor_id) in evidence)
        if not lines or not refs.issubset(evidence):
            raise ValueError("主题缺少完整分章依据")
        return SummaryNode(lines, transcript_page_payload(self.coverage, lines), True)

    def editions(self, stage: str) -> list[SummaryNode]:
        chapters = self.plan.chapters
        full = navigation(self.coverage, chapters, full=True)
        outline = self.plan.overview["sections"] if self.plan.overview else []
        groups = [(full, outline)]
        if stage == "overview":
            if self.route.resolve("overview").max_tokens < 300 + 2 * 180:
                raise ValueError("概览预算不足以同时返回综述和补充")
            if not fits(full):
                groups = [(navigation(self.coverage, chapters), outline)]
        if stage == "detail":
            limit = self.route.resolve("detail").max_tokens
            capacity = (limit - 300) // 360
            source = self.detail_source(full, outline)
            groups = [(source, outline)]
            if not fits(source) or len(outline) > capacity:
                if not self.route.split_detail or capacity < 1:
                    raise ValueError("详述预计超限，须调整已发布预算或启用主题拆分")
                groups = []
                start = 0
                while start < len(outline):
                    end = min(len(outline), start + capacity)
                    while end > start:
                        topics = outline[start:end]
                        source = self.detail_source(full, topics)
                        if fits(source):
                            groups.append((source, topics))
                            break
                        end -= 1
                    if end == start:
                        raise ValueError("主题原文超出单次输入预算")
                    start = end
        nodes = []
        for group, topics in groups:
            payload = {
                **group.payload,
                "edition": "概览" if stage == "overview" else edition.DETAIL,
                "outline": [{"heading": s["heading"], "text": s["text"]} for s in topics],
                "chapters": [e["summary"] for e in group.payload["timeline"]],
            }
            nodes.append(SummaryNode(group.lines, payload, True))
        return nodes

    async def execute(self) -> ExecutionOutcome:
        ctx = self.context
        stage = str(self.plan.draft.semantic_inputs["summary_stage"])
        task = (await ctx.runtime.get_task(ctx.claim.task_id)).task
        state = task.result_manifest.get("workflows", {}).get(WORKFLOW, {})
        self.saved = dict(state.get("steps", {}))
        completed = [UUID(step["run_id"]) for step in self.saved.values()]
        async with ctx.runtime.database.session() as db:
            unresolved = await db.scalar(
                select(UsageReservation.id)
                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                .where(
                    TaskAttempt.task_id == task.id,
                    UsageReservation.state.in_(("reserved", "submitted", "unknown"))
                    | ((UsageReservation.state == "settled") & AgentRun.id.not_in(completed)),
                )
                .limit(1)
            )
        if state.get("inflight") or unresolved:
            raise WorkerExecutionError(
                "UNKNOWN_EXTERNAL_EFFECT",
                "存在未确认请求",
                retryable=False,
                side_effect_state="unknown",
            )
        if any(step["digest"] != self.frozen.digest for step in self.saved.values()):
            raise ValueError("检查点输入摘要不匹配")
        report = None
        chapters: tuple[Output, ...] = ()
        try:
            if stage == "chapters":
                chapters = await self.chapters()
                output = chapters[0]
            else:
                parts = await self.layer(stage, self.editions(stage))
                output = parts[0]
                for part in parts[1:]:
                    output = edition.combined(output, part)
                if stage == "detail":
                    assert self.plan.overview
                    output = edition.combined(self.plan.overview, output)
                    self.handler.stack.validator.validate_output(
                        output,
                        schema=self.plan.snapshot.task.output_schema
                        or self.handler.stack.resources.schema(
                            self.plan.snapshot.template.output_schema
                        ),
                    )
                    report = await assemble_report(
                        self.handler.stack, self.frozen, (), output, self.plan.leaf_chapters
                    )
        except Waiting as wait:
            return ExecutionOutcome(wait.state, {"wait_reason": wait.reason})
        runs = [step["run_id"] for step in self.saved.values()]

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if (
                task.input_manifest != ctx.manifest
                or task.content_id != self.plan.content
                or await self.handler.allowed(db, self.coverage.session_id, False, lock=True)
                != self.plan.content
                or await ready_coverage(db, self.coverage.session_id, lock=True) != self.coverage
            ):
                raise ValueError("总结发布基线已变化")
            result: dict[str, object] = {
                "workflows": task.result_manifest["workflows"],
                "run_ids": runs,
                "source_runs": list(self.plan.source_runs),
                "run_id": runs[-1],
            }
            if report:
                result.update(
                    await publish_report(db, report, self.plan.base, task.id, UUID(runs[-1]))
                )
            else:
                result.update(output=output, chapters=list(chapters))
            return result

        return ExecutionOutcome(
            TaskState.PARTIAL_SUCCESS if report and self.coverage.partial else TaskState.SUCCESS,
            {},
            publish=promote,
        )


def fits(node: SummaryNode) -> bool:
    size = sum(len(line.text.encode()) + len(line.raw_text.encode()) + 320 for line in node.lines)
    size += sum(
        len(e["summary"].encode()) + len(e["heading"].encode()) + 100
        for e in node.payload["timeline"]
    )
    return len(node.lines) <= 500 and size <= 38000 * 4
