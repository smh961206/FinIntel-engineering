"""整场总结的冻结读取投影。引用、回放位置均来自本场登记证据。"""

import re
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from finintel.ai.resources import canonical_sha256

from .coverage import Line, Missing
from .transcript_final import ReplayReport


class SummaryBlock(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    heading: str
    text: str
    anchor_ids: tuple[UUID, ...]


class LiveTranscriptSummary(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    session_id: UUID
    content_id: UUID
    version: str
    partial: bool
    simulated: bool = True
    title: str
    brief: SummaryBlock
    sections: tuple[SummaryBlock, ...]
    citations: tuple[Line, ...]
    gaps: tuple[Missing, ...]
    transcribed_bps: int | None
    limitations: tuple[str, ...]


# 比较原文中的完整数值和单位，避免把 15% 的尾数当成 5%。
_NUMBER = re.compile(r"[+-]?\d+(?:[.,]\d+)*(?:月\d+日?|%|％|亿元|万元|元|亿|万|年|日|点)?")


def numbers(text: str) -> set[str]:
    return set(_NUMBER.findall(text.replace("％", "%")))


def summary_view(
    result: ReplayReport, *, session_id: UUID, content_id: UUID
) -> LiveTranscriptSummary:
    coverage = result.coverage
    if (session_id, content_id) != (coverage.session_id, coverage.content_id):
        raise ValueError("总结与场次不匹配")
    index = {str(line.anchor_id): line for line in coverage.lines}
    if len(index) != len(coverage.lines):
        raise ValueError("冻结引用重复")
    cited: set[str] = set()
    warnings = list(result.limitations)
    source_numbers = {ref: numbers(line.text) for ref, line in index.items()}

    def checked(text: str, refs: list[str], fallback: str) -> str:
        supported = set().union(*(source_numbers[ref] for ref in refs))
        if numbers(text) - supported:
            warnings.append(
                "部分数字或单位无法在对应引用中逐字匹配，已隐藏相关内容，请展开原文核对。"
            )
            return fallback
        return text

    def block(heading: str, text: str, refs: list[str]) -> SummaryBlock:
        if not refs or not set(refs).issubset(index):
            raise ValueError("总结包含未登记的引用")
        cited.update(refs)
        ids = sorted(dict.fromkeys(refs), key=lambda ref: index[ref].start_ms)
        return SummaryBlock(
            heading=checked(heading, refs, "待核对主题"),
            text=checked(text, refs, "此段含未匹配的数字，请查看下方引用。"),
            anchor_ids=tuple(index[k].anchor_id for k in ids),
        )

    data = result.report
    brief = block("核心摘要", data["brief"], data["brief_anchor_refs"])
    # 不把未引用章节的证据强行挂到核心摘要，另列可独立回查的分章摘要。
    supplements = tuple(
        block("分章补充 · " + ch["title"], ch["brief"], ch["brief_anchor_refs"])
        for ch in result.chapters
        if set(data["brief_anchor_refs"]).isdisjoint(ch["brief_anchor_refs"])
        and not any(
            s["text"].strip() == ch["brief"].strip()
            and set(ch["brief_anchor_refs"]).issubset(s["anchor_refs"])
            for s in ch["sections"]
        )
    )
    sections = supplements + tuple(
        block(s["heading"], s["text"], s["anchor_refs"])
        for item in (data, *result.chapters)
        for s in item["sections"]
    )
    return LiveTranscriptSummary(
        session_id=session_id,
        content_id=content_id,
        version=canonical_sha256(result.model_dump(mode="json")),
        partial=coverage.partial,
        title=checked(data["title"], list(cited), "直播总结"),
        brief=brief,
        sections=sections,
        citations=tuple(line for ref, line in index.items() if ref in cited),
        gaps=coverage.gaps,
        transcribed_bps=coverage.transcribed_bps,
        limitations=tuple(dict.fromkeys(warnings)),
    )
