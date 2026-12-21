"""M1-07 逐字稿整场重建与回放共用的输入冻结和输出校验。"""

from dataclasses import dataclass
from itertools import pairwise
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.bootstrap import AIStack
from finintel.ai.models import ApprovalSet, PromptAnchor, PromptEnvelope, RunMode
from finintel.ai.prompts import PromptSnapshot
from finintel.ai.resources import canonical_sha256
from finintel.ai.validation import SemanticContext
from finintel.db.models import Task
from finintel.runtime.states import TASK_TERMINAL_STATES

from .coverage import Coverage, Line, read_coverage
from .partial_report import WAIT

WORKFLOW = "transcript_final_v1"
NO_TOOLS = ApprovalSet(
    task_allowed_tools=frozenset(),
    user_authorized_tools=frozenset(),
    provider_capabilities=frozenset(),
)


class ReplayReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    workflow: Literal["transcript_final_v1"] = "transcript_final_v1"
    input_hash: str
    prompt_versions: dict[str, tuple[UUID, ...]]
    coverage: Coverage
    timeline: tuple[dict[str, Any], ...]
    coverage_notes: tuple[str, ...]
    report: dict[str, Any]
    limitations: tuple[str, ...]


async def ready_coverage(db: AsyncSession, session_id: UUID, *, lock: bool = False) -> Coverage:
    coverage = await read_coverage(db, session_id, lock=lock)
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    if now < coverage.sealed_at + WAIT:
        raise ValueError("尾窗尚未结束")
    pending = await db.scalar(
        select(Task.id)
        .where(
            Task.content_id == coverage.content_id,
            Task.kind.in_(
                ("live_segment.asr", "live_segment.correct", "transcript.reading_layout")
            ),
            Task.state.not_in(TASK_TERMINAL_STATES),
        )
        .limit(1)
    )
    if pending:
        raise ValueError("仍有在途文字任务")
    return coverage


def windows(coverage: Coverage) -> tuple[tuple[Line, ...], ...]:
    lines = coverage.lines
    if not lines or any(not line.text.strip() or not line.raw_text.strip() for line in lines):
        raise ValueError("缺少可信逐字稿")
    if len({line.anchor_id for line in lines}) != len(lines):
        raise ValueError("原始锚点重复")
    # v1 汇总仍需逐条回查，不能突破统一输入 Schema 的锚点数量上限。
    if len(lines) > 500:
        raise ValueError("超过单次汇总锚点上限，需要分层归并")
    return tuple(lines[i : i + 32] for i in range(0, len(lines), 32))


def analysis_envelope(
    snapshot: PromptSnapshot,
    coverage: Coverage,
    lines: tuple[Line, ...],
    payload: dict[str, Any],
) -> PromptEnvelope:
    code = snapshot.template.code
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
        payload={**payload, "coverage": coverage.model_dump(mode="json", exclude={"lines"})},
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


async def freeze_report(stack: AIStack, session_id: UUID) -> FrozenInput:
    async with stack.runtime.database.session() as db:
        coverage = await ready_coverage(db, session_id)
    windows(coverage)
    rebuild = await stack.prompts.published_snapshot("PT-004")
    summary = await stack.prompts.published_snapshot("PT-010")
    versions = {s.template.code: tuple(v.id for v in s.versions) for s in (rebuild, summary)}
    if versions["PT-004"][:2] != versions["PT-010"][:2]:
        raise ValueError("公共提示词版本已变化")
    digest = canonical_sha256(
        {
            "workflow": WORKFLOW,
            "coverage": coverage.model_dump(mode="json"),
            "versions": {k: list(map(str, v)) for k, v in versions.items()},
        }
    )
    return FrozenInput(coverage, rebuild, summary, digest)


def page_payload(lines: tuple[Line, ...]) -> dict[str, Any]:
    return {
        "ordered_segments": [line.model_dump(mode="json") for line in lines],
        "requirements": "按原始顺序逐个引用所有锚点且不重复，主题均为 closed，不能跨越时间缺口。",
    }


def validate_page(
    stack: AIStack,
    rebuild: PromptSnapshot,
    coverage: Coverage,
    lines: tuple[Line, ...],
    result: dict[str, Any],
) -> None:
    _validate(
        stack,
        rebuild,
        coverage,
        lines,
        page_payload(lines),
        result,
    )
    refs = [ref for item in result["entries"] for ref in item["anchor_refs"]]
    if refs != [str(line.anchor_id) for line in lines] or any(
        item["state"] != "closed" for item in result["entries"]
    ):
        raise ValueError("主题未按原始顺序完整闭合")
    by_ref = {str(line.anchor_id): line for line in lines}
    for entry in result["entries"]:
        cited_lines = [by_ref[ref] for ref in entry["anchor_refs"]]
        if any(left.end_ms < right.start_ms for left, right in pairwise(cited_lines)):
            raise ValueError("主题不能跨越缺失区间")


def summary_payload(coverage: Coverage, finals: tuple[dict[str, Any], ...]) -> dict[str, Any]:
    entries = [e for f in finals for e in f["entries"]]
    notes = [n for f in finals for n in f["coverage_notes"]]
    return {
        "content_meta": {
            "content_id": str(coverage.content_id),
            "transcript_only": True,
            "verified": False,
            "visual_analysis": False,
        },
        "timeline": entries,
        "intelligence": [],
        "requirements": "摘要及每节须引原文，仅用 creator_statement，覆盖全部主题。",
        "coverage_notes": notes,
    }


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
    versions = {s.template.code: tuple(v.id for v in s.versions) for s in (rebuild, summary)}
    entries = []
    notes = []
    for lines, result in zip(pages, finals, strict=True):
        validate_page(stack, rebuild, coverage, lines, result)
        entries.extend(result["entries"])
        notes.extend(result["coverage_notes"])
    _validate(
        stack,
        summary,
        coverage,
        coverage.lines,
        summary_payload(coverage, finals),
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
    if any(cited.isdisjoint(entry["anchor_refs"]) for entry in entries):
        raise ValueError("存在未回查的主题")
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
        limitations=tuple(limits + report["limitations"]),
    )
