"""只读已封存录像时间轴，按需为已登记的 MKV 创建独立 MP4 快照。"""

import asyncio
import hashlib
import math
import os
import re
import stat
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import Select, func, select, text, update

from finintel.db.models import (
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    RecordingGap,
    RecordingRun,
)
from finintel.db.session import Database

from .cleanup_preview import LiveCleanupPreview, cleanup_preview
from .diagnostics import _folder
from .lease import TS_VIDEO
from .live_hls import LiveWindow, mount_hls, playable_window, snapshot
from .media_discontinuity import MAX_AUDIO_JOIN_MS, MEDIA_DISCONTINUITY

LIMIT = 64 * 1024**2
MAX_SPANS = 8192
MAX_JOIN_MS = 34
_PLAYBACK_CONFLICT = "录像范围冲突或超过回放上限"


class PlaybackSpan(BaseModel):
    kind: Literal["VIDEO", "GAP", "UNAVAILABLE"]
    segment_id: UUID | None
    start_ms: int
    end_ms: int | None
    gap_cause: Literal["DISCONNECT", "CAPTURE_PAUSE", "MANUAL_STOP", "UNKNOWN"] | None = None
    audio_continuous: bool = False
    gap_precision: Literal["PTS", "WALL_CLOCK_ESTIMATE", "UNKNOWN"] | None = None


class LivePlayback(BaseModel):
    session_id: UUID
    items: list[PlaybackSpan]
    live: LiveWindow | None = None
    # 原件内的双轨缺失与外层分片范围可以重叠；保持原片可读取，前端标记空档。
    media_gaps: list[PlaybackSpan] = Field(default_factory=list)
    media_gap_pending: bool = False
    # 历史自动重试曾把首录前等待登记成从零开始的 CAPTURE_PAUSE。仅当录像
    # 运行证明之前只有未请求媒体的预检失败时，前端才把该段作为回放前等待
    # 隐藏并从首个真实媒体计零；真实录制暂停始终保留。
    playback_origin_ms: int = Field(default=0, ge=0)


def playback_origin(spans: list[PlaybackSpan], runs: list[RecordingRun]) -> int:
    """识别历史首录前等待；只有确有“无媒体预检失败→后续开录”才返回偏移。"""
    if (
        len(spans) < 2
        or spans[0].kind != "GAP"
        or spans[0].gap_cause != "CAPTURE_PAUSE"
        or spans[0].start_ms != 0
        or spans[0].end_ms is None
        or spans[1].kind != "VIDEO"
        or spans[1].segment_id is None
        or spans[1].start_ms != spans[0].end_ms
    ):
        return 0
    retried = False
    for run in runs:
        info = run.process_info
        if info.get("media_started") is True or info.get("media_requested") is True:
            return spans[0].end_ms if retried else 0
        if not (
            run.state == "FAILED"
            and info.get("stop_reason") == "PRECHECK"
            and not any(
                key in info
                for key in ("pid", "media_started", "manifest", "error_code", "manual_stop")
            )
        ):
            return 0
        retried = True
    return 0


def joins_boundary(items: list[PlaybackSpan], i: int) -> bool:
    """与浏览器、只读验收共用相邻归档的片界规则。"""
    if not 0 < i < len(items) - 1:
        return False
    left, gap, right = items[i - 1 : i + 2]
    limit = MAX_AUDIO_JOIN_MS if gap.audio_continuous else MAX_JOIN_MS
    return (
        gap.kind == "GAP"
        and gap.gap_cause == "UNKNOWN"
        and gap.gap_precision == "PTS"
        and gap.end_ms is not None
        and 0 < gap.end_ms - gap.start_ms <= limit
        and left.end_ms == gap.start_ms
        and right.start_ms == gap.end_ms
        and all(
            s.kind == "VIDEO" and s.segment_id and s.end_ms is not None and s.end_ms > s.start_ms
            for s in (left, right)
        )
    )


