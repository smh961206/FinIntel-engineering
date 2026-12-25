"""M1-07 逐字稿整场重建与回放共用的输入冻结和输出校验。"""

from collections import Counter
from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.bootstrap import AIStack
from finintel.ai.models import ApprovalSet, PromptAnchor, PromptEnvelope, RunMode
from finintel.ai.prompt_governance import without_legacy_requirements
from finintel.ai.prompts import PromptSnapshot
from finintel.ai.resources import canonical_sha256
from finintel.ai.validation import SemanticContext
from finintel.db.models import RecordingRun, Task
from finintel.live_health import unfinished_text_task_clause

from .coverage import Coverage, Line, read_coverage
from .final_coalesce import final_timeline_entries
from .final_policy import FINAL_TIMELINE_POLICY, LEGACY_FINAL_TIMELINE_POLICY

WORKFLOW = "transcript_final_v1"
NO_TOOLS = ApprovalSet(
    task_allowed_tools=frozenset(),
    user_authorized_tools=frozenset(),
    provider_capabilities=frozenset(),
)


class TranscriptUnavailable(ValueError):
    """自动文字处理已结束，但没有可用于冻结报告的正文。"""


class ReplayReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    workflow: Literal["transcript_final_v1"] = "transcript_final_v1"
    input_hash: str
    prompt_versions: dict[str, tuple[UUID, ...]]
    coverage: Coverage
    timeline: tuple[dict[str, Any], ...]
    chapters: tuple[dict[str, Any], ...] = ()
    coverage_notes: tuple[str, ...]
    report: dict[str, Any]
    limitations: tuple[str, ...]


async def ready_coverage(db: AsyncSession, session_id: UUID, *, lock: bool = False) -> Coverage:
    coverage = await read_coverage(db, session_id, lock=lock)
    if await db.scalar(
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == session_id,
            RecordingRun.process_info["deferred_archive"].astext.is_not(None),
        )
        .limit(1)
    ):
        raise ValueError("尾片仍待独立封存")
    unfinished_audio = await db.scalar(
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == session_id,
            RecordingRun.ended_at.is_not(None),
            RecordingRun.process_info["audio_batches"].as_integer() > 0,
            RecordingRun.process_info["audio_dispatch_complete"].as_boolean().is_not(True),
        )
        .limit(1)
    )
    if unfinished_audio:
        raise ValueError("尾片仍在登记")
    pending = await db.scalar(
        select(Task.id)
        .where(
            Task.content_id == coverage.content_id,
            Task.kind.in_(
                ("live_segment.asr", "live_segment.correct", "transcript.reading_layout")
            ),
            unfinished_text_task_clause(),
            # 因下播预留而暂停的文字任务不能反过来阻塞下播处理。
            ~and_(
                Task.state == "WAITING_BUDGET",
                Task.control_reason.is_not_distinct_from("creator_summary_reserve"),
                func.coalesce(Task.result_manifest["side_effect_state"].astext, "").not_in(
                    ("submitted", "unknown")
                ),
            ),
        )
        .limit(1)
    )
    if pending:
        raise ValueError("仍有在途文字任务")
    return coverage


def windows(coverage: Coverage) -> tuple[tuple[Line, ...], ...]:
    lines = coverage.lines
    if not lines or any(not line.text.strip() or not line.raw_text.strip() for line in lines):
        raise TranscriptUnavailable("缺少可信逐字稿")
    if len({line.anchor_id for line in lines}) != len(lines):
        raise ValueError("原始锚点重复")
    # 断流多时每个区间至少需要一个条目，按独立区间数控制输出长度。
    pages: list[tuple[Line, ...]] = []
    start = 0
    runs = 1
    for i in range(1, len(lines)):
        runs += int(lines[i - 1].end_ms < lines[i].start_ms)
        if runs > 12 or i - start >= 32:
            pages.append(lines[start:i])
            start = i
            runs = 1
    return (*pages, lines[start:])


