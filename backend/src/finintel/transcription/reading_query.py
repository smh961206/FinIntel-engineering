"""逐字稿、重算与直播覆盖共用冻结窗口和来源校验。"""

from collections import defaultdict
from typing import Any
from uuid import UUID

from pydantic import ValidationError
from sqlalchemy import Select, and_, case, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.models import (
    Document,
    DocumentVersion,
    LiveSession,
    RecordingGap,
    SourceAnchor,
    TranscriptSegment,
)
from finintel.timeline.audio_gaps import audio_gaps

from .provenance import validated_model
from .reading_layout import (
    SCHEMA_VERSION,
    WINDOW_SIZE,
    AudioBoundaries,
    ReadingBreaks,
    ReadingSource,
    SourceLine,
    candidates,
    compile_selection,
    complete_sentence_offsets,
    document_id,
    input_digest,
    needs_semantic_selection,
    system_selection,
    target_lines,
    window_boundaries,
)


async def audio_boundaries(
    db: AsyncSession, content_id: UUID, *, lock: bool = False
) -> AudioBoundaries | None:
    """按实际音频空洞和登记证据定位左片，不把回放差、接收时延当作音频缺口。"""
    session = (
        await db.execute(
            select(
                LiveSession.id,
                select(RecordingGap.id).where(RecordingGap.session_id == LiveSession.id).exists(),
            ).where(LiveSession.content_id == content_id)
        )
    ).one_or_none()
    if session is None:
        return None
    if not session[1]:
        return frozenset()
    spans = await audio_gaps(db, session[0], lock=lock)
    if not spans:
        return frozenset()
    left, right = TranscriptSegment, aliased(TranscriptSegment)
    # 只查询相邻片边界，翻页末片也能核对下一片。不按间隔秒数猜测断流。
    pairs = await db.execute(
        select(left.part_no, left.sequence_no, left.end_ms, right.start_ms)
        .select_from(left)
        .join(
            right,
            and_(
                right.content_id == left.content_id,
                right.part_no == left.part_no,
                right.sequence_no == left.sequence_no + 1,
            ),
        )
        .where(left.content_id == content_id, left.end_ms < right.start_ms)
    )
    return frozenset(
        (part, seq)
        for part, seq, start, end in pairs
        if any(g.start_ms < end and (g.end_ms is None or g.end_ms > start) for g in spans)
    )