def archive_program(index: LivePlayback, anchor: UUID) -> tuple[PlaybackSpan, ...] | None:
    """仅拼接紧邻录像或明确允许自动衔接的片界。"""
    program: list[PlaybackSpan] = []
    found = False
    for i, span in enumerate(index.items):
        if joins_boundary(index.items, i):
            continue
        if span.kind != "VIDEO" or (
            program
            and program[-1].end_ms != span.start_ms
            and not joins_boundary(index.items, i - 1)
        ):
            if found:
                break
            program.clear()
        if span.kind == "VIDEO":
            program.append(span)
            found |= span.segment_id == anchor
    return tuple(program) if found else None


def archive_playlist(program: tuple[PlaybackSpan, ...], audio_only: bool = False) -> bytes:
    suffix = "?audio_only=true" if audio_only else ""
    if not program or any(
        span.kind != "VIDEO" or span.segment_id is None or span.end_ms is None for span in program
    ):
        raise ValueError("连续回放段不完整")
    durations = [(span.end_ms or 0) - span.start_ms for span in program]
    target = max(1, math.ceil(max(durations) / 1000))
    lines = [
        "#EXTM3U",
        "#EXT-X-VERSION:3",
        f"#EXT-X-TARGETDURATION:{target}",
        "#EXT-X-MEDIA-SEQUENCE:0",
        "#EXT-X-PLAYLIST-TYPE:VOD",
    ]
    for sequence, duration in enumerate(durations):
        if sequence:
            # 每个正式录像独立转封装，时间戳由播放器按不连续点归一化。
            lines.append("#EXT-X-DISCONTINUITY")
        lines.extend((f"#EXTINF:{duration / 1000:.3f},", f"{sequence}.ts{suffix}"))
    lines.append("#EXT-X-ENDLIST")
    return ("\n".join(lines) + "\n").encode()


def _videos(
    session_id: UUID,
) -> Select[MediaSegment, MediaArtifact, MediaBlob, RecordingRun, UUID]:
    return (
        select(MediaSegment, MediaArtifact, MediaBlob, RecordingRun, LiveSession.content_id)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(RecordingRun.session_id == session_id, MediaSegment.track == "video")
    )


