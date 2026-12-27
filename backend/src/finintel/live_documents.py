"""从不可变版本读取逐字稿和时间轴，禁止跨内容拼接。"""

from asyncio import to_thread
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field, ValidationError, model_validator
from sqlalchemy import select, tuple_

from finintel.db.models import (
    Content,
    Document,
    DocumentVersion,
    LiveSession,
    MediaSegment,
    TimelineEntry,
    TranscriptSegment,
)
from finintel.db.session import Database
from finintel.timeline.final_store import current
from finintel.timeline.summary_view import LiveTranscriptSummary, published_summary
from finintel.transcription.alignment import TranscriptWordTime, read_alignment
from finintel.transcription.correction_evidence import (
    TranscriptCorrectionEvidence,
    attach_correction_evidence,
)
from finintel.transcription.pause_alignment import speech_times
from finintel.transcription.reading_layout import WINDOW_SIZE, ReadingBreaks, SourceLine
from finintel.transcription.reading_query import audio_boundaries, current_layouts
from finintel.transcription.reading_query import line_query as line_query


class Line(BaseModel):
    id: UUID
    part_no: int
    sequence_no: int
    start_ms: int
    end_ms: int
    precision: str
    raw_version_id: UUID
    corrected_version_id: UUID | None
    anchor_id: UUID
    text: str
    raw_text: str | None = Field(default=None, exclude_if=lambda value: value is None)
    correction_evidence: TranscriptCorrectionEvidence | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    raw_word_times: list[TranscriptWordTime] = Field(
        default_factory=list, exclude_if=lambda value: not value
    )
    word_times: list[TranscriptWordTime] = Field(default_factory=list)
    reading_breaks: ReadingBreaks | None = None
    audio_gap_after: bool | None = None


class Lines(BaseModel):
    items: list[Line]
    next_cursor: str | None


class Topic(BaseModel):
    entry_key: UUID
    position: int
    heading: str
    summary: str
    state: str
    part_no: int | None
    start_ms: int | None
    end_ms: int | None
    anchor_ids: list[UUID]


class MissingRange(BaseModel):
    start_ms: int = Field(ge=0)
    end_ms: int
    reason: str = Field(min_length=1)

    @model_validator(mode="after")
    def valid_range(self) -> "MissingRange":
        if self.end_ms <= self.start_ms:
            raise ValueError("时间缺口无效")
        return self


class Timeline(BaseModel):
    version_id: UUID
    content_id: UUID
    entries: list[Topic]
    missing_ranges: list[MissingRange]