def line_query(content_id: UUID, *, include_raw: bool = False) -> Select[*tuple[Any, ...]]:
    segment = TranscriptSegment
    corrected = aliased(Document)
    version = aliased(DocumentVersion)
    # 锚点必须来自同一原始版本、同一分片，无法定位时由调用方报告缺失。
    anchor = (
        select(SourceAnchor.id)
        .where(
            SourceAnchor.source_version_id == DocumentVersion.id,
            SourceAnchor.part_no == segment.part_no,
            SourceAnchor.start_ms == segment.start_ms,
            SourceAnchor.end_ms == segment.end_ms,
        )
        .order_by(SourceAnchor.id)
        .limit(1)
        .correlate(segment, DocumentVersion)
        .scalar_subquery()
    )
    query = (
        select(
            segment.id,
            segment.part_no,
            segment.sequence_no,
            segment.start_ms,
            segment.end_ms,
            segment.precision,
            DocumentVersion.id.label("raw_version_id"),
            version.id.label("corrected_version_id"),
            anchor.label("anchor_id"),
            func.coalesce(version.body, DocumentVersion.body).label("text"),
        )
        .select_from(segment)
        .outerjoin(
            Document,
            and_(
                Document.id == segment.raw_document_id,
                Document.content_id == content_id,
                Document.kind == "raw_asr",
            ),
        )
        .outerjoin(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .outerjoin(
            corrected,
            and_(
                corrected.id == segment.corrected_document_id,
                corrected.content_id == content_id,
                corrected.kind == "transcript",
            ),
        )
        .outerjoin(version, version.id == corrected.current_version_id)
        .where(segment.content_id == content_id)
        .order_by(segment.part_no, segment.sequence_no)
    )
    if not include_raw:
        return query
    # 仅阅读接口展示双稿。排版、摘要与提示词继续使用冻结的单稿投影。
    return query.add_columns(
        case(
            (
                and_(
                    DocumentVersion.document_id == Document.id, version.document_id == corrected.id
                ),
                DocumentVersion.body,
            )
        ).label("raw_text")
    )


def reading_source(
    version: DocumentVersion, *, model_verified: bool, has_choice: bool
) -> ReadingSource:
    payload = version.payload
    if payload.get("simulated") is True:
        return "simulated"
    if payload.get("simulated") is not False:
        return "unknown"
    if version.origin == "ai" and model_verified and "boundary_after" not in payload:
        return "model"
    if version.origin == "system" and version.agent_run_id is None:
        if "boundary_after" not in payload:
            return "unknown" if has_choice else "deterministic"
        failed = payload["boundary_after"]
        if isinstance(failed, str):
            try:
                UUID(failed)
            except ValueError:
                return "unknown"
            return "settled_fallback"
    return "unknown"


def checked_window(
    snapshot: tuple[SourceLine, ...],
    window: int,
    layout: DocumentVersion,
    *,
    model_verified: bool,
    boundaries: AudioBoundaries | None = None,
) -> dict[UUID, tuple[SourceLine, ReadingBreaks]]:
    annotations = layout.payload.get("annotations")
    if not isinstance(annotations, dict) or layout.input_hash != input_digest(snapshot):
        return {}
    options = candidates(snapshot, window, window_boundaries(snapshot, boundaries))
    allowed = complete_sentence_offsets(options)
    source = reading_source(
        layout, model_verified=model_verified, has_choice=needs_semantic_selection(options)
    )
    fallback = compile_selection(options, system_selection(options))
    result = {}
    for line in target_lines(snapshot, window):
        raw = annotations.get(str(line.id))
        if not isinstance(raw, dict) or not line.text.strip():
            continue
        try:
            breaks = ReadingBreaks.model_validate(
                {
                    **raw,
                    "layout_version_id": layout.id,
                    "simulated": layout.payload.get("simulated", False),
                    "source": source,
                }
            )
        except ValidationError:
            continue
        # 旧版曾选中逗号后的半句。只能展示当前原文可证明的句界和必选中断。
        if not set(breaks.sentence_ends) <= allowed.get(line.id, set()) or any(
            c.required and c.segment_id == line.id and c.offset not in breaks.paragraph_ends
            for c in options
        ):
            # 只重建可追溯、候选范围内的旧断点。不能拿系统结果冒充模型分段。
            known = {c.offset for c in options if c.segment_id == line.id}
            # 早期系统版可能包含旧规则下的逗号句界。只用当前原文重建，
            # 不采纳来源不明的选择，也不把缺失的补偿凭据解释成已结算。
            system_only = (
                layout.origin == "system"
                and layout.agent_run_id is None
                and layout.payload.get("simulated") is False
                and "boundary_after" not in layout.payload
            )
            if (
                source not in ("model", "deterministic", "settled_fallback") and not system_only
            ) or not set(breaks.sentence_ends) <= known:
                continue
            breaks = ReadingBreaks.model_validate(
                {
                    **fallback[str(line.id)],
                    "layout_version_id": layout.id,
                    "simulated": False,
                    "source": "deterministic",
                }
            )
        result[line.id] = (line, breaks)
    return result


async def current_layouts(
    db: AsyncSession,
    content_id: UUID,
    windows: set[tuple[int, int]] | None = None,
    *,
    boundaries: AudioBoundaries | None = None,
) -> dict[UUID, tuple[SourceLine, ReadingBreaks]]:
    """分页按涉及窗口及邻文取数，整场统计也只批量读取一次版本和一次原文。"""
    if windows == set():
        return {}
    query = (
        select(DocumentVersion, validated_model(DocumentVersion, Document, "PT-026"))
        .join(Document, Document.current_version_id == DocumentVersion.id)
        .where(
            Document.content_id == content_id,
            Document.kind == "transcript",
            Document.state == "active",
            DocumentVersion.schema_version == SCHEMA_VERSION,
        )
    )
    if windows is not None:
        query = query.where(
            Document.id.in_([document_id(content_id, part, w) for part, w in windows])
        )
    versions = {v.document_id: (v, verified) for v, verified in await db.execute(query)}
    if not versions:
        return {}
    if boundaries is None:
        boundaries = await audio_boundaries(db, content_id)
    lines = line_query(content_id)
    if windows is not None:
        positions = {
            (part, seq)
            for part, w in windows
            for seq in range(max(0, w * WINDOW_SIZE - 1), (w + 1) * WINDOW_SIZE + 1)
        }
        lines = lines.where(
            tuple_(TranscriptSegment.part_no, TranscriptSegment.sequence_no).in_(positions)
        )
    grouped: dict[tuple[int, int], list[SourceLine]] = defaultdict(list)
    invalid = set()
    for row in (await db.execute(lines)).mappings():
        part, seq = row["part_no"], row["sequence_no"]
        w, index = divmod(seq, WINDOW_SIZE)
        keys = [(part, w)]
        if index == 0 and w:
            keys.append((part, w - 1))
        if index == WINDOW_SIZE - 1:
            keys.append((part, w + 1))
        try:
            line = SourceLine.model_validate(row)
        except ValidationError:
            invalid.update(keys)
            continue
        for key in keys:
            grouped[key].append(line)
    result = {}
    for part, window in grouped.keys() - invalid:
        entry = versions.get(document_id(content_id, part, window))
        if entry:
            result.update(
                checked_window(
                    tuple(grouped[part, window]),
                    window,
                    entry[0],
                    model_verified=entry[1],
                    boundaries=boundaries,
                )
            )
    return result