def _status(
    seg: MediaSegment,
    art: MediaArtifact,
    blob: MediaBlob,
    run: RecordingRun,
    content: UUID,
    now: datetime,
) -> int:
    if (
        art.released_at
        or blob.deleted_at
        or blob.state == "deleted"
        or (not art.pinned and art.expires_at and art.expires_at <= now)
    ):
        return 410
    if blob.state == "missing":
        return 404
    origin = run.process_info.get("start_ms")
    synthetic = run.process_info.get("synthetic")
    recovery = run.process_info.get("ts_recovery")
    # 首段来自已核验 TS 时，可能尚未形成五片滚动清单。恢复证据本身
    # 已绑定原 TS 摘要及派生录像，必须精确匹配登记的唯一首片。
    recovery_proof = (
        isinstance(recovery, dict)
        and re.fullmatch(r"[0-9a-f]{64}", str(recovery.get("sha256"))) is not None
        and re.fullmatch(r"[a-f0-9]{32}/(?:video|recovered-tail)-[0-9]{6}\.mkv", blob.relative_path)
        is not None
    )
    recovered_spool = (
        recovery_proof
        and isinstance(recovery, dict)
        and seg.sequence_no == 0
        and seg.start_ms == origin
        and recovery.get("video")
        == {
            "name": TS_VIDEO,
            "digest": blob.sha256,
            "size": blob.size_bytes,
            "start_ms": seg.start_ms,
            "end_ms": seg.end_ms,
        }
    )
    tail = run.process_info.get("video_tail_recovery")
    tail_name = f"recovered-tail-{seg.sequence_no:06d}.mkv"
    recovered_spool_tail = (
        recovery_proof
        and isinstance(tail, dict)
        and seg.sequence_no > 0
        and re.fullmatch(r"[0-9a-f]{64}", str(tail.get("source_sha256"))) is not None
        and isinstance(tail.get("videos"), list)
        and {
            "name": tail_name,
            "digest": blob.sha256,
            "size": blob.size_bytes,
            "start_ms": seg.start_ms,
            "end_ms": seg.end_ms,
        }
        in tail["videos"]
    )
    independent = run.process_info.get("independent_video_recovery")
    independently_verified = (
        isinstance(independent, dict)
        and run.process_info.get("media_validation_state") == "PARTIAL"
        and re.fullmatch(r"[0-9a-f]{64}", str(independent.get("csv_sha256"))) is not None
        and isinstance(independent.get("videos"), list)
        and 0 <= seg.sequence_no < len(independent["videos"])
        and independent["videos"][seg.sequence_no]
        == {
            "name": f"video-{seg.sequence_no:06d}.mkv",
            "digest": blob.sha256,
            "size": blob.size_bytes,
            "start_ms": seg.start_ms,
            "end_ms": seg.end_ms,
        }
        and re.fullmatch(r"[a-f0-9]{32}/(?:video|recovered-tail)-[0-9]{6}\.mkv", blob.relative_path)
        is not None
    )
    raw = run.process_info.get("raw_recovery")
    raw_input = run.process_info.get("input_capture")
    raw_verified = (
        isinstance(raw, dict)
        and isinstance(raw_input, dict)
        and raw.get("input") == raw_input
        and re.fullmatch(r"[0-9a-f]{64}", str(raw_input.get("sha256"))) is not None
        and re.fullmatch(r"[0-9a-f]{64}", str(raw_input.get("manifest_sha256"))) is not None
        and run.process_info.get("media_validation_state") == "PARTIAL"
        and isinstance(raw.get("videos"), list)
        and (
            {
                "name": tail_name,
                "digest": blob.sha256,
                "size": blob.size_bytes,
                "start_ms": seg.start_ms,
                "end_ms": seg.end_ms,
            }
            in raw["videos"]
            or {
                "name": f"video-{seg.sequence_no:06d}.mkv",
                "digest": blob.sha256,
                "size": blob.size_bytes,
                "start_ms": seg.start_ms,
                "end_ms": seg.end_ms,
            }
            in run.process_info.get("sealed_videos", [])
        )
        and re.fullmatch(r"[a-f0-9]{32}/(?:video|recovered-tail)-[0-9]{6}\.mkv", blob.relative_path)
        is not None
    )
    manifest = re.fullmatch(r"[0-9a-f]{64}", str(run.process_info.get("manifest_sha256")))
    sealed = (synthetic is True and run.state in ("RECONNECT_WAIT", "INTERRUPTED")) or (
        synthetic is False
        and (
            (
                run.state == "STOPPED"
                and run.process_info.get("manifest") == "manifest.json"
                and manifest is not None
            )
            or (
                run.state == "INTERRUPTED"
                and type(run.process_info.get("recovered_video_end_ms")) is int
                and run.process_info["recovered_video_end_ms"] >= seg.end_ms
                and (
                    (recovered_spool or recovered_spool_tail)
                    if recovery is not None
                    else independently_verified
                    if independent is not None
                    else raw_verified
                    if raw is not None
                    else manifest is not None
                )
            )
        )
    )
    if (
        not sealed
        or not run.ended_at
        or type(origin) is not int
        or origin < 0
        or origin > seg.start_ms
        or seg.precision != "PTS"
        or seg.source_pts
        != {
            "source": "ffmpeg_segment_csv",
            "run_start_ms": seg.start_ms - origin,
            "run_end_ms": seg.end_ms - origin,
        }
        or art.content_id != content
        or art.kind != "video"
        or art.duration_ms != seg.end_ms - seg.start_ms
        or blob.state != "ready"
        or blob.mime_type != "video/x-matroska"
        or not 0 < blob.size_bytes <= LIMIT
    ):
        return 409
    return 200


def _audio_boundaries(
    runs: Sequence[RecordingRun], owners: dict[int, UUID], starts: dict[int, UUID]
) -> set[tuple[int, int]]:
    result = set()
    for run in runs:
        info = run.process_info
        pairs = info.get("audio_joins")
        if info.get("media_gap_validation") != "VERIFIED" or not isinstance(pairs, list):
            continue
        for pair in pairs:
            if (
                not isinstance(pair, list)
                or len(pair) != 2
                or not all(type(v) is int for v in pair)
            ):
                continue
            left, right = pair
            if (
                0 < right - left <= MAX_AUDIO_JOIN_MS
                and owners.get(left) == starts.get(right) == run.id
            ):
                result.add((left, right))
    return result


