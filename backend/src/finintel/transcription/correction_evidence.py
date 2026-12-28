"""只读展示已发布的校对依据。重点复核提示不参与模型路由和修改采纳。"""

import re
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, ValidationError, computed_field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.models import (
    Document,
    DocumentVersion,
    SourceAnchor,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)

from .candidates import _NUMERIC, _SEMANTIC
from .provenance import correction_source

if TYPE_CHECKING:
    from finintel.live_documents import Line

Text = Annotated[str, Field(min_length=1, max_length=4000)]


# 直播阅读还需提示相对日期与把推测改成确定表述等情形。只用于提示，不改写采纳规则。
_REVIEW_TERMS = re.compile(
    r"昨[天日]|今[天日]|明[天日]|后天|前天|[上本下这](?:周|月|季度)|[去今明]年|"
    r"可能|预计|或许|大概|大约|不一定|不确定|有望|倾向|肯定|必然|一定|"
    r"买入|卖出|做多|做空|看多|看空|利多|利空|加仓|减仓|持有|清仓|"
    r"基点|百分点|日元|欧元|万元|每股|亿元|港元|千克|公里|‰|−|两"
)


def _attention(original: str, replacement: str) -> bool:
    return (
        _NUMERIC.search(original) is not None
        or _NUMERIC.search(replacement) is not None
        or _SEMANTIC.findall(original) != _SEMANTIC.findall(replacement)
        or _REVIEW_TERMS.findall(original) != _REVIEW_TERMS.findall(replacement)
    )


class TranscriptCorrectionEdit(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    start: int = Field(ge=0)
    end: int = Field(ge=1)
    original: str = Field(min_length=1, max_length=2000)
    replacement: str = Field(max_length=2000)
    reason: Text
    kind: Literal["punctuation", "term", "asr", "format"]

    @computed_field
    def attention(self) -> bool:
        return _attention(self.original, self.replacement)


class TranscriptUncertainTerm(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    text: Text
    reason: Text
    candidates: list[Text] = Field(max_length=10)

    @computed_field
    def attention(self) -> bool:
        return any(_attention(self.text, candidate) for candidate in self.candidates or [""])


class TranscriptCorrectionEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    source: Literal["model", "legacy", "simulated"]
    edits: list[TranscriptCorrectionEdit] = Field(max_length=200)
    uncertain_terms: list[TranscriptUncertainTerm] = Field(max_length=200)


def project_evidence(
    line: "Line",
    version_id: UUID,
    raw_id: UUID,
    anchor_id: UUID,
    source: object,
    segment: object,
) -> TranscriptCorrectionEvidence | None:
    """只认同一版原文上可完整重放的修改，待核对候选没有可靠字符位置。"""
    raw = line.raw_text
    if (
        not raw
        or not raw.strip()
        or len(line.text) > 20000
        or not line.text.strip()
        or (version_id, raw_id, anchor_id)
        != (line.corrected_version_id, line.raw_version_id, line.anchor_id)
        or not isinstance(segment, dict)
        or set(segment) != {"segment_ref", "corrected_text", "edits", "uncertain_terms"}
        or segment.get("segment_ref") != str(line.id)
        or segment.get("corrected_text") != line.text
    ):
        return None
    try:
        evidence = TranscriptCorrectionEvidence.model_validate(
            {
                "source": source,
                "edits": segment.get("edits"),
                "uncertain_terms": segment.get("uncertain_terms"),
            }
        )
    except ValidationError:
        return None
    if evidence.source == "legacy" and (evidence.edits or evidence.uncertain_terms):
        return None
    return evidence if edits_reproduce(raw, line.text, evidence.edits) else None


def edits_reproduce(raw: str, result: str, edits: list[TranscriptCorrectionEdit]) -> bool:
    """阅读页和历史任务都以原稿码点为坐标，整组重放成功才可定位。"""
    replay: list[str] = []
    cursor = 0
    for edit in sorted(edits, key=lambda item: item.start):
        if not (
            cursor <= edit.start < edit.end <= len(raw)
            and raw[edit.start : edit.end] == edit.original
        ):
            return False
        replay.extend((raw[cursor : edit.start], edit.replacement))
        cursor = edit.end
    replay.append(raw[cursor:])
    return "".join(replay) == result


async def attach_correction_evidence(
    db: AsyncSession, content_id: UUID, items: list["Line"]
) -> None:
    # 用本页发布版本限定同一批查询。翻页探测行、无原稿和未校对分片都不查。
    page = {
        item.corrected_version_id: item
        for item in items
        if item.corrected_version_id is not None and item.raw_text
    }
    if not page:
        return
    raw_doc = aliased(Document)
    raw = aliased(DocumentVersion)
    version = DocumentVersion
    segment = TranscriptSegment
    anchor = SourceAnchor
    # 上下文可有多个来源，目标原始输入必须唯一。
    inputs = (
        select(func.count())
        .select_from(VersionInput)
        .where(VersionInput.version_id == version.id, VersionInput.role == "raw_asr")
        .correlate(version)
        .scalar_subquery()
    )
    rows = await db.execute(
        select(
            version.id,
            raw.id,
            anchor.id,
            correction_source(version, Document),
            version.payload["segment"],
        )
        .select_from(version)
        .join(Document, Document.id == version.document_id)
        .join(segment, segment.corrected_document_id == Document.id)
        .join(VersionInput, VersionInput.version_id == version.id)
        .join(raw, raw.id == VersionInput.input_version_id)
        .join(raw_doc, raw_doc.id == raw.document_id)
        .join(VersionCitation, VersionCitation.version_id == version.id)
        .join(anchor, anchor.id == VersionCitation.anchor_id)
        .where(
            version.id.in_(page.keys()),
            version.schema_version == "transcript-correction.v1",
            version.origin.in_(("ai", "system")),
            Document.current_version_id == version.id,
            Document.kind == "transcript",
            Document.content_id == content_id,
            Document.state == "active",
            segment.content_id == content_id,
            segment.raw_document_id == raw_doc.id,
            raw_doc.current_version_id == raw.id,
            raw_doc.kind == "raw_asr",
            raw_doc.content_id == content_id,
            raw_doc.state == "active",
            raw.schema_version == "raw_asr.v1",
            VersionInput.role == "raw_asr",
            inputs == 1,
            VersionCitation.position == 0,
            anchor.source_version_id == raw.id,
            anchor.quote_text == raw.body,
            anchor.precision == segment.precision,
            anchor.part_no == segment.part_no,
            anchor.start_ms == segment.start_ms,
            anchor.end_ms == segment.end_ms,
        )
        .limit(len(page))
    )
    for key, raw_id, anchor_id, source, data in rows:
        if line := page.get(key):
            line.correction_evidence = project_evidence(line, key, raw_id, anchor_id, source, data)
