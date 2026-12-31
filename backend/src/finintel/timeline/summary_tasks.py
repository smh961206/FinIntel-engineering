"""PT-010 三个业务阶段。自动分页、归并和详述分组按请求接续。"""

import asyncio
import re
from collections.abc import Iterator, Set
from dataclasses import replace
from decimal import Decimal
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.errors import ProviderNotFound, SchemaValidationError, SemanticValidationError
from finintel.ai.models import AgentOutcomeKind
from finintel.ai.resources import canonical_sha256
from finintel.ai.runtime import IncompleteChapter
from finintel.ai.scene_routing import FrozenRoute
from finintel.ai.summary_stages import ISSUE_LOCATION, compact_summary_refs, full_chapter_page
from finintel.call_diagnostics import diagnostic
from finintel.chapter_evidence import chapter_hashes, chapter_origin_matches, page_source
from finintel.db.local_retry import local_transaction
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageReservation
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError
from finintel.summary_focus import (
    CONTEXT_POLICY,
    POLICY,
    candidates,
    context_windows,
    focus_entries,
)
from finintel.summary_numbers import TOKEN, numbers, unsupported_fields
from finintel.summary_phases import SYNTHESIS_POLICY

from . import edition
from .analysis import AnalysisHandler, Plan
from .audio_gaps import completion_enabled
from .chapter_receipts import chapter_receipts_match
from .coverage import Coverage, Line
from .excerpt_repair import has_excerpts, update_excerpts
from .final_store import current, publish_report
from .hierarchy import SummaryNode
from .summary_plan import SUMMARY_WORKFLOW
from .summary_view import (
    LOCAL_ASSEMBLY_NOTE,
    LOCAL_CHAPTER_NOTE,
)
from .transcript_final import (
    FrozenInput,
    assemble_report,
    final_transcript_payload,
    ready_coverage,
    summary_payload,
    transcript_page_payload,
    validate_summary,
)

type Output = dict[str, Any]
WORKFLOW = SUMMARY_WORKFLOW
INPUT_BYTES = 38000 * 4
# 为分章导航项留出空间，保证整页也能成为详述的证据单元。
PAGE_BYTES = INPUT_BYTES - 1024
# prompt-input Schema 对单次请求的锚点上限；长场通过分页覆盖 5000+ 个锚点。
MAX_PAGE_ANCHORS = 500


def _check_chapter_runs(steps: dict[str, Output]) -> None:
    """一个已结算运行只能证明一项分章请求，纯本地补全没有运行编号。"""
    seen: set[str] = set()
    for step in steps.values():
        if not isinstance(step, dict):
            raise ValueError("分章检查点损坏")
        run = step.get("run_id")
        if run is None and step.get("local") is True:
            continue
        if not isinstance(run, str) or not run or run in seen:
            raise ValueError("分章检查点运行编号缺失或重复")
        seen.add(run)


def chapter_material(
    task: Task, frozen: FrozenInput | None = None
) -> tuple[tuple[Output, ...], tuple[Output, ...]]:
    """自动接续和人工重算共用已发布的归并结果及有序分页。"""
    result = task.result_manifest
    workflow = result["workflows"][WORKFLOW]
    steps = workflow["steps"]
    keys = {key for key in steps if key.startswith("chapter_page:")}
    digest = task.input_manifest["semantic_inputs"].get("digest")
    if (
        not keys
        or not result.get("chapters")
        or result.get("next_request")
        or workflow.get("inflight")
        or keys != {f"chapter_page:{i}" for i in range(len(keys))}
        or not chapter_origin_matches(task)
        or (frozen and digest != frozen.digest)
    ):
        raise ValueError("分章检查点来源不符、缺页或尚未完成")
    _check_chapter_runs(steps)
    hashes = chapter_hashes(result.get("chapter_plan"), digest)
    if "chapter_plan" in result and (not hashes or len(hashes) != len(keys)):
        raise ValueError("分章检查点未覆盖全部冻结分页")

    # 旧记录沿用原切页，不按今天的配置重新装箱。同页可多次引用，跨页不能重复。
    seen: set[str] = set()
    leaves: list[Output] = []
    for i in range(len(keys)):
        step = steps[f"chapter_page:{i}"]
        if (
            not isinstance(step, dict)
            or page_source(step, digest, hashes[i] if hashes else None) is None
        ):
            raise ValueError("分章检查点来源或引用不完整")
        output = step["output"]
        refs = {r for section in output["sections"] for r in section["anchor_refs"]}
        if not output.get("brief_anchor_refs") or seen.intersection(refs):
            raise ValueError("分章检查点摘要引用缺失或跨页引用重复")
        if frozen:
            page = frozen.coverage.lines[len(seen) : len(seen) + len(refs)]
            if refs != {str(line.anchor_id) for line in page}:
                raise ValueError("分章检查点与冻结原文不一致")
            _check_supplement(step, page)
        seen.update(refs)
        leaves.append(output)
    if frozen and len(seen) != len(frozen.coverage.lines):
        raise ValueError("分章检查点未覆盖全部冻结原文")
    return tuple(result["chapters"]), tuple(leaves)


def chapter_run_ids(task: Task) -> tuple[str, ...]:
    """分章末任务保留全阶段来源；旧任务全部记在 run_ids，本地补全没有新调用。"""
    result = task.result_manifest
    return (*result.get("source_runs", ()), *result["run_ids"])


def automatic_summary(draft: TaskDraft, frozen: FrozenInput, records: list[Task]) -> TaskDraft:
    """按已有首单保留协议。不得因部署而给同一输入另起收费链。"""
    if CONTEXT_POLICY not in frozen.summary.task.body:
        return draft
    scope = draft.semantic_inputs
    protocols = {
        spec.get("synthesis_policy")
        for spec in (task.input_manifest["semantic_inputs"] for task in records)
        if all(spec.get(field) == scope.get(field) for field in ("session_id", "digest", "base"))
    }
    if protocols == {None}:
        return draft
    if protocols - {SYNTHESIS_POLICY}:
        raise ValueError("同一整场输入存在冲突或未知的综合协议")
    return replace(draft, semantic_inputs={**scope, "synthesis_policy": SYNTHESIS_POLICY})


def _local_job(job: TaskDraft, failed: Task) -> TaskDraft:
    return replace(
        job,
        semantic_inputs={**job.semantic_inputs, "recovered_from_task_id": str(failed.id)},
        external_side_effects=False,
        rerun_generation=job.rerun_generation + 1,
    )