def _live_gap(
    start: int, window: LiveWindow, runs: Sequence[RecordingRun], prior_id: UUID | None
) -> PlaybackSpan:
    """直播续录尚未封存时，用当前租约所属运行的已核验续接位置。"""
    if any(
        (
            run.id == window.run_id
            and run.process_info.get("start_ms", window.start_ms) != window.start_ms
        )
        or (
            run.process_info.get("deferred_archive")
            and run.process_info.get("start_ms", 0) < window.start_ms
        )
        for run in runs
    ):
        # 旧窗口或待封存原件暂时不能回看，不据此宣称录像缺失。
        return PlaybackSpan(
            kind="UNAVAILABLE", segment_id=None, start_ms=start, end_ms=window.start_ms
        )
    gap = PlaybackSpan(
        kind="GAP", segment_id=None, start_ms=start, end_ms=window.start_ms, gap_cause="UNKNOWN"
    )
    for run in runs:
        info = run.process_info
        if (
            run.id == window.run_id
            and prior_id is not None
            and info.get("continued_from") == str(prior_id)
            and info.get("previous_end_ms") == start
            and info.get("start_ms") == window.start_ms
            and info.get("gap_reason") in ("DISCONNECT", "CAPTURE_PAUSE")
            and info.get("gap_precision") == "WALL_CLOCK_ESTIMATE"
        ):
            gap.gap_cause = info["gap_reason"]
            gap.gap_precision = "WALL_CLOCK_ESTIMATE"
            break
    return gap


async def playback_index(
    database: Database, session_id: UUID, *, root: Path | None = None
) -> LivePlayback:
    async with database.session_factory.begin() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if not await db.get(LiveSession, session_id):
            raise HTTPException(404, "直播会话不存在")
        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        rows = await db.execute(_videos(session_id).limit(MAX_SPANS + 1))
        spans = []
        owners: dict[int, UUID] = {}
        starts: dict[int, UUID] = {}
        for row in rows:
            seg, art, blob, run, content = row
            ready = _status(seg, art, blob, run, content, now) == 200
            if ready:
                owners[seg.end_ms] = starts[seg.start_ms] = run.id
            spans.append(
                PlaybackSpan(
                    kind="VIDEO" if ready else "UNAVAILABLE",
                    segment_id=seg.id if ready else None,
                    start_ms=seg.start_ms,
                    end_ms=seg.end_ms,
                )
            )
        # 同表缺口分属 items 和 media_gaps，两者各有独立上限。多取一条检测溢出。
        gaps = await db.scalars(
            select(RecordingGap)
            .where(RecordingGap.session_id == session_id)
            .limit(2 * MAX_SPANS + 1)
        )
        runs = (
            await db.scalars(
                select(RecordingRun)
                .where(RecordingRun.session_id == session_id)
                .order_by(RecordingRun.run_no)
            )
        ).all()
        media_gaps: list[PlaybackSpan] = []
        boundaries = _audio_boundaries(runs, owners, starts)
        for g in gaps:
            if g.reason == MEDIA_DISCONTINUITY:
                if (
                    len(media_gaps) >= MAX_SPANS
                    or g.precision != "PTS"
                    or type(g.start_ms) is not int
                    or type(g.end_ms) is not int
                    or not 0 <= g.start_ms < g.end_ms
                ):
                    raise HTTPException(409, _PLAYBACK_CONFLICT)
                media_gaps.append(
                    PlaybackSpan(
                        kind="GAP",
                        segment_id=None,
                        start_ms=g.start_ms,
                        end_ms=g.end_ms,
                        gap_cause="DISCONNECT",
                        gap_precision="PTS",
                    )
                )
                continue
            spans.append(
                PlaybackSpan(
                    kind="GAP",
                    segment_id=None,
                    start_ms=g.start_ms,
                    end_ms=g.end_ms,
                    audio_continuous=g.reason == "MEDIA_GAP"
                    and g.precision == "PTS"
                    and (g.start_ms, g.end_ms) in boundaries,
                    gap_cause=cast(
                        Literal["DISCONNECT", "CAPTURE_PAUSE", "MANUAL_STOP", "UNKNOWN"], g.reason
                    )
                    if g.reason in ("DISCONNECT", "CAPTURE_PAUSE", "MANUAL_STOP")
                    else "UNKNOWN",
                    gap_precision=cast(
                        Literal["PTS", "WALL_CLOCK_ESTIMATE", "UNKNOWN"], g.precision
                    )
                    if g.precision in ("PTS", "WALL_CLOCK_ESTIMATE")
                    else "UNKNOWN",
                )
            )
        active = await snapshot(db, session_id)
    spans.sort(key=lambda span: span.start_ms)
    if len(spans) > MAX_SPANS or any(
        a.end_ms is None or a.end_ms > b.start_ms for a, b in pairwise(spans)
    ):
        raise HTTPException(409, _PLAYBACK_CONFLICT)
    window = active.window if active else None
    if active and root is not None:
        window = await asyncio.to_thread(playable_window, root, active)
    if window and spans:
        end = spans[-1].end_ms
        if end is None or end > window.start_ms:
            window = None
        elif end < window.start_ms:
            if len(spans) >= MAX_SPANS:
                raise HTTPException(409, _PLAYBACK_CONFLICT)
            spans.append(_live_gap(end, window, runs, owners.get(end)))
    return LivePlayback(
        session_id=session_id,
        items=spans,
        live=window,
        media_gaps=sorted(media_gaps, key=lambda gap: gap.start_ms),
        media_gap_pending=any(
            run.process_info.get("media_gap_validation") == "PENDING"
            or run.process_info.get("media_validation_state") in ("PENDING", "PARTIAL")
            or bool(run.process_info.get("deferred_archive"))
            for run in runs
        ),
        playback_origin_ms=playback_origin(spans, list(runs)),
    )