def analysis_envelope(
    snapshot: PromptSnapshot,
    coverage: Coverage,
    lines: tuple[Line, ...],
    payload: dict[str, Any],
) -> PromptEnvelope:
    code = snapshot.template.code
    metadata = coverage.model_dump(mode="json", exclude={"lines", "gaps"})
    metadata["gap_counts_by_reason"] = dict(Counter(gap.reason for gap in coverage.gaps))
    metadata["gaps"] = [
        gap.model_dump(mode="json")
        for gap in coverage.gaps
        if any(
            gap.start_ms < line.end_ms and (gap.end_ms is None or gap.end_ms > line.start_ms)
            for line in lines
        )
    ]
    template_payload = without_legacy_requirements(payload, snapshot.task.variables)
    envelope = PromptEnvelope(
        task_code=code,
        mode=RunMode.PIPELINE,
        as_of=coverage.sealed_at,
        knowledge_cutoff=None,
        anchors=tuple(
            PromptAnchor(
                ref=str(line.anchor_id),
                text=line.raw_text,
                location={
                    "start_ms": line.start_ms,
                    "end_ms": line.end_ms,
                    "precision": line.precision,
                },
            )
            for line in lines
        ),
        payload={**template_payload, "coverage": metadata},
    )
    return envelope


def _validate(
    stack: AIStack,
    snapshot: PromptSnapshot,
    coverage: Coverage,
    lines: tuple[Line, ...],
    payload: dict[str, Any],
    output: dict[str, Any],
) -> None:
    envelope = analysis_envelope(snapshot, coverage, lines, payload)
    code = snapshot.template.code
    compiled = stack.runtime.compiler.compile(snapshot, envelope)
    stack.validator.validate_output(output, schema=compiled.output_schema)
    stack.validator.semantic(
        code,
        output,
        SemanticContext(envelope, None, NO_TOOLS),
        schema_path=snapshot.template.output_schema,
    )


@dataclass(frozen=True)
class FrozenInput:
    coverage: Coverage
    rebuild: PromptSnapshot
    summary: PromptSnapshot
    digest: str


async def freeze_report(
    stack: AIStack,
    session_id: UUID,
    *,
    rebuild: PromptSnapshot | None = None,
    summary: PromptSnapshot | None = None,
) -> FrozenInput:
    async with stack.runtime.database.session() as db:
        coverage = await ready_coverage(db, session_id)
    windows(coverage)
    rebuild = rebuild or await stack.prompts.published_snapshot("PT-004")
    summary = summary or await stack.prompts.published_snapshot("PT-010")
    versions = {s.template.code: tuple(v.id for v in s.versions) for s in (rebuild, summary)}
    if versions["PT-004"][:2] != versions["PT-010"][:2]:
        raise ValueError("公共提示词版本已变化")
    digest = canonical_sha256(
        {
            "workflow": WORKFLOW,
            "window_policy": "runs12-lines32-v3",
            "coverage": coverage.model_dump(mode="json"),
            "versions": {k: list(map(str, v)) for k, v in versions.items()},
        }
    )
    return FrozenInput(coverage, rebuild, summary, digest)


def page_payload(lines: tuple[Line, ...]) -> dict[str, Any]:
    groups: list[list[str]] = []
    for i, line in enumerate(lines):
        if not i or lines[i - 1].end_ms < line.start_ms:
            groups.append([])
        groups[-1].append(str(line.anchor_id))
    grouping = (
        f"共{len(groups)}个独立区间，不得跨区间合并主题。每个区间的锚点须按顺序完整引用一次；"
        "区间内可按大主题归并或拆成多条 entries，但跨区间必须另起条目。"
        if len(groups) > 1
        else "只有一个连续区间，可按大主题归并或拆分，按顺序完整引用各锚点一次。"
    )
    return {
        "continuous_groups": groups,
        "ordered_segments": [line.model_dump(mode="json") for line in lines],
        "requirements": (
            '最外层必须是 {"decision":"final","output":{...}}。'
            "output 仅含 entries、coverage_notes。摘要控制在80字内。"
            f"{grouping}"
            "禁止跨缺失区间。按顺序完整引用各锚点一次，条目 state 为 closed。"
            "覆盖全部锚点不等于逐句切分：以约 3～5 分钟的内容体量归并大主题，"
            "寒暄、广告和闲聊优先并入相邻主题，孤立时用一条简短主题覆盖，不展开为情报。"
            "coverage_notes 用空数组，禁止新增其他键。"
        ),
    }