def _repair_count(step: Output, digest: str) -> int:
    count = step.get("repair_attempts")
    if type(count) is not int or count not in (0, 1) or step.get("digest") != digest:
        raise ValueError("综合检查点缺少有效的修复次数或冻结输入")
    return count


def _can_continue(task: Task, reported: Set[str]) -> bool:
    """真实失败允许执行尚未发送的后继步骤。对账、丢租约和已有结果只能本地处理。"""
    workflow = task.result_manifest.get("workflows", {}).get(WORKFLOW, {})
    return (
        task.state == "FAILED"
        and task.control_reason in ("ANALYSIS_FAILED", "INVALID_ANALYSIS")
        and task.idempotency_key in reported
        and task.input_manifest.get("external_side_effects") is True
        and not workflow.get("steps")
        and not workflow.get("inflight")
    )


def next_stage(
    draft: TaskDraft,
    frozen: FrozenInput,
    base: UUID | None,
    records: list[Task],
    *,
    settled: set[str],
    reported: Set[str] = frozenset(),
    verified_chapters: tuple[Output, ...] = (),
) -> Plan | None:
    tasks = {task.idempotency_key: task for task in records}
    chapters = leaves = verified_chapters
    if verified_chapters and not (
        draft.semantic_inputs.get("quality_timeline")
        and (
            draft.semantic_inputs.get("quality_batch")
            or (
                draft.semantic_inputs.get("noon_source")
                and draft.semantic_inputs.get("quality_outline_hash")
                and draft.semantic_inputs.get("synthesis_policy") == SYNTHESIS_POLICY
            )
        )
    ):
        raise ValueError("时间轴分章仅用于批准的历史重算")
    overview = None
    runs: list[str] = []
    bounded = draft.semantic_inputs.get("synthesis_policy") == SYNTHESIS_POLICY
    repairs = 0
    failed_overview: str | None = None
    for stage in ("chapters", "overview", "detail"):
        if stage == "chapters" and verified_chapters:
            continue
        job = replace(
            draft,
            semantic_inputs={
                **draft.semantic_inputs,
                "summary_stage": stage,
                **({"failed_overview": failed_overview} if failed_overview else {}),
                **(
                    {"edition": "详述" if stage == "detail" else "概览"}
                    if stage != "chapters"
                    else {}
                ),
            },
        )
        # 旧阶段按原协议收尾。新阶段每次只授权一个请求，前序成功后才创建后继。
        task = tasks.get(job.idempotency_key())
        prior_steps: dict[str, Output] = {}
        if task is None:
            key = "chapter_page:0" if stage == "chapters" else f"{stage}:0"
            root = None
            previous = None
            while True:
                unit = replace(
                    job,
                    semantic_inputs={
                        **job.semantic_inputs,
                        "request_key": key,
                        **(
                            {"repair_available": not repairs}
                            if bounded and stage != "chapters"
                            else {}
                        ),
                        **({"stage_root": root, "previous_task": previous} if root else {}),
                    },
                )
                task = tasks.get(unit.idempotency_key())
                if (
                    bounded
                    and stage == "detail"
                    and task
                    and task.idempotency_key in settled
                    and _can_continue(task, reported)
                ):
                    # 已结算失败只允许本地确认缺项，下一单仍由扫描器独立授权。
                    unit = _local_job(unit, task)
                    unit = replace(
                        unit, semantic_inputs={**unit.semantic_inputs, "continue_detail": True}
                    )
                    task = tasks.get(unit.idempotency_key())
                if (
                    not task
                    or task.state != "SUCCESS"
                    or not task.result_manifest.get("next_request")
                ):
                    job = unit
                    break
                workflow = task.result_manifest["workflows"][WORKFLOW]
                steps = workflow["steps"]
                if key in prior_steps or key not in steps:
                    raise ValueError("总结接续检查点重复或缺失")
                following = task.result_manifest["next_request"]
                if bounded and stage == "detail":
                    step = steps[key]
                    skipped = unit.semantic_inputs.get("recovered_from_task_id")
                    if (
                        set(steps) != {key}
                        or workflow.get("inflight")
                        or step.get("digest") != frozen.digest
                        or not step.get("node_hash")
                        or following != f"detail:{len(prior_steps) + 1}"
                        or (
                            skipped
                            and (
                                step.get("skipped") != skipped
                                or task.result_manifest.get("run_ids")
                                or task.result_manifest.get("source_task_id") != skipped
                                or task.input_manifest.get("external_side_effects") is not False
                            )
                        )
                        or (
                            not skipped
                            and (
                                not step.get("run_id")
                                or step.get("skipped")
                                or task.result_manifest.get("run_ids") != [step["run_id"]]
                            )
                        )
                    ):
                        raise ValueError("详述接续来源与请求不符")
                    repairs = 1 if skipped else repairs + _repair_count(step, frozen.digest)
                    if repairs > 1:
                        raise ValueError("整场综合已超出修复次数")
                if stage == "chapters":
                    run = task.result_manifest.get("run_id")
                    if (
                        set(steps) != {key}
                        or workflow.get("inflight")
                        or not isinstance(steps[key], dict)
                        or steps[key].get("digest") != frozen.digest
                        or not run
                        or steps[key].get("run_id") != run
                        or task.result_manifest.get("run_ids") != [run]
                        or not isinstance(following, str)
                        or following in prior_steps
                        or following == key
                        or (
                            following.startswith("chapter_page:")
                            and following != f"chapter_page:{len(prior_steps) + 1}"
                        )
                    ):
                        raise ValueError("分章接续检查点与本次请求不符")
                prior_steps[key] = steps[key]
                root = root or str(task.id)
                previous = str(task.id)
                key = following
        # 原失败任务保留。仅为已核实结算的同一阶段派发一个无外呼的恢复任务。
        if task and task.state in ("FAILED", "RETRY_WAITING") and task.idempotency_key in settled:
            if bounded and stage == "overview" and _can_continue(task, reported):
                # 概览没有可用结果。只让原定详述读取已验分章，禁止再修复或重发概览。
                failed_overview = str(task.id)
                repairs = 1
                continue
            job = _local_job(job, task)
            task = tasks.get(job.idempotency_key())
        if task and task.state in ("FAILED", "CANCELLED"):
            return None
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
                prior_steps=prior_steps,
            )
        result = task.result_manifest
        if result.get("result_version_ids"):
            return None
        if stage == "chapters":
            chapters, leaves = chapter_material(task, frozen)
            runs.extend(chapter_run_ids(task))
        elif stage == "overview":
            overview = result["output"]
            if bounded:
                workflow = result["workflows"][WORKFLOW]
                step = workflow["steps"]["overview:0"]
                if (
                    set(workflow["steps"]) != {"overview:0"}
                    or workflow.get("inflight")
                    or step.get("output") != overview
                    or not step.get("run_id")
                    or result["run_ids"] != [step["run_id"]]
                ):
                    raise ValueError("概览来源与检查点不符")
                repairs = _repair_count(step, frozen.digest)
            runs.extend(result["run_ids"])
    return None