def _derive(
    root: Path, blob: MediaBlob, output: Path, run_start_ms: int, audio_only: bool = False
) -> None:
    if not re.fullmatch(r"[a-f0-9]{32}/(?:video|recovered-tail)-[0-9]{6}\.mkv", blob.relative_path):
        raise HTTPException(409, "录像位置无效")
    path = root / blob.relative_path
    with _folder(path.parent) as directory:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_size != blob.size_bytes:
                raise HTTPException(409, "录像大小不符")
            raw = stream.read(blob.size_bytes)
    if hashlib.sha256(raw).hexdigest() != blob.sha256:
        raise HTTPException(409, "录像摘要不符")
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-n",
        # MKV 保留运行内 PTS。按登记的分片起点平移，不能把最早音轨当成零点。
        "-copyts",
        "-itsoffset",
        f"-{run_start_ms}ms",
        "-protocol_whitelist",
        "pipe",
        "-f",
        "matroska",
        "-i",
        "pipe:0",
        *([] if audio_only else ["-map", "0:v:0"]),
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-c",
        "copy",
        "-movflags",
        "+faststart",
        "-fs",
        str(2 * LIMIT),
        str(output),
    ]
    try:
        subprocess.run(
            command,
            input=raw,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=True,
        )
    except subprocess.CalledProcessError:
        # 真实直播编码器偶发给相邻 B 帧重复输入 DTS，MKV 可保留但不满足
        # MP4 单调约束。仅派生副本忽略输入 DTS 并让 muxer 按现有 PTS重建；
        # 不改原 MKV、不重新编码，随后仍由调用方逐轨完整解码。
        retry = list(command)
        position = retry.index("-protocol_whitelist")
        retry[position:position] = ["-fflags", "+igndts"]
        subprocess.run(
            retry,
            input=raw,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=True,
        )
    if not 0 < output.stat().st_size < 2 * LIMIT:
        raise HTTPException(409, "派生片大小无效")


