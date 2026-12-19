"""只读已封存录像时间轴，按需为已登记的 MKV 创建独立 MP4 快照。"""

import asyncio
import hashlib
import os
import re
import stat
import subprocess
from collections.abc import AsyncIterator, Awaitable, Callable
from datetime import datetime
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse
from pydantic import BaseModel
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

from .diagnostics import _folder
from .live_hls import LiveWindow, mount_hls, snapshot

LIMIT = 64 * 1024**2
MAX_SPANS = 8192


class PlaybackSpan(BaseModel):
    kind: Literal["VIDEO", "GAP", "UNAVAILABLE"]
    segment_id: UUID | None
    start_ms: int
    end_ms: int | None
    gap_cause: Literal["DISCONNECT", "CAPTURE_PAUSE", "MANUAL_STOP", "UNKNOWN"] | None = None
    gap_precision: Literal["PTS", "WALL_CLOCK_ESTIMATE", "UNKNOWN"] | None = None


class LivePlayback(BaseModel):
    session_id: UUID
    items: list[PlaybackSpan]
    live: LiveWindow | None = None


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
    sealed = (synthetic is True and run.state in ("RECONNECT_WAIT", "INTERRUPTED")) or (
        synthetic is False
        and (
            (run.state == "STOPPED" and run.process_info.get("manifest") == "manifest.json")
            or (
                run.state == "INTERRUPTED"
                and type(run.process_info.get("recovered_video_end_ms")) is int
                and run.process_info["recovered_video_end_ms"] >= seg.end_ms
            )
        )
        and re.fullmatch(r"[0-9a-f]{64}", str(run.process_info.get("manifest_sha256"))) is not None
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


async def playback_index(database: Database, session_id: UUID) -> LivePlayback:
    async with database.session_factory.begin() as db:
        await db.execute(text("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"))
        if not await db.get(LiveSession, session_id):
            raise HTTPException(404, "直播会话不存在")
        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        rows = await db.execute(_videos(session_id).limit(MAX_SPANS + 1))
        spans = []
        for row in rows:
            seg, art, blob, run, content = row
            ready = _status(seg, art, blob, run, content, now) == 200
            spans.append(
                PlaybackSpan(
                    kind="VIDEO" if ready else "UNAVAILABLE",
                    segment_id=seg.id if ready else None,
                    start_ms=seg.start_ms,
                    end_ms=seg.end_ms,
                )
            )
        gaps = await db.scalars(
            select(RecordingGap).where(RecordingGap.session_id == session_id).limit(MAX_SPANS + 1)
        )
        spans.extend(
            PlaybackSpan(
                kind="GAP",
                segment_id=None,
                start_ms=g.start_ms,
                end_ms=g.end_ms,
                gap_cause=g.reason
                if g.reason in ("DISCONNECT", "CAPTURE_PAUSE", "MANUAL_STOP")
                else "UNKNOWN",
                gap_precision=g.precision
                if g.precision in ("PTS", "WALL_CLOCK_ESTIMATE")
                else "UNKNOWN",
            )
            for g in gaps
        )
        active = await snapshot(db, session_id)
    spans.sort(key=lambda span: span.start_ms)
    if len(spans) > MAX_SPANS or any(
        a.end_ms is None or a.end_ms > b.start_ms for a, b in pairwise(spans)
    ):
        raise HTTPException(409, "录像范围冲突或超过回放上限")
    window = active.window if active else None
    if window and spans:
        end = spans[-1].end_ms
        if end is None or end > window.start_ms:
            window = None
        elif end < window.start_ms:
            spans.append(
                PlaybackSpan(
                    kind="GAP",
                    segment_id=None,
                    start_ms=end,
                    end_ms=window.start_ms,
                    gap_cause="UNKNOWN",
                )
            )
    return LivePlayback(session_id=session_id, items=spans, live=window)


def _derive(root: Path, blob: MediaBlob, output: Path, run_start_ms: int) -> None:
    if not re.fullmatch(r"[a-f0-9]{32}/video-[0-9]{6}\.mkv", blob.relative_path):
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
    subprocess.run(
        [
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
            "-map",
            "0:v:0",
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
        ],
        input=raw,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=15,
        check=True,
    )
    if not 0 < output.stat().st_size < 2 * LIMIT:
        raise HTTPException(409, "派生片大小无效")


def build_playback_router(
    database: Database, require_session: Callable[..., Awaitable[Any]], root: Path
) -> APIRouter:
    router = APIRouter(tags=["live"], dependencies=[Depends(require_session)])
    mount_hls(router, database, root)
    slots = asyncio.Semaphore(2)

    @router.get("/live-sessions/{session_id}/playback", operation_id="getLivePlayback")
    async def index(session_id: UUID) -> LivePlayback:
        return await playback_index(database, session_id)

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
                _derive, root, blob, output, seg.start_ms - run.process_info["start_ms"]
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
            output, media_type="video/mp4", headers={"Cache-Control": "private, no-store"}
        )

    return router
