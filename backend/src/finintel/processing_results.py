"""直播详情按需读取当前产出。结果按媒体和版本去重，不累计历史任务快照。"""

from bisect import bisect_right
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from pydantic import BaseModel, Field
from sqlalchemy import and_, case, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.models import (
    Document,
    DocumentVersion,
    MediaSegment,
    RecordingRun,
    SourceAnchor,
    Task,
    TimelineEntry,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)
from finintel.history import visible
from finintel.summary_phases import EXTRACTED_PREFIX, LIVE_EXCERPT_HEADING
from finintel.timeline.coverage import _duration, _merge, _subtract
from finintel.transcription.reading_layout import WINDOW_SIZE, ReadingBreaks, SourceLine

type Span = tuple[int, int]
type Layouts = dict[UUID, tuple[SourceLine, ReadingBreaks]]


class ProcessingSnapshot(BaseModel):
    asr_gap_end_ms: int | None = None
    correct_gap_end_ms: int | None = None
    layout_gap_end_ms: int | None = None
    topics_gap_end_ms: int | None = None
    layout_unknown: int | None = None
    layout_simulated: int | None = None
    layout_pending: int | None = None
    duration_ms: int | None = None
    audio_ms: int | None = None
    text_ms: int | None = None
    recognized: int | None = None
    audio_pieces: int | None = None
    corrected: int | None = None
    text_pieces: int | None = None
    proposals: int | None = None
    accepted: int | None = None
    unchanged: int | None = None
    edit_samples: int | None = None
    proposal_samples: int | None = None
    layout_windows: int | None = None
    layout_total: int | None = None
    sentences: int | None = None
    paragraphs: int | None = None
    sentence_breaks: int | None = None
    paragraph_breaks: int | None = None
    topics: int | None = None
    excerpts: int | None = None
    latest_topic_ms: int | None = None
    topic_windows: int | None = None
    topic_waiting: int | None = None
    topic_failed: int | None = None
    asr_until_ms: int | None = None
    correct_until_ms: int | None = None
    layout_until_ms: int | None = None
    topics_until_ms: int | None = None
    timeline_version_id: UUID | None = None
    valid_topic_keys: list[UUID] = Field(default_factory=list)


@dataclass(frozen=True)
class Piece:
    media: UUID
    start: int
    end: int
    line: UUID | None
    part: int | None
    seq: int | None
    raw: UUID | None
    anchor: UUID | None
    text: bool
    corrected: UUID | None
    proposals: int | None
    accepted: int | None
    unchanged: bool


def _array_size(value: Any) -> Any:
    return case((func.jsonb_typeof(value) == "array", func.jsonb_array_length(value)))


async def pieces(db: AsyncSession, session: UUID, content: UUID) -> list[Piece]:
    """只投影计数，校对版本须指回当前原稿。旧字段缺失不能解释成零采纳。"""
    m, s, d, v = MediaSegment, TranscriptSegment, Document, DocumentVersion
    doc, rev = aliased(Document), aliased(DocumentVersion)
    anchor = (
        select(SourceAnchor.id)
        .where(
            SourceAnchor.source_version_id == v.id,
            SourceAnchor.media_segment_id == m.id,
            SourceAnchor.artifact_id == m.artifact_id,
            SourceAnchor.quote_text == v.body,
            SourceAnchor.part_no == s.part_no,
            SourceAnchor.start_ms == m.start_ms,
            SourceAnchor.end_ms == m.end_ms,
        )
        .order_by(SourceAnchor.id)
        .limit(1)
        .correlate(m, s, v)
        .scalar_subquery()
    )
    current = and_(
        rev.id.is_not(None),
        (rev.payload["simulated"].astext == "false") | (rev.origin == "human"),
        func.btrim(rev.body) != "",
        select(VersionInput.version_id)
        .where(
            VersionInput.version_id == rev.id,
            VersionInput.input_version_id == v.id,
            VersionInput.role == "raw_asr",
        )
        .exists(),
    )
    q = (
        select(
            m.id,
            m.start_ms,
            m.end_ms,
            s.id,
            s.part_no,
            s.sequence_no,
            v.id,
            anchor,
            func.btrim(v.body) != "",
            case((current, rev.id)),
            _array_size(rev.payload["proposals"]["proposals"]),
            _array_size(rev.payload["segment"]["edits"]),
            rev.body == v.body,
        )
        .select_from(m)
        .join(RecordingRun, RecordingRun.id == m.run_id)
        .outerjoin(
            s,
            and_(
                s.content_id == content,
                s.artifact_id == m.artifact_id,
                s.start_ms == m.start_ms,
                s.end_ms == m.end_ms,
            ),
        )
        .outerjoin(
            d,
            and_(
                d.id == s.raw_document_id,
                d.content_id == content,
                d.state == "active",
                d.kind == "raw_asr",
            ),
        )
        .outerjoin(
            v,
            and_(
                v.id == d.current_version_id,
                v.document_id == d.id,
                v.payload["simulated"].astext == "false",
            ),
        )
        .outerjoin(
            doc,
            and_(
                doc.id == s.corrected_document_id,
                doc.content_id == content,
                doc.kind == "transcript",
                doc.state == "active",
            ),
        )
        .outerjoin(rev, and_(rev.id == doc.current_version_id, rev.document_id == doc.id))
        .where(m.track == "audio", RecordingRun.session_id == session)
        .order_by(m.start_ms, m.id)
    )
    return [Piece(*row) for row in await db.execute(q)]