def excerpt_page(lines: tuple[Line, ...]) -> dict[str, Any]:
    by_ref = {str(line.anchor_id): line for line in lines}
    return {
        "entries": [
            {
                "heading": "逐字稿摘录",
                "summary": "".join(by_ref[ref].text for ref in group)[:4000] or "原文摘录",
                "anchor_refs": group,
                "state": "closed",
            }
            for group in page_payload(lines)["continuous_groups"]
        ],
        "coverage_notes": ["SETTLED_ANALYSIS_FAILED"],
    }


def validate_page(
    stack: AIStack,
    rebuild: PromptSnapshot,
    coverage: Coverage,
    lines: tuple[Line, ...],
    result: dict[str, Any],
) -> None:
    entries = result.get("entries")
    # 暴露稳定的宿主错误，避免空页或漏页在语义校验中只剩泛化提示。
    if isinstance(entries, list):
        refs: list[str] = []
        for item in entries:
            raw_refs = item.get("anchor_refs") if isinstance(item, dict) else None
            if (
                not isinstance(item, dict)
                or item.get("state") != "closed"
                or not isinstance(raw_refs, list)
                or not all(isinstance(ref, str) for ref in raw_refs)
            ):
                raise ValueError("主题未按原始顺序完整闭合")
            refs.extend(raw_refs)
        if refs != [str(line.anchor_id) for line in lines]:
            raise ValueError("主题未按原始顺序完整闭合")
        by_ref = {str(line.anchor_id): line for line in lines}
        for entry in entries:
            cited_lines = [by_ref[ref] for ref in entry["anchor_refs"]]
            if any(left.end_ms < right.start_ms for left, right in pairwise(cited_lines)):
                raise ValueError("主题不能跨越缺失区间")
    _validate(
        stack,
        rebuild,
        coverage,
        lines,
        page_payload(lines),
        result,
    )


def final_transcript_payload(lines: tuple[Line, ...]) -> list[dict[str, str]]:
    """按媒体顺序投影冻结后的采用文本，原始锚点只用于回查证据。"""

    return [{"ref": str(line.anchor_id), "text": line.text} for line in lines]


def summary_payload(
    coverage: Coverage,
    finals: tuple[dict[str, Any], ...],
    lines: tuple[Line, ...],
) -> dict[str, Any]:
    entries = [e for f in finals for e in f["entries"]]
    notes = [n for f in finals for n in f["coverage_notes"]]
    return {
        "content_meta": {
            "content_id": str(coverage.content_id),
            "transcript_only": True,
            "verified": False,
            "visual_analysis": False,
        },
        # 下播总结直接读取冻结后的最终采用文本；原始转写仍由 anchors 单独保存，
        # 供引用回查和历史比较。不能只给校对差异让模型自行还原最终稿。
        "final_transcript": final_transcript_payload(lines),
        "timeline": entries,
        "intelligence": [],
        "requirements": (
            '最外层必须是 {"decision":"final","output":{...}}。摘要及每节须引原文，'
            "output 只能且必须含 title、brief、brief_anchor_refs、brief_evidence_refs、"
            "sections、limitations。brief_evidence_refs 必须为 []。"
            "每节仅含 heading、text、kind、anchor_refs、evidence_refs，"
            "kind 固定为 creator_statement，evidence_refs 固定为 []。"
            "sections 的 anchor_refs 合计必须覆盖每条 timeline 至少一个锚点。"
            "brief_anchor_refs 要覆盖摘要提及的每个主题，跨章时每章至少一条。"
            "摘要突出主题变化，每节不超过150字。"
            "缺口由系统列示，禁止在正文统计缺口或复述系统元数据。"
            "上层摘要只供导航。日期、涨幅和金额须与同一锚点的原文主体逐项对应，"
            "无法核对时省略数值，禁止把不同主体的日期或数字合并。"
        ),
        "coverage_notes": notes,
    }