def _derive_ts(
    root: Path, blob: MediaBlob, output: Path, run_start_ms: int, audio_only: bool = False
) -> None:
    """把已核验的正式 MKV 临时转封装为独立 HLS 分片，不写回原片。"""
    if not re.fullmatch(r"[a-f0-9]{32}/(?:video|recovered-tail)-[0-9]{6}\.mkv", blob.relative_path):
        raise HTTPException(409, "录像位置无效")
    path = root / blob.relative_path
    with _folder(path.parent) as directory:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_size != blob.size_bytes:
                raise HTTPException(409, "录像大小不符")
            raw = stream.read(blob.size_bytes)
    if hashlib.sha256(raw).hexdigest() != blob.sha256:
        raise HTTPException(409, "录像摘要不符")
    command = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-n",
        "-copyts",
        "-itsoffset",
        f"-{run_start_ms}ms",
        "-protocol_whitelist",
        "pipe",
        "-f",
        "matroska",
        "-i",
        "pipe:0",
        *([] if audio_only else ["-map", "0:v:0"]),
        "-map",
        "0:a:0",
        "-map_metadata",
        "-1",
        "-c",
        "copy",
        "-f",
        "mpegts",
        str(output),
    ]
    try:
        subprocess.run(
            command,
            input=raw,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=True,
        )
    except subprocess.CalledProcessError:
        retry = list(command)
        position = retry.index("-protocol_whitelist")
        retry[position:position] = ["-fflags", "+igndts"]
        subprocess.run(
            retry,
            input=raw,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=15,
            check=True,
        )
    if not 0 < output.stat().st_size < 2 * LIMIT:
        raise HTTPException(409, "派生分片大小无效")


