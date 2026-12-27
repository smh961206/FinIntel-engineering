"""下播后按已登记的会话媒体偏移统计。不得把墙钟差当作源媒体长度。"""

from collections.abc import Iterable
from datetime import datetime
from uuid import UUID

from pydantic import AwareDatetime, BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import ASRResponse
from finintel.db.models import (
    AgentRun,
    Content,
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaSegment,
    RecordingRun,
    SourceAnchor,
    TranscriptSegment,
)
from finintel.recording.audio_boundary import verified_audio_gaps

from .audio_gaps import audio_gaps
from .revision import read_inputs

type Span = tuple[int, int]

AUDIO_CLOCK_NOTE = "音视频时钟起点不同。已核验音轨覆盖录像结尾，覆盖率仍按登记时长计算。"


class _Snapshot(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Missing(_Snapshot):
    start_ms: int
    end_ms: int | None
    reason: str
    precision: str


class Line(_Snapshot):
    anchor_id: UUID
    raw_version_id: UUID
    corrected_version_id: UUID | None
    start_ms: int
    end_ms: int
    precision: str
    raw_text: str
    text: str


class Coverage(_Snapshot):
    session_id: UUID
    content_id: UUID
    ended_at: AwareDatetime
    sealed_at: AwareDatetime
    duration_ms: int | None
    audio_ms: int
    transcribed_ms: int
    corrected_ms: int
    audio_bps: int | None
    transcribed_bps: int | None
    corrected_bps: int | None
    partial: bool
    gaps: tuple[Missing, ...]
    lines: tuple[Line, ...]
    # 旧版已发布报告没有此字段；默认 0 保持快照可读。
    no_speech_ms: int = 0


def _verified_no_speech(response: ASRResponse, run_state: str | None) -> bool:
    """只认真实结算且最终为空的识别响应。不能据此断定原始音轨静音。"""
    if (
        run_state != "VALIDATED"
        or response.simulated
        or response.text.strip()
        or not (response.provider_request_id or "").strip()
        or response.actual_cost is None
        or response.actual_cost < 0
        or not (response.cost_currency or "").strip()
    ):
        return False
    # 历史单次响应没有 attempts。双次合并记录不能在明细丢失后降级为单次。
    if not response.attempts:
        return response.usage.requests == 1
    if response.usage.requests != 2 or len(response.attempts) != 2:
        return False
    initial, recovery = response.attempts
    billed_seconds = initial.usage.audio_seconds + recovery.usage.audio_seconds
    return (
        (initial.role, initial.preprocessing) == ("initial", "pcm16-v1")
        and (recovery.role, recovery.preprocessing) == ("empty_recovery", "gain-v1")
        and bool(initial.provider_request_id.strip())
        and initial.provider_request_id.strip() != recovery.provider_request_id.strip()
        and recovery.provider_request_id == response.provider_request_id
        and initial.outcome == recovery.outcome == "empty"
        and initial.usage.requests == recovery.usage.requests == 1
        and initial.duration_seconds == recovery.duration_seconds == response.duration_seconds
        and billed_seconds == response.usage.audio_seconds
        and initial.cost_currency == recovery.cost_currency == response.cost_currency
        and initial.actual_cost >= 0
        and recovery.actual_cost >= 0
        and initial.actual_cost + recovery.actual_cost == response.actual_cost
    )


def verified_empty_asr(payload: object, run_state: str | None) -> bool:
    """冻结覆盖与在线进度必须对同一空识别证据作相同判断。"""
    if run_state != "VALIDATED":
        return False
    try:
        response = ASRResponse.model_validate(payload)
    except ValueError:
        return False
    return _verified_no_speech(response, run_state)


def _merge(spans: Iterable[Span]) -> list[Span]:
    result: list[Span] = []
    for start, end in sorted(spans):
        if start < 0 or end <= start:
            raise ValueError("媒体区间无效")
        if result and start <= result[-1][1]:
            result[-1] = (result[-1][0], max(result[-1][1], end))
        else:
            result.append((start, end))
    return result


def _subtract(source: list[Span], excluded: list[Span]) -> list[Span]:
    """两个已归并的半开区间列表，线性求差。"""
    result = []
    i = 0
    for start, end in source:
        while i < len(excluded) and excluded[i][1] <= start:
            i += 1
        while i < len(excluded) and excluded[i][0] < end:
            left, right = excluded[i]
            if start < left:
                result.append((start, left))
            start = max(start, right)
            if right >= end:
                break
            i += 1
        if start < end:
            result.append((start, end))
    return result


def _duration(spans: list[Span]) -> int:
    return sum(end - start for start, end in spans)


def summarize(
    *,
    session_id: UUID,
    content_id: UUID,
    ended_at: datetime,
    sealed_at: datetime,
    extent: int,
    audio: list[Span],
    lines: list[Line],
    gaps: list[Missing],
    silent: Iterable[Span] = (),
    verified_tail: Span | None = None,
    verified_joins: tuple[Span, ...] = (),
) -> Coverage:
    sound = _merge(audio)
    raw = _merge((line.start_ms, line.end_ms) for line in lines)
    silence = _merge(silent)
    corrected = _merge((line.start_ms, line.end_ms) for line in lines if line.corrected_version_id)
    end = max([extent, *(b for _, b in sound), *(g.end_ms or g.start_ms for g in gaps)])
    known = _merge((g.start_ms, g.end_ms) for g in gaps if g.end_ms is not None)
    open_ends = [g.start_ms for g in gaps if g.end_ms is None]
    if open_ends and min(open_ends) < end:
        raise ValueError("开放缺口后存在未核验的媒体或缺口")
    sound = _subtract(sound, known)
    if _subtract(raw, sound):
        raise ValueError("逐字稿超出已登记音频或跨越断流")
    if _subtract(silence, sound):
        raise ValueError("无语音证据超出已登记音频或跨越断流")
    if _duration(_merge(raw + silence)) != _duration(raw) + _duration(silence):
        raise ValueError("无语音证据与逐字稿重叠")
    recognized = _merge(raw + silence)
    missing = list(gaps)
    audio_missing = _subtract([(0, end)], _merge(sound + known))
    if (
        verified_tail is not None
        and not gaps
        and sound
        and sound[0][0] == 0
        and (sound[-1][1], end) == verified_tail
        and audio_missing == [*verified_joins, verified_tail]
    ):
        # 只排除完整匹配的时钟差，登记片长、转写范围及覆盖率分母保持不变。
        audio_missing = []
    for reason, spans in (
        ("AUDIO_MISSING", audio_missing),
        ("ASR_MISSING", _subtract(sound, recognized)),
        ("CORRECTION_MISSING", _subtract(raw, corrected)),
    ):
        missing.extend(
            Missing(start_ms=a, end_ms=b, reason=reason, precision="SEGMENT") for a, b in spans
        )
    duration = None if open_ends or not end else end
    audio_ms, raw_ms, corrected_ms = map(_duration, (sound, raw, corrected))
    no_speech_ms = _duration(silence)
    return Coverage(
        audio_bps=audio_ms * 10000 // duration if duration else None,
        transcribed_bps=raw_ms * 10000 // duration if duration else None,
        corrected_bps=corrected_ms * 10000 // duration if duration else None,
        session_id=session_id,
        content_id=content_id,
        ended_at=ended_at,
        sealed_at=sealed_at,
        duration_ms=duration,
        audio_ms=audio_ms,
        transcribed_ms=raw_ms,
        corrected_ms=corrected_ms,
        partial=bool(missing) or not lines,
        gaps=tuple(
            sorted(missing, key=lambda g: (g.start_ms, g.reason, g.end_ms or -1, g.precision))
        ),
        lines=tuple(sorted(lines, key=lambda line: (line.start_ms, line.end_ms, line.anchor_id))),
        no_speech_ms=no_speech_ms,
    )


async def _lines(
    db: AsyncSession, content: UUID, audio: dict[UUID, MediaSegment], *, lock: bool
) -> tuple[list[Line], list[Span]]:
    query = (
        select(TranscriptSegment)
        .where(TranscriptSegment.content_id == content)
        .order_by(TranscriptSegment.id)
    )
    if lock:
        query = query.with_for_update()
    rows = (await db.scalars(query.execution_options(populate_existing=True))).all()
    docs = {r.raw_document_id for r in rows}
    refs = (
        select(Document.id, DocumentVersion, SourceAnchor)
        .select_from(Document)
        .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        .join(SourceAnchor, SourceAnchor.source_version_id == DocumentVersion.id)
        .where(
            Document.id.in_(docs),
            Document.content_id == content,
            Document.kind == "raw_asr",
            DocumentVersion.document_id == Document.id,
            DocumentVersion.origin == "source",
        )
        .order_by(Document.id, SourceAnchor.id)
    )
    if lock:
        refs = refs.with_for_update()
    sources = {}
    for doc, version, anchor in await db.execute(refs.execution_options(populate_existing=True)):
        if doc in sources:
            raise ValueError("分片原文锚点不唯一")
        sources[doc] = (version, anchor)
    if sources.keys() != docs:
        raise ValueError("缺少可信原文或锚点")
    run_ids = {version.agent_run_id for version, _ in sources.values() if version.agent_run_id}
    run_states = (
        dict(
            (
                await db.execute(
                    select(AgentRun.id, AgentRun.state).where(AgentRun.id.in_(run_ids))
                )
            ).all()
        )
        if run_ids
        else {}
    )
    inputs = await read_inputs(db, content, {a.id for _, a in sources.values()}, lock=lock)
    result: list[Line] = []
    silent: list[Span] = []
    for row in rows:
        version, anchor = sources[row.raw_document_id]
        segment = audio.get(row.artifact_id) if row.artifact_id else None
        if (
            not segment
            or anchor.media_segment_id != segment.id
            or anchor.artifact_id != row.artifact_id
            or row.part_no != 1
            or anchor.part_no != 1
            or not (row.start_ms == segment.start_ms == anchor.start_ms)
            or not (row.end_ms == segment.end_ms == anchor.end_ms)
            or row.precision != anchor.precision
            or anchor.quote_text != version.body
        ):
            raise ValueError("逐字稿、原始证据与音频映射不一致")
        if (
            not (version.body or "").strip()
            and not (version.payload.get("text") or "").strip()
            and anchor.id not in inputs.text
        ):
            # 仅已结算的真实空结果完成了识别。失败、未知或模拟空响应
            # 仍只是未转录区间，不能用来缩短总结范围。
            if verified_empty_asr(
                version.payload,
                run_states.get(version.agent_run_id) if version.agent_run_id is not None else None,
            ):
                silent.append((row.start_ms, row.end_ms))
            # 原始空响应继续保留，但不会被当作语句或人工校对稿。
            continue
        if not (version.body or "").strip() or not inputs.text.get(anchor.id, version.body):
            raise ValueError("逐字稿正文不可用")
        result.append(
            Line(
                anchor_id=anchor.id,
                raw_version_id=version.id,
                corrected_version_id=inputs.corrected.get(anchor.id),
                start_ms=row.start_ms,
                end_ms=row.end_ms,
                precision=row.precision,
                raw_text=version.body,
                text=inputs.text.get(anchor.id, version.body),
            )
        )
    return result, silent


async def read_coverage(db: AsyncSession, session_id: UUID, *, lock: bool = False) -> Coverage:
    live = await db.get(LiveSession, session_id, with_for_update=lock, populate_existing=True)
    if (
        not live
        or live.state not in ("FINALIZING", "CLOSED")
        or live.platform_state != "OFFLINE"
        or not live.ended_at
    ):
        raise ValueError("场次尚未确认下播")
    if lock:
        # 外键检查阻止在发布快照后、事务提交前插入新的逐字稿。
        await db.get(Content, live.content_id, with_for_update=True, populate_existing=True)
    runs = (
        select(RecordingRun)
        .where(RecordingRun.session_id == session_id)
        .order_by(RecordingRun.run_no)
    )
    media = (
        select(MediaSegment, MediaArtifact)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .where(RecordingRun.session_id == session_id)
        .order_by(MediaSegment.id)
    )
    if lock:
        runs = runs.with_for_update()
        media = media.with_for_update()
    extent = 0
    sealed_at = live.ended_at
    tail = False
    for run in await db.scalars(runs.execution_options(populate_existing=True)):
        if not run.ended_at or run.state not in (
            "RECONNECT_WAIT",
            "INTERRUPTED",
            "FAILED",
            "STOPPED",
        ):
            raise ValueError("仍有未终止的录制运行")
        sealed_at = max(sealed_at, run.ended_at)
        last = run.process_info.get("last_end_ms", 0)
        if type(last) is not int or last < 0:
            raise ValueError("封存终点无效")
        extent = max(extent, last)
        tail = bool(run.process_info.get("tail_unverified")) or run.state in (
            "INTERRUPTED",
            "FAILED",
        )
    audio = {}
    for item, artifact in await db.execute(media.execution_options(populate_existing=True)):
        if (
            artifact.content_id != live.content_id
            or artifact.part_no != 1
            or artifact.kind != item.track
        ):
            raise ValueError("媒体归属错误或不支持多分 P")
        extent = max(extent, item.end_ms)
        if item.track == "audio":
            audio[item.artifact_id] = item
    gaps = [
        Missing(start_ms=g.start_ms, end_ms=g.end_ms, reason=g.reason, precision=g.precision)
        for g in await audio_gaps(db, session_id, lock=lock)
    ]
    if tail and not any(g.end_ms is None for g in gaps):
        gaps.append(
            Missing(
                start_ms=max([extent, *(g.end_ms or 0 for g in gaps)]),
                end_ms=None,
                reason="TAIL_UNVERIFIED",
                precision="UNKNOWN",
            )
        )
    lines, silent = await _lines(db, live.content_id, audio, lock=lock)
    spans = [(seg.start_ms, seg.end_ms) for seg in audio.values()]
    holes = _subtract([(0, extent)], _merge(spans)) if spans and not gaps else []
    verified = bool(holes) and await verified_audio_gaps(db, session_id, holes, extent)
    return summarize(
        session_id=session_id,
        content_id=live.content_id,
        ended_at=live.ended_at,
        sealed_at=sealed_at,
        extent=extent,
        audio=spans,
        lines=lines,
        gaps=gaps,
        silent=silent,
        verified_tail=holes[-1] if verified else None,
        verified_joins=tuple(holes[:-1]) if verified else (),
    )