def transcript_page_payload(coverage: Coverage, lines: tuple[Line, ...]) -> dict[str, Any]:
    """独立整场总结的页面输入；导航项直接由最终逐字稿生成。"""

    payload = summary_payload(coverage, (), lines)
    payload["timeline"] = [
        {
            "heading": "最终逐字稿窗口",
            "summary": "依据本页冻结的最终逐字稿形成局部总结。",
            "anchor_refs": [str(line.anchor_id) for line in lines],
            "state": "closed",
        }
    ]
    return payload


async def replay_report(
    stack: AIStack,
    frozen: FrozenInput,
    *,
    finals: tuple[dict[str, Any], ...],
    report: dict[str, Any],
) -> ReplayReport:
    coverage = frozen.coverage
    pages = windows(coverage)
    if len(pages) != len(finals):
        raise ValueError("重建窗口不完整")
    rebuild, summary = frozen.rebuild, frozen.summary
    for lines, result in zip(pages, finals, strict=True):
        validate_page(stack, rebuild, coverage, lines, result)
    validate_summary(
        stack,
        summary,
        coverage,
        coverage.lines,
        summary_payload(coverage, finals, coverage.lines),
        report,
    )
    # 历史报告重放继续使用发布当时的三分钟归并策略。
    return await assemble_report(
        stack,
        frozen,
        finals,
        report,
        timeline_policy=LEGACY_FINAL_TIMELINE_POLICY,
    )


def validate_summary(
    stack: AIStack,
    summary: PromptSnapshot,
    coverage: Coverage,
    lines: tuple[Line, ...],
    payload: dict[str, Any],
    report: dict[str, Any],
) -> None:
    _validate(
        stack,
        summary,
        coverage,
        lines,
        payload,
        report,
    )
    if not report["brief_anchor_refs"] or report["brief_evidence_refs"] or not report["sections"]:
        raise ValueError("整场摘要必须回引逐字稿")
    cited = set()
    for section in report["sections"]:
        if (
            section["kind"] != "creator_statement"
            or section["evidence_refs"]
            or not section["anchor_refs"]
        ):
            raise ValueError("逐字稿仅支持有原文依据的博主陈述")
        cited.update(section["anchor_refs"])
    # 专题综合按实际观点引用原文，只有分章和旧协议要求时间轴逐项覆盖。
    if "edition" not in payload and any(
        cited.isdisjoint(entry["anchor_refs"]) for entry in payload["timeline"]
    ):
        raise ValueError("存在未回查的主题")


async def assemble_report(
    stack: AIStack,
    frozen: FrozenInput,
    finals: tuple[dict[str, Any], ...],
    report: dict[str, Any],
    chapters: tuple[dict[str, Any], ...] = (),
    *,
    timeline_policy: str = FINAL_TIMELINE_POLICY,
) -> ReplayReport:
    coverage = frozen.coverage
    versions = {
        s.template.code: tuple(v.id for v in s.versions) for s in (frozen.rebuild, frozen.summary)
    }
    entries = list(final_timeline_entries(coverage, finals, policy=timeline_policy))
    notes = [note for page in finals for note in page["coverage_notes"]]
    limits = ["仅据逐字稿整理，未核验博主陈述，未分析画面。"]
    if coverage.partial:
        limits.append("部分完成，缺失范围见冻结覆盖清单。")
    async with stack.runtime.database.session() as db:
        if await ready_coverage(db, coverage.session_id) != coverage:
            raise ValueError("逐字稿或缺口已变化，需要重新生成")
    return ReplayReport(
        input_hash=frozen.digest,
        prompt_versions=versions,
        coverage=coverage,
        timeline=tuple(entries),
        coverage_notes=tuple(notes),
        report=report,
        chapters=chapters,
        limitations=tuple(
            dict.fromkeys(
                limits
                + report["limitations"]
                + [note for ch in chapters for note in ch["limitations"]]
            )
        ),
    )