def build_playback_router(
    database: Database, require_session: Callable[..., Awaitable[Any]], root: Path
) -> APIRouter:
    router = APIRouter(tags=["live"], dependencies=[Depends(require_session)])
    mount_hls(router, database, root)
    slots = asyncio.Semaphore(2)

    preview_slot = asyncio.Lock()

    @router.get("/live-sessions/{session_id}/cleanup-preview", operation_id="previewLiveCleanup")
    async def preview(session_id: UUID, response: Response) -> LiveCleanupPreview:
        if preview_slot.locked():
            raise HTTPException(429, "正在核对录制文件，请稍后重试")
        response.headers["Cache-Control"] = "no-store"
        async with preview_slot:
            return await cleanup_preview(database, root, session_id)

    @router.get("/live-sessions/{session_id}/playback", operation_id="getLivePlayback")
    async def index(session_id: UUID) -> LivePlayback:
        return await playback_index(database, session_id, root=root)

    async def workspace() -> AsyncIterator[Path]:
        # 浏览器定位会取消旧 Range 请求，预载也可能仍在发送最后一段数据。
        # 给旧请求留出释放槽位的时间，同时保留有界等待和派生并发限制。
        try:
            async with asyncio.timeout(5):
                await slots.acquire()
        except TimeoutError:
            raise HTTPException(429, "回放繁忙，请稍后重试") from None
        try:
            with TemporaryDirectory() as folder:
                yield Path(folder) / "clip.mp4"
        finally:
            slots.release()

    @router.get("/live-sessions/{session_id}/playback/{segment_id}", operation_id="readLiveClip")
    async def clip(
        session_id: UUID,
        segment_id: UUID,
        request: Request,
        output: Annotated[Path, Depends(workspace)],
        audio_only: bool = False,
    ) -> FileResponse:
        if "," in request.headers.get("range", ""):
            raise HTTPException(416, "仅支持单个字节区间")
        async with database.session_factory.begin() as db:
            row = (
                await db.execute(
                    _videos(session_id)
                    .where(MediaSegment.id == segment_id)
                    .with_for_update(of=(MediaArtifact, MediaBlob))
                )
            ).one_or_none()
            if row is None:
                raise HTTPException(404, "录像片段不存在")
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            seg, art, blob, run, content = row
            status = _status(seg, art, blob, run, content, now)
            if status != 200:
                raise HTTPException(status, "录像已过期" if status == 410 else "录像不可用")
            if await db.scalar(
                select(RecordingGap.id)
                .where(
                    RecordingGap.session_id == session_id,
                    RecordingGap.reason != MEDIA_DISCONTINUITY,
                    RecordingGap.start_ms < seg.end_ms,
                    (RecordingGap.end_ms.is_(None)) | (RecordingGap.end_ms > seg.start_ms),
                )
                .limit(1)
            ):
                raise HTTPException(409, "录像与断流区间冲突")
            hold = MediaHold(artifact_id=art.id, reason="playback")
            db.add(hold)
        try:
            await asyncio.to_thread(
                _derive, root, blob, output, seg.start_ms - run.process_info["start_ms"], audio_only
            )
        except FileNotFoundError as exc:
            raise HTTPException(
                503 if exc.filename == "ffmpeg" else 404, "回放资源不可用"
            ) from None
        except (OSError, subprocess.SubprocessError):
            raise HTTPException(503, "无法生成回放片段") from None
        finally:
            async with database.session_factory.begin() as db:
                await db.execute(
                    update(MediaHold)
                    .where(MediaHold.id == hold.id)
                    .values(released_at=func.clock_timestamp())
                )
        return FileResponse(
            output,
            media_type="audio/mp4" if audio_only else "video/mp4",
            headers={"Cache-Control": "private, no-store"},
        )

    @router.get(
        "/live-sessions/{session_id}/archive-hls/{program_id}/index.m3u8",
        operation_id="readArchivePlaylist",
        response_class=Response,
    )
    async def archive_playlist_route(
        session_id: UUID, program_id: UUID, audio_only: bool = False
    ) -> Response:
        index = await playback_index(database, session_id, root=root)
        program = archive_program(index, program_id)
        if not program or program[0].segment_id != program_id:
            raise HTTPException(404, "连续回放段不存在")
        return Response(
            archive_playlist(program, audio_only),
            media_type="application/vnd.apple.mpegurl",
            headers={"Cache-Control": "private, no-store"},
        )

    @router.get(
        "/live-sessions/{session_id}/archive-hls/{program_id}/{sequence}.ts",
        operation_id="readArchivePart",
        response_class=Response,
    )
    async def archive_part_route(
        session_id: UUID,
        program_id: UUID,
        sequence: int,
        output: Annotated[Path, Depends(workspace)],
        audio_only: bool = False,
    ) -> FileResponse:
        index = await playback_index(database, session_id, root=root)
        program = archive_program(index, program_id)
        if not program or program[0].segment_id != program_id:
            raise HTTPException(404, "连续回放段不存在")
        if not 0 <= sequence < len(program):
            raise HTTPException(404, "该分片尚不可用")
        segment_id = program[sequence].segment_id
        if segment_id is None:
            raise HTTPException(404, "录像片段不存在")
        async with database.session_factory.begin() as db:
            row = (
                await db.execute(
                    _videos(session_id)
                    .where(MediaSegment.id == segment_id)
                    .with_for_update(of=(MediaArtifact, MediaBlob))
                )
            ).one_or_none()
            if row is None:
                raise HTTPException(404, "录像片段不存在")
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            seg, art, blob, run, content = row
            status = _status(seg, art, blob, run, content, now)
            if status != 200:
                raise HTTPException(status, "录像已过期" if status == 410 else "录像不可用")
            if await db.scalar(
                select(RecordingGap.id)
                .where(
                    RecordingGap.session_id == session_id,
                    RecordingGap.reason != MEDIA_DISCONTINUITY,
                    RecordingGap.start_ms < seg.end_ms,
                    (RecordingGap.end_ms.is_(None)) | (RecordingGap.end_ms > seg.start_ms),
                )
                .limit(1)
            ):
                raise HTTPException(409, "录像与断流区间冲突")
            hold = MediaHold(artifact_id=art.id, reason="playback")
            db.add(hold)
        try:
            await asyncio.to_thread(
                _derive_ts,
                root,
                blob,
                output,
                seg.start_ms - run.process_info["start_ms"],
                audio_only,
            )
        except FileNotFoundError as exc:
            raise HTTPException(
                503 if exc.filename == "ffmpeg" else 404, "回放资源不可用"
            ) from None
        except (OSError, subprocess.SubprocessError):
            raise HTTPException(503, "无法生成连续回放分片") from None
        finally:
            async with database.session_factory.begin() as db:
                await db.execute(
                    update(MediaHold)
                    .where(MediaHold.id == hold.id)
                    .values(released_at=func.clock_timestamp())
                )
        return FileResponse(
            output, media_type="video/mp2t", headers={"Cache-Control": "private, no-store"}
        )

    return router
