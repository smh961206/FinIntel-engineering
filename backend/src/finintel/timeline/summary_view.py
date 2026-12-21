"""整场总结的冻结读取投影。引用、回放位置均来自本场登记证据。"""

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

    def block(heading: str, text: str, refs: list[str]) -> SummaryBlock:
        if not refs or not set(refs).issubset(index):
            raise ValueError("总结包含未登记的引用")
        cited.update(refs)
        ids = sorted(dict.fromkeys(refs), key=lambda ref: index[ref].start_ms)
        return SummaryBlock(
            heading=heading, text=text, anchor_ids=tuple(index[k].anchor_id for k in ids)
        )

    data = result.report
    brief = block("核心摘要", data["brief"], data["brief_anchor_refs"])
    sections = tuple(
        block(s["heading"], s["text"], s["anchor_refs"])
        for item in (data, *result.chapters)
        for s in item["sections"]
    )
    return LiveTranscriptSummary(
        session_id=session_id,
        content_id=content_id,
        version=canonical_sha256(result.model_dump(mode="json")),
        partial=coverage.partial,
        title=data["title"],
        brief=brief,
        sections=sections,
        citations=tuple(line for ref, line in index.items() if ref in cited),
        gaps=coverage.gaps,
        transcribed_bps=coverage.transcribed_bps,
        limitations=result.limitations,
    )
