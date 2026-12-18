"""只读核对合成场次当前部分报告中的摘录与音频分片。"""

import asyncio
from pathlib import Path
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Document,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    SearchChunk,
    SourceAnchor,
    VersionInput,
)
from finintel.db.session import Database
from finintel.recording.mapping import VideoMapping, map_audio

from .partial_report import _request, _snapshot
from .report_index import REVISION, _source, pieces, segment
from .trace_audio import AudioProbe, AudioStatus, prepare_audio


class TraceItem(BaseModel):
    model_config = ConfigDict(frozen=True)
    chunk_no: int
    anchor_id: UUID
    raw_version_id: UUID
    segment_id: UUID
    artifact_id: UUID
    run_id: UUID
    sequence_no: int
    start_ms: int
    end_ms: int
    precision: str
    video_mapping: VideoMapping
    audio_status: AudioStatus


class TracePage(BaseModel):
    model_config = ConfigDict(frozen=True)
    session_id: UUID
    version_id: UUID
    items: tuple[TraceItem, ...]


async def _trace(
    db: AsyncSession, session_id: UUID, tokens: str, limit: int
) -> tuple[TracePage, dict[UUID, AudioProbe]]:
    # 复用发布路径，重新核对同场逐字稿、音频归属、区间和校对版本。
    coverage, spec, _, head = await _snapshot(db, session_id)
    if not head or head.input_hash != spec.digest:
        raise ValueError("报告不存在或覆盖快照已变化")
    version, refs = await _source(db, head.id, spec.content_id)
    report = version.payload["report"]
    expected = _request(coverage, spec).fake_chat_outputs[0]
    if not isinstance(expected, dict) or expected["output"] != report:
        raise ValueError("摘录与来源不一致")
    parts = pieces(version.body, report["sections"], refs)
    hits = SearchChunk.search_vector.op("@@")(func.plainto_tsquery("simple", tokens))
    rows = (
        await db.execute(
            select(SearchChunk, hits)
            .where(SearchChunk.version_id == head.id, SearchChunk.index_revision == REVISION)
            .order_by(SearchChunk.chunk_no)
        )
    ).all()
    if len(parts) != len(rows):
        raise ValueError("索引未就绪或分块缺失")
    held = (
        select(MediaHold.id)
        .where(MediaHold.artifact_id == MediaArtifact.id, MediaHold.released_at.is_(None))
        .exists()
    )
    links = (
        select(SourceAnchor, MediaSegment, MediaArtifact, MediaBlob, held, func.now())
        .join(MediaSegment, MediaSegment.id == SourceAnchor.media_segment_id)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .join(VersionInput, VersionInput.input_version_id == SourceAnchor.source_version_id)
        .join(Document, Document.current_version_id == SourceAnchor.source_version_id)
        .where(
            SourceAnchor.id.in_(refs),
            VersionInput.version_id == head.id,
            VersionInput.role == "raw_asr",
            Document.state == "active",
            Document.content_id == spec.content_id,
            Document.kind == "raw_asr",
        )
    )
    sources = {row[0].id: row for row in await db.execute(links)}
    probes: dict[UUID, AudioProbe] = {}
    if sources.keys() != set(refs):
        raise ValueError("原稿引用不完整")
    items: list[TraceItem] = []
    for i, (chunk, matched) in enumerate(rows):
        if chunk.chunk_no != i or (chunk.body, chunk.anchor_id, chunk.segmented_text) != parts[i]:
            raise ValueError("索引与当前报告不一致")
        if not matched or chunk.anchor_id is None or len(items) >= limit:
            continue
        anchor, media, artifact, blob, protected, now = sources[chunk.anchor_id]
        status = prepare_audio(media, artifact, blob, protected, now)
        if isinstance(status, AudioProbe):
            probes[media.id] = status
            status = "NOT_CHECKED"
        items.append(
            TraceItem(
                chunk_no=i,
                anchor_id=anchor.id,
                raw_version_id=anchor.source_version_id,
                segment_id=media.id,
                artifact_id=media.artifact_id,
                run_id=media.run_id,
                sequence_no=media.sequence_no,
                start_ms=media.start_ms,
                end_ms=media.end_ms,
                precision=anchor.precision,
                video_mapping=await map_audio(db, session_id, media.id),
                audio_status=status,
            )
        )
    return TracePage(session_id=session_id, version_id=head.id, items=tuple(items)), probes


async def trace_report(
    database: Database, session_id: UUID, query: str, *, limit: int = 10, root: Path | None = None
) -> TracePage:
    if not 1 <= limit <= 50 or not 1 <= len(query) <= 64 or not (tokens := segment(query)):
        raise ValueError("查询或数量无效")
    async with database.session() as db, db.begin():
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        try:
            page, probes = await _trace(db, session_id, tokens, limit)
        except (KeyError, TypeError, AttributeError, IndexError) as exc:
            raise ValueError("报告数据格式异常") from exc
    if root is None or not probes:
        return page
    items = []
    for item in page.items:
        if probe := probes.get(item.segment_id):
            status = await asyncio.to_thread(probe.check, root)
            item = item.model_copy(update={"audio_status": status})
        items.append(item)
    return page.model_copy(update={"items": tuple(items)})