def mount_documents(router: APIRouter, database: Database) -> None:
    @router.get("/contents/{content_id}/transcript", operation_id="getTranscriptSegments")
    async def transcript(
        content_id: UUID,
        version_id: UUID | None = None,
        include_raw: bool = False,
        part_no: Annotated[int | None, Query(ge=0)] = None,
        from_ms: Annotated[int | None, Query(ge=0)] = None,
        to_ms: Annotated[int | None, Query(ge=0)] = None,
        cursor: UUID | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
    ) -> Lines:
        if version_id is not None:
            raise HTTPException(501, "尚未接入逐字稿历史版本清单")
        if from_ms is not None and to_ms is not None and from_ms >= to_ms:
            raise HTTPException(422, "时间范围无效")
        query = line_query(content_id, include_raw=include_raw)
        segment = TranscriptSegment
        if part_no is not None:
            query = query.where(segment.part_no == part_no)
        if from_ms is not None:
            query = query.where(segment.end_ms > from_ms)
        if to_ms is not None:
            query = query.where(segment.start_ms < to_ms)
        async with database.session() as db:
            if not await db.scalar(select(Content.id).where(Content.id == content_id)):
                raise HTTPException(404, "内容不存在")
            if cursor:
                key = (
                    await db.execute(
                        select(segment.part_no, segment.sequence_no).where(
                            segment.content_id == content_id, segment.id == cursor
                        )
                    )
                ).one_or_none()
                if key is None:
                    raise HTTPException(422, "逐字稿游标无效")
                query = query.where(tuple_(segment.part_no, segment.sequence_no) > tuple(key))
            rows = (await db.execute(query.limit(limit + 1))).mappings().all()
            try:
                items = [Line.model_validate(row) for row in rows[:limit]]
            except ValidationError as exc:
                raise HTTPException(503, "原始稿或证据锚点缺失") from exc
            onsets = await db.execute(
                select(segment.id, MediaSegment.source_pts["speech"]["onsets"])
                .join(MediaSegment, MediaSegment.artifact_id == segment.artifact_id)
                .where(
                    segment.content_id == content_id,
                    segment.id.in_([item.id for item in items]),
                    MediaSegment.start_ms == segment.start_ms,
                    MediaSegment.end_ms == segment.end_ms,
                    MediaSegment.source_pts["speech"]["version"].astext == "pause-v1",
                )
            )
            timings = {key: value for key, value in onsets}
            if include_raw:
                await attach_correction_evidence(db, content_id, items)
            windows = {(line.part_no, line.sequence_no // WINDOW_SIZE) for line in items}
            gaps = await audio_boundaries(db, content_id) if windows else None
            layouts = await current_layouts(db, content_id, windows, boundaries=gaps or frozenset())
            for line in items:
                if gaps is not None:
                    line.audio_gap_after = (line.part_no, line.sequence_no) in gaps
                entry = layouts.get(line.id)
                if entry and entry[0] == SourceLine.model_validate(line, from_attributes=True):
                    line.reading_breaks = entry[1]

        def attach_times() -> None:
            for item in items:
                # 原稿仅取独立的原版校时证据，禁止套用校对稿偏移或按停顿推算。
                if item.raw_text and item.raw_text.strip():
                    item.raw_word_times = read_alignment(
                        content_id,
                        item.id,
                        item.raw_version_id,
                        None,
                        item.start_ms,
                        item.end_ms,
                        item.raw_text,
                    )
                # 仅精确匹配版本、正文和媒体范围的离线复核结果可覆盖旧停顿。
                if not item.text.strip():
                    continue
                item.word_times = read_alignment(
                    content_id,
                    item.id,
                    item.raw_version_id,
                    item.corrected_version_id,
                    item.start_ms,
                    item.end_ms,
                    item.text,
                )
                if not item.word_times and item.id in timings:
                    item.word_times = speech_times(
                        item.text, item.start_ms, item.end_ms, timings[item.id]
                    )

        await to_thread(attach_times)
        return Lines(items=items, next_cursor=str(items[-1].id) if len(rows) > limit else None)

    @router.get(
        "/contents/{content_id}/live-summary",
        operation_id="getLiveSummary",
        response_model=LiveTranscriptSummary,
        responses={204: {"description": "尚无整场总结"}},
    )
    async def live_summary(
        content_id: UUID, response: Response
    ) -> LiveTranscriptSummary | Response:
        async with database.session() as db:
            ids = (
                await db.scalars(
                    select(LiveSession.id)
                    .join(Content, Content.id == LiveSession.content_id)
                    .where(
                        Content.id == content_id,
                        Content.kind == "live",
                        Content.archived_at.is_(None),
                        Content.merged_into_id.is_(None),
                    )
                    .limit(2)
                )
            ).all()
            if not ids:
                raise HTTPException(404, "直播不存在")
            if len(ids) != 1:
                raise HTTPException(409, "直播场次不唯一")
            try:
                _, head = await current(db, ids[0], content_id)
                if not head:
                    return Response(status_code=204, headers={"Cache-Control": "no-store"})
                view = published_summary(head.payload)
                if view.simulated or view.session_id != ids[0] or view.content_id != content_id:
                    raise ValueError
                response.headers["ETag"] = f'"{view.version}"'
                response.headers["Cache-Control"] = "no-store"
                return view
            except (ValueError, KeyError) as exc:
                raise HTTPException(409, "总结版本不可用") from exc

    @router.get(
        "/contents/{content_id}/timeline",
        operation_id="getTimeline",
        response_model=Timeline,
        responses={204: {"description": "尚未生成时间轴"}},
    )
    async def timeline(content_id: UUID, version_id: UUID | None = None) -> Timeline | Response:
        query = (
            select(DocumentVersion.id, DocumentVersion.payload)
            .join(Document, Document.id == DocumentVersion.document_id)
            .where(
                Document.content_id == content_id,
                Document.kind == "timeline",
                DocumentVersion.id == (version_id or Document.current_version_id),
            )
        )
        async with database.session() as db:
            versions = (await db.execute(query.limit(2))).all()
            if not versions:
                if version_id is None and await db.get(Content, content_id) is not None:
                    return Response(status_code=204, headers={"Cache-Control": "no-store"})
                raise HTTPException(404, "时间轴版本不存在")
            if len(versions) != 1:
                raise HTTPException(409, "存在多个时间轴，请指定版本")
            key, payload = versions[0]
            entries = (
                await db.scalars(
                    select(TimelineEntry)
                    .where(TimelineEntry.timeline_version_id == key)
                    .order_by(TimelineEntry.position)
                )
            ).all()
            references = payload.get("entry_anchors")
            if references is not None and (
                not isinstance(references, dict)
                or any(
                    not isinstance(references.get(str(e.entry_key)), list)
                    or not references[str(e.entry_key)]
                    or references[str(e.entry_key)][0] != str(e.anchor_id)
                    for e in entries
                )
            ):
                raise HTTPException(503, "时间轴引用不完整")
            topics = [
                Topic(
                    entry_key=e.entry_key,
                    position=e.position,
                    heading=e.heading,
                    summary=e.summary,
                    state=e.state,
                    part_no=e.part_no,
                    start_ms=e.start_ms,
                    end_ms=e.end_ms,
                    anchor_ids=references[str(e.entry_key)]
                    if references is not None
                    else ([e.anchor_id] if e.anchor_id else []),
                )
                for e in entries
            ]
        try:
            return Timeline(
                version_id=key,
                content_id=content_id,
                entries=topics,
                missing_ranges=payload["missing_ranges"],
            )
        except (KeyError, ValidationError) as exc:
            raise HTTPException(503, "时间轴缺口信息不可用") from exc