def position(spans: Iterable[Span], duration: int | None) -> tuple[int | None, int | None]:
    """连续处理只走到首缺口。也记录下一段的起点，防止把后续已完成区间报为积压。"""
    if not duration:
        return None, None
    merged = _merge(spans)
    if not merged:
        return 0, duration
    if merged[0][0] > 0:
        return 0, merged[0][0]
    end = merged[0][1]
    return end, merged[1][0] if len(merged) > 1 else duration if end < duration else None


def count_layouts(view: ProcessingSnapshot, lines: list[Piece], layouts: Layouts) -> list[Span]:
    windows: dict[tuple[int, int], list[Piece]] = defaultdict(list)
    for p in lines:
        if p.seq is not None and p.part is not None:
            windows[p.part, p.seq // WINDOW_SIZE].append(p)
    spans = []
    sentence = paragraph = 0
    done = unknown = simulated = 0
    closed = False
    for group in windows.values():
        valid = 0
        for p in group:
            item = layouts.get(p.line) if p.line and p.corrected else None
            if not item:
                continue
            line, breaks = item
            if (
                line.raw_version_id != p.raw
                or line.corrected_version_id != p.corrected
                or (line.start_ms, line.end_ms) != (p.start, p.end)
                or line.anchor_id != p.anchor
                or (line.part_no, line.sequence_no) != (p.part, p.seq)
            ):
                continue
            if breaks.simulated or breaks.source == "simulated":
                simulated += 1
                continue
            if breaks.source not in ("model", "deterministic", "settled_fallback"):
                unknown += 1
                continue
            if p == lines[-1]:
                closed = len(line.text) in breaks.paragraph_ends
            spans.append((p.start, p.end))
            valid += 1
            sentence += len(breaks.sentence_ends)
            paragraph += len(breaks.paragraph_ends)
        done += int(valid == len(group))
    view.layout_unknown = unknown
    view.layout_simulated = simulated
    view.layout_pending = len(lines) - len(spans) - simulated - unknown
    view.layout_total = len(windows)
    view.layout_windows = done
    view.sentence_breaks = sentence
    view.paragraph_breaks = paragraph
    # 已验证的正式边界每个只结束一个阅读单元。缺失窗口不能自行封闭半句。
    if closed and len(spans) == len(lines):
        view.sentences = sentence
        view.paragraphs = paragraph
    return spans


async def timeline_results(
    db: AsyncSession, content: UUID, view: ProcessingSnapshot, lines: list[Piece]
) -> list[Span]:
    d, v, t = Document, DocumentVersion, TimelineEntry
    head = (
        await db.execute(
            select(v.id, v.payload["entry_anchors"], v.payload["corrected_versions"])
            .select_from(d)
            .join(v, and_(v.document_id == d.id, v.id == d.current_version_id))
            .where(
                d.content_id == content,
                d.kind == "timeline",
                d.state == "active",
                v.schema_version == "timeline-live-v1",
                v.payload["simulated"].astext == "false",
            )
        )
    ).one_or_none()
    if not head or not isinstance(head[1], dict) or not isinstance(head[2], dict):
        return []
    version, anchors, corrected = head
    view.timeline_version_id = version
    cites = set(
        await db.scalars(
            select(VersionCitation.anchor_id).where(VersionCitation.version_id == version)
        )
    )
    # 分析位置按发布版本的冻结输入核验，引用只用于统计主题和摘录。
    inputs = set(
        await db.scalars(
            select(VersionInput.input_version_id).where(
                VersionInput.version_id == version, VersionInput.role == "raw_asr"
            )
        )
    )
    analyzed = {
        str(p.anchor): p
        for p in lines
        if p.raw in inputs
        and corrected.get(str(p.anchor)) == (str(p.corrected) if p.corrected else None)
    }
    current = {k: p for k, p in analyzed.items() if p.anchor in cites}
    view.excerpts = 0
    excerpt_refs: set[str] = set()
    for key, start, heading in await db.execute(
        select(t.entry_key, t.start_ms, t.heading)
        .where(t.timeline_version_id == version)
        .order_by(t.position)
    ):
        refs = anchors.get(str(key))
        if (
            not isinstance(refs, list)
            or not refs
            or not all(isinstance(r, str) and r in current for r in refs)
        ):
            continue
        if heading == LIVE_EXCERPT_HEADING or heading.startswith(EXTRACTED_PREFIX):
            excerpt_refs.update(refs)
            view.excerpts += 1
            continue
        view.valid_topic_keys.append(key)
        if start is not None:
            view.latest_topic_ms = max(view.latest_topic_ms or 0, start)
    view.topics = len(view.valid_topic_keys)
    return [(p.start, p.end) for k, p in analyzed.items() if k not in excerpt_refs]


async def topic_windows(
    db: AsyncSession, content: UUID, session: UUID, view: ProcessingSnapshot
) -> None:
    spec = Task.input_manifest["semantic_inputs"]
    q = (
        select(
            Task.input_manifest["topic_window_hash"].astext,
            Task.state,
            Task.result_manifest["result_version_ids"][0].astext,
        )
        .where(
            Task.content_id == content,
            Task.kind.in_(("live.topics", "live.analysis")),
            spec["code"].astext == "PT-003",
            spec["session_id"].astext == str(session),
            visible("task", Task.id),
        )
        .order_by(Task.created_at.desc(), Task.id.desc())
    )
    rows = list(await db.execute(q))
    if not rows or any(not r[0] for r in rows):
        return
    # 仅当前发布链能证明历史窗口曾交付。独立候选和已放弃的分支不能计数。
    versions = await db.execute(
        select(DocumentVersion.id, DocumentVersion.parent_version_id)
        .join(Document, Document.id == DocumentVersion.document_id)
        .where(
            Document.content_id == content,
            Document.state == "active",
            Document.kind == "timeline",
            DocumentVersion.schema_version == "timeline-live-v1",
            DocumentVersion.payload["simulated"].astext == "false",
        )
    )
    parents = {key: parent for key, parent in versions}
    published: set[str] = set()
    cursor = view.timeline_version_id
    while cursor and cursor in parents and str(cursor) not in published:
        published.add(str(cursor))
        cursor = parents[cursor]
    states: dict[str, str] = {}
    for digest, state, version in rows:
        if state == "CANCELLED" or digest in states:
            continue
        if state in ("SUCCESS", "PARTIAL_SUCCESS"):
            if version not in published:
                return
            states[digest] = "done"
        else:
            states[digest] = "failed" if state == "FAILED" else "waiting"
    view.topic_windows = list(states.values()).count("done")
    view.topic_waiting = list(states.values()).count("waiting")
    view.topic_failed = list(states.values()).count("failed")


def summarize_pieces(
    view: ProcessingSnapshot,
    rows: list[Piece],
    empty: list[Span],
    layouts: Layouts,
    clock_gaps: list[Span],
) -> list[Piece]:
    # 一个音频对象映射多条逐字稿时不猜测有效版本。
    unique: dict[UUID, Piece | None] = {}
    for row in rows:
        unique[row.media] = row if row.media not in unique else None
    view.audio_pieces = len(unique)
    text = [p for p in unique.values() if p and p.raw and p.anchor and p.text]
    corrected = [p for p in text if p.corrected]
    view.text_pieces = len(text)
    view.corrected = len(corrected)
    view.unchanged = sum(bool(p.unchanged) for p in corrected)
    edits = [p.accepted for p in corrected if p.accepted is not None]
    proposals = [p.proposals for p in corrected if p.proposals is not None]
    view.edit_samples = len(edits)
    view.proposal_samples = len(proposals)
    view.accepted = sum(edits) if edits else None
    view.proposals = sum(proposals) if proposals else None
    starts = [a for a, _ in empty]
    silent = [
        (p.start, p.end)
        for p in unique.values()
        if p
        and p.raw
        and not p.text
        and (i := bisect_right(starts, p.start))
        and p.end <= empty[i - 1][1]
    ]
    view.recognized = len(text) + len(silent)
    raw = [(p.start, p.end) for p in text]
    view.text_ms = _duration(_merge(raw))
    spans = count_layouts(view, text, layouts)
    if rows:
        bridges = silent + clock_gaps
        view.asr_until_ms, view.asr_gap_end_ms = position(raw + bridges, view.duration_ms)
        view.correct_until_ms, view.correct_gap_end_ms = position(
            [(p.start, p.end) for p in corrected] + bridges, view.duration_ms
        )
        view.layout_until_ms, view.layout_gap_end_ms = position(spans + bridges, view.duration_ms)
    return text


async def populate_results(
    db: AsyncSession,
    session: UUID,
    content: UUID,
    view: ProcessingSnapshot,
    duration: int,
    layouts: Layouts,
    empty: list[Span],
    audio_ms: int,
    verified_clock: bool,
) -> None:
    view.duration_ms = duration or None
    view.audio_ms = audio_ms
    rows = await pieces(db, session, content)
    clock_gaps = []
    if verified_clock:
        clock_gaps = _subtract([(0, duration)], _merge((p.start, p.end) for p in rows))
    lines = summarize_pieces(view, rows, empty, layouts, clock_gaps)
    analyzed = await timeline_results(db, content, view, lines)
    if rows:
        view.topics_until_ms, view.topics_gap_end_ms = position(
            analyzed + empty + clock_gaps, view.duration_ms
        )
    await topic_windows(db, content, session, view)