def pack_pages(coverage: Coverage, output_limit: int) -> list[tuple[Line, ...]]:
    """按序装箱，预算包含 JSON、原始锚点、最终稿、引用和固定提示词开销。"""
    pages: list[tuple[Line, ...]] = []
    current: list[Line] = []
    size = 0
    for line in coverage.lines:
        cost = _line_bytes(line)
        gap = current and any(
            g.reason != "CORRECTION_MISSING"
            and g.start_ms < line.start_ms
            and (g.end_ms is None or g.end_ms > current[-1].end_ms)
            for g in coverage.gaps
        )
        if current and (
            gap
            or size + cost > PAGE_BYTES
            or len(current) >= MAX_PAGE_ANCHORS
            or 300 + (size + cost) // 32 + (len(current) + 1) * 4 > output_limit
        ):
            pages.append(tuple(current))
            current, size = [], 0
        if cost > PAGE_BYTES or 300 + cost // 32 + 4 > output_limit:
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


def overview_node(full: SummaryNode, *, focused: bool, contextual: bool = False) -> SummaryNode:
    """全量可用时不抽样。超限时先保全已校验的分章引用，再补正文和语境。"""
    node = full
    if not fits(full):
        required = {ref for e in full.payload["timeline"] for ref in e["anchor_refs"]}
        selected = {i for i, line in enumerate(full.lines) if str(line.anchor_id) in required}
        if focused:
            texts = [line.text for line in full.lines]
            remaining = min(180, MAX_PAGE_ANCHORS - len(selected))
            budget = min(
                84000,
                INPUT_BYTES
                - 2048
                - _navigation_bytes(full)
                - sum(_line_bytes(full.lines[i]) for i in selected),
            )

            def windows() -> Iterator[range]:
                if contextual:
                    yield from context_windows(texts)
                for center in candidates(texts):
                    yield range(max(0, center - 2), min(len(texts), center + 3))

            for indices in windows():
                if remaining <= 0 or budget <= 0:
                    break
                # 邻句只提供上下文，不合并锚点。按原时间保留停顿及缺口两侧的边界。
                window = set(indices) - selected
                cost = sum(_line_bytes(full.lines[i]) for i in window)
                if len(window) <= remaining and cost <= budget:
                    selected.update(window)
                    remaining -= len(window)
                    budget -= cost
        lines = tuple(full.lines[i] for i in sorted(selected))
        node = SummaryNode(
            lines, {**full.payload, "final_transcript": final_transcript_payload(lines)}, False
        )
    if not focused:
        return node
    extra = focus_entries(
        [line.text for line in node.lines], [str(line.anchor_id) for line in node.lines]
    )
    if not extra:
        return node
    meta = {**node.payload["content_meta"], "focus_policy": POLICY, "focus_groups": len(extra)}
    enriched = replace(
        node,
        payload={
            **node.payload,
            "content_meta": meta,
            "timeline": [*node.payload["timeline"], *extra],
        },
    )
    return enriched if fits(enriched) else node


def chapter_page(
    coverage: Coverage, lines: tuple[Line, ...], *, contextual: bool = False
) -> SummaryNode:
    payload = transcript_page_payload(coverage, lines)
    payload["content_meta"].update(
        scope="分章分页",
        anchor_coverage="all-v1",
        required_section_anchor_count=len(lines),
        max_anchors_per_section=50,
    )
    if contextual:
        # 只是覆盖检查清单，不绑定议题或代填引用。编号与 compact_envelope 同页一一对应。
        payload["content_meta"].update(
            min_section_count=(len(lines) + 49) // 50,
            check_through=[f"s{i}" for i in range(30, len(lines), 30)] + [f"s{len(lines)}"],
        )
    return SummaryNode(lines, payload, False)


# 仅回验旧补引检查点时使用当时的分片边界，不能用旧规则放行模型输出。
_LEGACY_BOUNDARIES = (
    re.compile(r"[+-]?\d+(?:[.,]\d+)*(?:月\d+日?|%|％|亿元|万元|元|亿|万|年|日|点)?"),
    re.compile(r"(?:沪深|中证|上证|深证|科创|创业板|北证)\s*\d{2,4}"),
)


def _excerpt_end(text: str, start: int, limit: int, *, legacy: bool) -> int:
    """沿用阅读端的数字和指数识别，避免截出原文中不存在的半个数值。"""
    end = min(start + limit, len(text))
    if end == len(text):
        return end
    for pattern in _LEGACY_BOUNDARIES if legacy else (TOKEN,):
        for token in pattern.finditer(text, start):
            if token.start() >= end:
                break
            if token.end() > end:
                # 极端单个数值本身超限时仍须推进，保留阅读端的未匹配保护。
                if token.start() > start:
                    end = token.start()
                break
    return end


def chapter_excerpt(lines: tuple[Line, ...], *, legacy: bool = False) -> Output:
    """按 report v1 的引用数和正文长度分组，摘要只引用首条原文。"""
    if not lines or any(not line.text.strip() for line in lines):
        raise ValueError("分章摘录缺少采用稿正文")
    text_limit = 20_000
    sections: list[Output] = []
    for line in lines:
        ref = str(line.anchor_id)
        if (
            sections
            and len(sections[-1]["anchor_refs"]) < 50
            and len(sections[-1]["text"]) + 1 + len(line.text) <= text_limit
        ):
            sections[-1]["text"] += "\n" + line.text
            sections[-1]["anchor_refs"].append(ref)
            continue
        # 单条采用稿也可能超出小节长度。只切摘录正文，每段仍回查同一原始锚点。
        start = 0
        while start < len(line.text):
            end = _excerpt_end(line.text, start, text_limit, legacy=legacy)
            sections.append(
                {
                    "heading": "逐字稿原文",
                    "text": line.text[start:end],
                    "kind": "creator_statement",
                    "anchor_refs": [ref],
                    "evidence_refs": [],
                }
            )
            start = end
    first = lines[0].text
    brief = first[: _excerpt_end(first, 0, 75, legacy=legacy)]
    return {
        "title": "逐字稿摘录",
        "brief": "原文摘录：" + brief,
        "brief_anchor_refs": [str(lines[0].anchor_id)],
        "brief_evidence_refs": [],
        "sections": sections,
        "limitations": [LOCAL_CHAPTER_NOTE],
    }


def supplement_chapter(lines: tuple[Line, ...], model: Output) -> tuple[Output, list[str]]:
    """保留末轮合规小节。缺项从本页冻结采用稿另列摘录，不向原观点追加引用。"""
    sources = {str(line.anchor_id): numbers(line.text) for line in lines}
    if len(sources) != len(lines):
        raise ValueError("本页原文引用重复")
    if unsupported_fields(model, sources):
        raise ValueError("分章数字缺少引用依据")
    cited = {ref for section in model["sections"] for ref in section["anchor_refs"]}
    missing = tuple(line for line in lines if str(line.anchor_id) not in cited)
    if not cited or not missing:
        raise ValueError("分章缺引范围无效")
    local = chapter_excerpt(missing)
    sections = [*model["sections"], *local["sections"]]
    notes = list(dict.fromkeys([*model["limitations"], LOCAL_CHAPTER_NOTE]))
    if len(sections) > 100 or len(notes) > 50:
        # report v1 无法容纳额外小节时也只替换当前页，不截断正文和证据。
        return chapter_excerpt(lines), list(sources)
    return {**model, "sections": sections, "limitations": notes}, [
        str(line.anchor_id) for line in missing
    ]


def _check_supplement(step: Output, lines: tuple[Line, ...]) -> None:
    if not (
        "local_anchor_refs" in step
        or "model_failure" in step
        or (step.get("local") and step.get("run_id"))
    ):
        return  # 兼容已验证的模型检查点和无运行编号的旧本地摘录。
    refs = step.get("local_anchor_refs")
    if (
        not isinstance(refs, list)
        or not refs
        or step.get("local") is not True
        or not step.get("run_id")
        or step.get("model_failure") != "uncited_chapter_anchors"
    ):
        raise ValueError("分章检查点缺少补引来源")
    output = step["output"]
    missing = tuple(x for x in lines if str(x.anchor_id) in refs)
    local = chapter_excerpt(missing)
    tail = len(local["sections"])
    if output["sections"][-tail:] != local["sections"]:
        local = chapter_excerpt(missing, legacy=True)
        tail = len(local["sections"])
    model_refs = {r for s in output["sections"][:-tail] for r in s["anchor_refs"]}
    if (
        refs != [str(x.anchor_id) for x in lines if str(x.anchor_id) not in model_refs]
        or output["sections"][-tail:] != local["sections"]
        or LOCAL_CHAPTER_NOTE not in output["limitations"]
    ):
        raise ValueError("分章检查点摘录与冻结原文不一致")


def summary_diagnostic(reason: str | None) -> str:
    """保留可供排查的固定字段，任意正文和其他异常仍只记原分类。"""
    if reason and reason.startswith("MODEL_SEMANTIC: "):
        fields = reason.removeprefix("MODEL_SEMANTIC: ").split(",")
        if len(fields) <= 4 and all(ISSUE_LOCATION.fullmatch(field) for field in fields):
            return reason
    return diagnostic(reason, "总结校验失败")


class ContinueStage(Exception):
    def __init__(self, key: str):
        self.key = key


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
        self.chapter_plan: Output | None = None
        self.source = plan.draft.semantic_inputs.get("recovered_from_task_id")
        self.bounded = plan.draft.semantic_inputs.get(
            "synthesis_policy"
        ) == SYNTHESIS_POLICY and plan.draft.semantic_inputs.get("summary_stage") in (
            "overview",
            "detail",
        )
        config = context.runtime.config
        self.width = config.queues.queues["batch_analysis"].concurrency if config else 1

    async def _check_chapter_base(self, db: AsyncSession, *, lock: bool = False) -> None:
        if "noon_source" in self.plan.draft.semantic_inputs:
            from .noon_summary import check_source

            base, _, publisher = await check_source(db, self.frozen, lock=lock)
            if (
                base != self.plan.base
                or str(publisher.id) != self.plan.draft.semantic_inputs["noon_source"]
            ):
                raise ValueError("午场补全基线已变化")
            return
        if "quality_batch" in self.plan.draft.semantic_inputs:
            from .quality_summary import check_summary_base

            batch = self.plan.draft.semantic_inputs["quality_batch"]
            if not isinstance(batch, dict) or batch != self.context.manifest.get("quality_batch"):
                raise ValueError("整场重算身份不符")
            if (
                await check_summary_base(
                    db,
                    batch,
                    self.plan.content,
                    lock=lock,
                    timeline=self.plan.draft.semantic_inputs.get("quality_timeline"),
                )
                != self.plan.base
            ):
                raise ValueError("整场重算基线已变化")
            return
        _, head = await current(db, self.coverage.session_id, self.plan.content, lock=lock)
        if (head.id if head else None) != self.plan.base:
            raise ValueError("分章报告基线已变化")

    @local_transaction
    async def authority(self) -> None:
        self.context.lease.check()
        async with self.handler.stack.runtime.database.session() as db:
            if (
                await self.handler.allowed(db, self.coverage.session_id, False) != self.plan.content
                or await ready_coverage(db, self.coverage.session_id) != self.coverage
            ):
                raise TaskSuperseded("总结授权或冻结输入已变化")
            stage = self.plan.draft.semantic_inputs.get("summary_stage")
            if stage in ("chapters", "overview", "detail"):
                try:
                    await self._check_chapter_base(db)
                except ValueError as exc:
                    raise TaskSuperseded("分章报告基线已变化") from exc
            if stage == "regenerate":
                _, head = await current(db, self.coverage.session_id, self.plan.content)
                if not head or head.id != self.plan.base:
                    raise TaskSuperseded("重新生成前报告已经更新")

    def validate(self, node: SummaryNode, output: Output) -> None:
        if "edition" in node.payload:
            edition.validate_edition(output, node)
        validate_summary(
            self.handler.stack, self.plan.snapshot, self.coverage, node.lines, node.payload, output
        )

    async def call(self, key: str, node: SummaryNode) -> Output:
        if key in self.saved:
            step = self.saved[key]
            if self.bounded and step.get("node_hash") != canonical_sha256(node.payload):
                raise TaskSuperseded("综合检查点与冻结请求不符")
            output = dict(step["output"])
            self.validate(node, output)
            _check_supplement(step, node.lines)
            return output
        if self.source:
            # 只补缺页，保留已完成的分页与归并。没有模型运行的本地结果不填 run_id。
            output = chapter_excerpt(node.lines)
            self.validate(node, output)
            self.saved[key] = {"digest": self.frozen.digest, "output": output, "local": True}
            return output
        ctx, stack = self.context, self.handler.stack
        await self.authority()
        request = await replace(self.plan, node=node).request(stack, ctx, self.handler.pilot)
        if self.bounded:
            if key != self.plan.draft.semantic_inputs.get("request_key"):
                raise TaskSuperseded("本任务只能生成指定的综合步骤")
            if self.plan.draft.semantic_inputs.get("repair_available") is not True:
                request = request.model_copy(
                    update={"limits": request.limits.model_copy(update={"max_rounds": 1})}
                )
        if (
            "quality_output_cap" in ctx.manifest
            and "quality_batch" in self.plan.draft.semantic_inputs
        ):
            request = request.model_copy(
                update={"limits": request.limits.model_copy(update={"max_rounds": 1})}
            )
        request = request.model_copy(
            update={"extra_metadata": {"request_profile": key.split(":")[0]}}
        )

        async def before_send() -> None:
            # AgentRuntime 刚在本次预留后复核授权、输入和报告版本。
            ctx.lease.check()
            await ctx.runtime.begin_workflow_step(ctx.claim, WORKFLOW, key)

        async def seal(run_id: UUID, ids: tuple[UUID, ...], candidate: Output) -> bool:
            try:
                checked = (
                    edition.restore(candidate, request.envelope)
                    if compact_summary_refs(node.payload)
                    else candidate
                )
                self.validate(node, checked)
            except (KeyError, ValueError, SchemaValidationError, SemanticValidationError):
                # 保留原有失败分支，不在模型循环内追加修复或接受无效输出。
                return False
            checkpoint: Output = {
                "digest": self.frozen.digest,
                "run_id": str(run_id),
                "output": checked,
            }
            if self.bounded:
                checkpoint["repair_attempts"] = len(ids) - 1
                checkpoint["node_hash"] = canonical_sha256(node.payload)
            await ctx.runtime.save_workflow_checkpoint(
                ctx.claim, WORKFLOW, key, checkpoint, validated_run=(run_id, ids)
            )
            self.saved[key] = checkpoint
            return True

        try:
            result = await stack.runtime.run(
                request,
                ctx.claim,
                authority_check=self.authority,
                before_send=before_send,
                frozen_snapshot=self.plan.snapshot,
                seal_summary=seal
                if ctx.task_kind == "live.summary"
                and self.plan.draft.semantic_inputs.get("request_key") == key
                else None,
            )
        except ProviderNotFound as exc:
            raise Waiting(TaskState.WAITING_AUTH, "analysis_model_unavailable") from exc
        if result.trace.cost_unknown:
            raise WorkerExecutionError(
                "UNKNOWN_EXTERNAL_EFFECT",
                diagnostic(getattr(result, "reason", None), "费用未知，须先对账"),
                retryable=False,
                side_effect_state="unknown",
            )
        supplement = (
            isinstance(result, IncompleteChapter)
            and result.kind == AgentOutcomeKind.FAILURE
            and full_chapter_page(node.payload)
            and key.startswith("chapter_page:")
            and self.plan.draft.semantic_inputs.get("summary_stage") == "chapters"
        )
        if supplement:
            async with ctx.runtime.database.session() as db:
                if not await chapter_receipts_match(db, ctx.claim, request, result.trace):
                    raise WorkerExecutionError(
                        "UNKNOWN_EXTERNAL_EFFECT",
                        "分章补引缺少完整结算凭据",
                        retryable=False,
                        side_effect_state="unknown",
                    )
        elif (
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
                summary_diagnostic(result.reason),
                retryable=result.kind == AgentOutcomeKind.RETRYABLE_FAILURE,
                retry_after_seconds=result.retry_after_seconds,
                side_effect_state="confirmed",
            )
        if self.plan.draft.semantic_inputs.get("summary_stage") == "chapters":
            # 返回及补引结算核验后再检查人工改版。过期不能抹去已确认的调用。
            try:
                await self.authority()
            except TaskSuperseded as exc:
                raise TaskSuperseded(str(exc), confirmed=True) from exc
        if key in self.saved:
            return dict(self.saved[key]["output"])
        local_refs: list[str] = []
        try:
            if supplement and isinstance(result, IncompleteChapter):
                model = edition.restore(result.candidate, request.envelope)
                output, local_refs = supplement_chapter(node.lines, model)
            else:
                assert result.output
                output = result.output
                if compact_summary_refs(node.payload):
                    output = edition.restore(output, request.envelope)
            self.validate(node, output)
        except (KeyError, ValueError, SchemaValidationError, SemanticValidationError) as exc:
            await ctx.runtime.abort_workflow_step(
                ctx.claim, WORKFLOW, key, side_effect_state="confirmed"
            )
            raise WorkerExecutionError(
                "INVALID_ANALYSIS",
                "总结输出或原文引用未通过复核",
                retryable=False,
                side_effect_state="confirmed",
            ) from exc
        checkpoint: Output = {
            "digest": self.frozen.digest,
            "run_id": str(result.trace.agent_run_id),
            "output": output,
        }
        if self.bounded:
            checkpoint["repair_attempts"] = getattr(result.trace, "repair_attempts", 0)
            checkpoint["node_hash"] = canonical_sha256(node.payload)
        if local_refs:
            checkpoint.update(
                local=True, local_anchor_refs=local_refs, model_failure="uncited_chapter_anchors"
            )
        await ctx.runtime.save_workflow_checkpoint(ctx.claim, WORKFLOW, key, checkpoint)
        self.saved[key] = checkpoint
        return output

    async def layer(self, profile: str, nodes: list[SummaryNode]) -> tuple[Output, ...]:
        target = self.plan.draft.semantic_inputs.get("request_key")
        if target and not self.source:
            parts = []
            for index, node in enumerate(nodes):
                key = f"{profile}:{index}"
                if self.bounded and profile == "detail" and self.saved.get(key, {}).get("skipped"):
                    if self.saved[key].get("node_hash") != canonical_sha256(node.payload):
                        raise TaskSuperseded("已跳过的详述分组与原任务不符")
                    continue
                if key not in self.saved and key != target:
                    if str(target) not in self.saved:
                        raise TaskSuperseded("总结分页与冻结范围不匹配")
                    raise ContinueStage(key)
                parts.append(await self.call(key, node))
            return tuple(parts)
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
        )
        _check_chapter_runs(self.saved)
        page_keys = {f"chapter_page:{i}" for i in range(len(pages))}
        if any(key.startswith("chapter_page:") and key not in page_keys for key in self.saved):
            raise ValueError("分章检查点超出冻结范围")
        target = self.plan.draft.semantic_inputs.get("request_key")
        if target and not self.source:
            # 增量任务只拥有本次请求。错页的已结算记录不能当成当前页尚未调用。
            prior = self.plan.prior_steps or {}
            if self.saved.keys() - prior.keys() - {target} or (
                str(target).startswith("chapter_page:")
                and (target not in page_keys or target != f"chapter_page:{len(prior)}")
            ):
                raise ValueError("分章检查点与本次请求不符")
        # 来自冻结原文和本次路由预算，独立于后续实际留存的检查点及归并结果。
        self.chapter_plan = {
            "digest": self.frozen.digest,
            "page_count": len(pages),
            "anchor_hashes": [
                canonical_sha256(sorted(str(line.anchor_id) for line in page)) for page in pages
            ],
        }
        chapters = await self.layer(
            "chapter_page",
            [
                chapter_page(
                    self.coverage, lines, contextual=CONTEXT_POLICY in self.frozen.summary.task.body
                )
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

    def detail_groups(
        self, full: SummaryNode, outline: list[Output], capacity: int
    ) -> list[tuple[SummaryNode, list[Output]]]:
        if capacity < 1 or not outline:
            raise ValueError("详述预算不足或缺少概览")
        groups: list[tuple[SummaryNode, list[Output]]] = []

        def add(source: SummaryNode, topics: list[Output]) -> None:
            if not fits(source):
                raise ValueError("分章原文超出单次输入预算")
            for i in range(0, len(topics), capacity):
                groups.append((source, topics[i : i + capacity]))

        if fits(full):
            add(full, outline)
        else:
            # 按原始页序装箱。跨页主题随各自的证据进入对应请求，不重复发送整页。
            selected = {ref for topic in outline for ref in topic["anchor_refs"]}
            remaining = selected.copy()
            lines_by_ref = {str(line.anchor_id): line for line in self.coverage.lines}
            order = {ref: i for i, ref in enumerate(lines_by_ref)}
            bucket: set[str] = set()

            def source_for(refs: set[str]) -> SummaryNode:
                lines = tuple(lines_by_ref[r] for r in sorted(refs, key=order.__getitem__))
                return SummaryNode(lines, transcript_page_payload(self.coverage, lines), True)

            def topics_for(refs: set[str]) -> list[Output]:
                return [topic for topic in outline if not refs.isdisjoint(topic["anchor_refs"])]

            for chapter in self.plan.leaf_chapters:
                page = {ref for section in chapter["sections"] for ref in section["anchor_refs"]}
                if page.isdisjoint(selected):
                    continue
                remaining.difference_update(page)
                combined = bucket | page
                if bucket and (
                    len(topics_for(combined)) > capacity or not fits(source_for(combined))
                ):
                    add(source_for(bucket), topics_for(bucket))
                    bucket = set()
                bucket.update(page)
            if remaining or not bucket:
                raise ValueError("主题缺少完整分章依据")
            add(source_for(bucket), topics_for(bucket))
        return groups

    def editions(self, stage: str) -> list[SummaryNode]:
        chapters = self.plan.chapters
        full = navigation(self.coverage, chapters, full=True)
        outline = self.plan.overview["sections"] if self.plan.overview else []
        groups = [(full, outline)]
        if stage == "overview":
            if self.route.resolve("overview").max_tokens < 300 + 2 * 180:
                raise ValueError("概览预算不足以同时返回综述和补充")
            body = self.frozen.summary.task.body
            overview = overview_node(
                full, focused=POLICY in body, contextual=CONTEXT_POLICY in body
            )
            groups = [(overview, outline)]
        if stage == "detail":
            limit = self.route.resolve("detail").max_tokens
            capacity = (limit - 300) // 360
            if self.bounded and self.plan.draft.semantic_inputs.get("failed_overview"):
                if capacity < 1:
                    raise ValueError("详述预算不足")
                # 只使用已核验的分章导航和原句，不能读入被拒绝的概览。
                # 失败后的详述限制为一个正常请求，不能因分章数量放大费用。
                body = self.frozen.summary.task.body
                evidence = overview_node(
                    full, focused=POLICY in body, contextual=CONTEXT_POLICY in body
                )
                outline = [
                    {"heading": c["title"], "text": c["brief"]}
                    for c in chapters
                    if LOCAL_CHAPTER_NOTE not in c["limitations"]
                ]
                groups = [(evidence, outline)]
            else:
                groups = self.detail_groups(full, outline, capacity)
        nodes = []
        for group, topics in groups:
            payload = {
                **group.payload,
                "edition": "概览" if stage == "overview" else edition.DETAIL,
                "outline": [{"heading": s["heading"], "text": s["text"]} for s in topics],
                "chapters": [e["summary"] for e in group.payload["timeline"][: len(chapters)]],
            }
            if self.bounded:
                profile = self.route.resolve(stage)
                # 依据冻结输出上限选择已有的精简模式。思考与正文共享上限；
                # 这里只做排版估算，不压低已发布上限或替代逐笔费用预留。
                writing = profile.max_tokens // (2 if profile.thinking else 1)
                units = max(2, len(topics) or len(chapters))
                if writing < 300 + units * (180 if stage == "overview" else 360):
                    payload["compact"] = True
            nodes.append(SummaryNode(group.lines, payload, True))
        return nodes

    async def _budget_assembly(self, stage: str) -> bool:
        """仅核对本轮末场未发出的综合请求。无模型调用，也没有失败来源任务。"""
        from finintel.ai.runtime import _initial_messages
        from finintel.quality_batch import FINAL_LIMIT, LAST_SESSION, batch_spend

        ctx = self.context
        if "quality_budget_assembly" not in ctx.manifest:
            return False
        spec = self.plan.draft.semantic_inputs
        if (
            self.source
            or self.coverage.session_id != LAST_SESSION
            or not self.plan.leaf_chapters
            or not spec.get("quality_batch")
            or not spec.get("quality_timeline")
            or not spec.get("quality_outline_hash")
            or ctx.manifest.get("external_side_effects") is not False
            or stage not in ("overview", "detail")
            or not self.plan.draft.external_side_effects
            or self.saved
        ):
            raise ValueError("预算汇编缺少末场时间轴或未发送凭据")
        key = str(spec["request_key"])
        index = int(key.split(":")[-1])
        cap = self.route.resolve(stage).max_tokens
        if key != f"{stage}:{index}" or index < 0 or (not spec.get("stage_root") and cap > 8192):
            raise ValueError("整场请求未按剩余额度收紧")
        node = self.editions(stage)[index]
        stack = self.handler.stack
        request = await replace(self.plan, node=node).request(stack, ctx, self.handler.pilot)
        compiled = stack.runtime.compiler.compile(self.plan.snapshot, request.envelope)
        bound = 256 + sum(len(m.content.encode()) + 64 for m in _initial_messages(compiled))
        # 本批仅用托管路由 39 的 Flash，按高峰价和无缓存输入校验预留。
        reserve = Decimal(2 * bound + 8 * cap) / 1_000_000
        async with ctx.runtime.database.session() as db:
            await self._check_chapter_base(db)
            spent = await batch_spend(db)
        if (
            FrozenRoute.model_validate(ctx.manifest["chat_policy"]).revision != 39
            or spent + reserve <= FINAL_LIMIT
            or ctx.manifest["quality_budget_assembly"]
            != {
                "spent": str(spent),
                "reserve": str(reserve),
                "request_key": key,
            }
        ):
            raise ValueError("整场预算依据不符或仍可调用")
        return True

    async def execute(self, *, resumed: dict[str, Output] | None = None) -> ExecutionOutcome:
        ctx = self.context
        stage = str(self.plan.draft.semantic_inputs["summary_stage"])
        task = (await ctx.runtime.get_task(ctx.claim.task_id)).task
        state = task.result_manifest.get("workflows", {}).get(WORKFLOW, {})
        self.saved = dict(state.get("steps", {}))
        completed = [UUID(step["run_id"]) for step in self.saved.values()]
        if resumed:
            if stage != "regenerate" or self.saved.keys() & resumed.keys():
                raise ValueError("人工重算检查点存在冲突")
            self.saved = {**resumed, **self.saved}
        async with ctx.runtime.database.session() as db:
            unresolved = await db.scalar(
                select(UsageReservation.state)
                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                .where(
                    TaskAttempt.task_id == task.id,
                    UsageReservation.state.in_(("reserved", "submitted", "unknown"))
                    | ((UsageReservation.state == "settled") & AgentRun.id.not_in(completed)),
                )
                # 先判定任何未知或未结算请求，已结算但未形成检查点的步骤单独处理。
                .order_by((UsageReservation.state == "settled").asc())
                .limit(1)
            )
        if state.get("inflight") or (unresolved and unresolved != "settled"):
            raise WorkerExecutionError(
                "UNKNOWN_EXTERNAL_EFFECT",
                "存在未确认请求",
                retryable=False,
                side_effect_state="unknown",
            )
        if unresolved == "settled":
            # 例如修复轮在准入时等待预算。原调用不再重发，由下一轮规划核对全部账本。
            raise WorkerExecutionError(
                "INVALID_ANALYSIS",
                "存在已结算但未形成有效检查点的总结请求",
                retryable=False,
                side_effect_state="confirmed",
            )
        budget_only = await self._budget_assembly(stage)
        local = bool(self.source or budget_only)
        if self.source:
            # plan() 在执行前按相同的冻结摘要、报告基线和全部费用重新验证了恢复资格。
            prior = (await ctx.runtime.get_task(UUID(str(self.source)))).task
            if (
                task.input_manifest.get("external_side_effects") is not False
                or not (
                    prior.state == "FAILED"
                    or (
                        prior.state == "RETRY_WAITING"
                        and prior.control_reason == "unknown_external_side_effect"
                    )
                )
                or prior.content_id != self.plan.content
            ):
                raise TaskSuperseded("分章恢复来源已变化")
            self.route = FrozenRoute.model_validate(prior.input_manifest["chat_policy"]).route
            previous = prior.result_manifest.get("workflows", {}).get(WORKFLOW, {})
            self.saved = dict(previous.get("steps", {}))
        earlier = self.plan.prior_steps or {}
        if earlier.keys() & self.saved.keys():
            raise ValueError("总结前序请求重复")
        inherited = [step["run_id"] for step in (resumed or {}).values()]
        source_runs = [
            *self.plan.source_runs,
            *(step["run_id"] for step in earlier.values() if step.get("run_id")),
            *inherited,
        ]
        self.saved = {**earlier, **self.saved}
        if any(step["digest"] != self.frozen.digest for step in self.saved.values()):
            raise ValueError("检查点输入摘要不匹配")
        report = None
        chapters: tuple[Output, ...] = ()
        try:
            if stage == "chapters":
                chapters = await self.chapters()
                output = chapters[0]
            elif local:
                # 综合失败只能汇编已校验的分章和概览，不发布模型的无效回复。
                available = list(self.plan.leaf_chapters)
                if self.plan.overview:
                    available.insert(0, self.plan.overview)
                nodes = self.editions(stage)
                for i, node in enumerate(nodes):
                    if step := self.saved.get(f"{stage}:{i}"):
                        if self.bounded:
                            if step.get("node_hash") != canonical_sha256(node.payload):
                                raise TaskSuperseded("综合检查点与冻结请求不符")
                            if step.get("skipped"):
                                continue
                        self.validate(node, step["output"])
                        available.append(step["output"])
                if (
                    self.bounded
                    and stage == "detail"
                    and self.source
                    and self.plan.draft.semantic_inputs.get("continue_detail") is True
                    and prior.state == "FAILED"
                    and prior.control_reason in ("INVALID_ANALYSIS", "ANALYSIS_FAILED")
                    and len(earlier) + 1 < len(nodes)
                    and self.saved.keys() == earlier.keys()
                ):
                    key = f"detail:{len(earlier)}"
                    if key != self.plan.draft.semantic_inputs.get("request_key"):
                        raise TaskSuperseded("详述缺项与原任务不一致")
                    # 只记录未通过的分组身份，不写模型输出。后续分组各自限首轮。
                    skipped = {
                        "digest": self.frozen.digest,
                        "skipped": self.source,
                        "node_hash": canonical_sha256(nodes[len(earlier)].payload),
                    }
                    await self.authority()
                    return ExecutionOutcome(
                        TaskState.SUCCESS,
                        {
                            "workflows": {WORKFLOW: {"steps": {key: skipped}, "inflight": []}},
                            "source_task_id": self.source,
                            "source_runs": source_runs,
                            "run_ids": [],
                            "next_request": f"detail:{len(earlier) + 1}",
                        },
                    )
                first = available.pop(0)
                output = {
                    **first,
                    "title": first["title"] if self.plan.overview else "下播分章汇编",
                    "limitations": [
                        *first["limitations"],
                        LOCAL_ASSEMBLY_NOTE,
                        *(
                            ["剩余额度不足，本次综合请求未发送，保留已核验内容。"]
                            if budget_only
                            else []
                        ),
                    ],
                }
                report = await assemble_report(
                    self.handler.stack, self.frozen, (), output, tuple(available)
                )
            else:
                if stage == "regenerate":
                    # 人工确认覆盖概览和详述。沿用独立检查点，预算恢复后不重发已完成的概览。
                    (overview,) = await self.layer("overview", self.editions("overview"))
                    self.plan = replace(self.plan, overview=overview)
                    stage = "detail"
                parts = await self.layer(stage, self.editions(stage))
                output = parts[0]
                for part in parts[1:]:
                    if self.bounded:
                        # 同一主题的跨页重复只合并完全相同的文字与证据。
                        # 其他冲突仍交给原有汇编校验，不按相似度裁剪条件或否定词。
                        part = {
                            **part,
                            "sections": [
                                s for s in part["sections"] if s not in output["sections"]
                            ],
                        }
                    output = edition.combined(output, part)
                if stage == "detail":
                    if self.plan.overview:
                        output = edition.combined(self.plan.overview, output)
                    elif not (
                        self.bounded and self.plan.draft.semantic_inputs.get("failed_overview")
                    ):
                        raise ValueError("详述缺少概览和已核验的接续来源")
                    if not self.plan.overview or any(
                        step.get("skipped") for step in earlier.values()
                    ):
                        output = {
                            **output,
                            "limitations": [*output["limitations"], LOCAL_ASSEMBLY_NOTE],
                        }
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
        except ContinueStage as following:
            unit_key = str(self.plan.draft.semantic_inputs["request_key"])
            return ExecutionOutcome(
                TaskState.SUCCESS,
                {
                    "workflows": {
                        WORKFLOW: {"steps": {unit_key: self.saved[unit_key]}, "inflight": []}
                    },
                    "run_ids": [self.saved[unit_key]["run_id"]],
                    "source_runs": source_runs,
                    "run_id": self.saved[unit_key]["run_id"],
                    "output": self.saved[unit_key]["output"],
                    "next_request": following.key,
                },
            )
        except Waiting as wait:
            return ExecutionOutcome(wait.state, {"wait_reason": wait.reason})
        except (SchemaValidationError, SemanticValidationError) as exc:
            raise WorkerExecutionError(
                "INVALID_ANALYSIS",
                "总结检查点或汇编未通过校验",
                retryable=False,
                side_effect_state="confirmed" if self.saved and not self.source else "none",
            ) from exc
        if (
            report
            and LOCAL_CHAPTER_NOTE not in report.limitations
            and any(LOCAL_CHAPTER_NOTE in ch["limitations"] for ch in self.plan.chapters)
        ):
            # 仅中间归并发生降级时，叶页不含该提示，仍需保留到最终报告。
            report = report.model_copy(
                update={"limitations": (*report.limitations, LOCAL_CHAPTER_NOTE)}
            )
        runs = [
            step["run_id"]
            for key, step in self.saved.items()
            if step.get("run_id") and key not in earlier and key not in (resumed or {})
        ]

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if (
                task.input_manifest != ctx.manifest
                or task.content_id != self.plan.content
                or await self.handler.allowed(db, self.coverage.session_id, False, lock=True)
                != self.plan.content
                or await ready_coverage(db, self.coverage.session_id, lock=True) != self.coverage
            ):
                raise ValueError("总结发布基线已变化")
            if (
                self.bounded
                or self.chapter_plan is not None
                or "quality_batch" in self.plan.draft.semantic_inputs
            ):
                await self._check_chapter_base(db, lock=True)
            result: dict[str, object] = {
                "workflows": {WORKFLOW: {"steps": self.saved, "inflight": []}}
                if local or earlier or self.bounded
                else task.result_manifest.get("workflows", {}),
                "run_ids": [] if local else runs,
                "source_runs": [*source_runs, *runs] if local else source_runs,
            }
            if budget_only:
                result["quality_budget_assembly"] = ctx.manifest["quality_budget_assembly"]
            elif self.source:
                result["source_task_id"] = self.source
            else:
                result["run_id"] = (runs or inherited)[-1]
            if report:
                run_id = None if local else UUID((runs or inherited)[-1])
                published = await publish_report(db, report, self.plan.base, task.id, run_id)
                if not published.get("result_version_ids"):
                    raise ValueError("整场总结未取得本次发布版本")
                result.update(published)
                semantic = self.plan.draft.semantic_inputs
                if (
                    self.plan.base is None
                    and not report.timeline
                    and report.chapters
                    and not {"quality_batch", "noon_source"}.intersection(semantic)
                    and semantic.get("summary_stage") != "regenerate"
                    and self.handler.pilot.session_id == "account"
                    and await has_excerpts(db, self.plan.content)
                    and await completion_enabled(db, self.coverage.session_id)
                ):
                    try:
                        async with db.begin_nested():
                            if (
                                await self.handler.allowed(
                                    db, self.coverage.session_id, True, lock=True
                                )
                                == self.plan.content
                            ):
                                repaired = await update_excerpts(db, report)
                                if repaired:
                                    result["excerpt_timeline_version"] = str(repaired)
                    except (TaskSuperseded, ValueError):
                        result["excerpt_repair"] = "stale_or_incompatible"
            else:
                if self.chapter_plan is not None:
                    result["chapter_plan"] = self.chapter_plan
                request_key = str(self.plan.draft.semantic_inputs.get("request_key", ""))
                result.update(
                    output=self.saved[request_key]["output"]
                    if request_key in self.saved and not self.source
                    else output,
                    chapters=list(chapters),
                )
            return result

        # 业务完成以本步有效产出及发布事务提交为准。来源及材料缺口另存诊断。
        return ExecutionOutcome(TaskState.SUCCESS, {}, publish=promote)


def _line_bytes(line: Line) -> int:
    return len(line.text.encode()) + len(line.raw_text.encode()) + 320


def _navigation_bytes(node: SummaryNode) -> int:
    return sum(
        len(e["summary"].encode()) + len(e["heading"].encode()) + 100
        for e in node.payload["timeline"]
    )


def fits(node: SummaryNode) -> bool:
    size = sum(_line_bytes(line) for line in node.lines) + _navigation_bytes(node)
    return len(node.lines) <= MAX_PAGE_ANCHORS and size <= INPUT_BYTES
