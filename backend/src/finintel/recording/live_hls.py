"""只读当前租约发布的滚动快照。播放器不能访问目录、未完成尾片或平台地址。"""

import asyncio
import hashlib
import json
import os
import re
import stat
import subprocess
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, Response
from pydantic import BaseModel, Field
from sqlalchemy import Text, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, RecordingLease, RecordingRun
from finintel.db.session import Database
from finintel.history import visible

from .diagnostics import _folder
from .retirement import recording_files_retired
from .rolling import LIVE_WINDOW_BREAK_MS, spool_gaps, window_start

_HEADERS = {"Cache-Control": "private, no-store"}
_PART_LIMIT = 32 * 1024**2
_LIVE_PART_MS = 12_000


class LiveWindow(BaseModel):
    run_id: UUID
    start_ms: int = Field(ge=0)
    end_ms: int = Field(gt=0)


@dataclass(frozen=True)
class Snapshot:
    window: LiveWindow
    session_id: UUID
    fence: int
    filename: str
    digest: str
    tail: tuple[tuple[int, int, int, str], ...] = ()
    origin_ms: int | None = None


def published_tail(
    raw: object, end: int, origin: int, *, max_part_ms: int = _LIVE_PART_MS, playback: bool = False
) -> tuple[tuple[int, int, int, str], ...] | None:
    """仅接受本轮检查点之后的已关闭分片元数据。播放时仍独立验证原文件。"""
    first_batch = end == origin
    if not isinstance(raw, list) or len(raw) > 4:
        return None
    tail = []
    for part in raw:
        if not isinstance(part, list) or len(part) != 4:
            return None
        left, right, size, sha = part
        if (
            type(left) is not int
            or type(right) is not int
            or type(size) is not int
            or left < end
            or not 0 < right - left < 2**32
            or (not playback and right - left > max_part_ms)
            or size <= 0
            or (not playback and size > _PART_LIMIT)
            or not isinstance(sha, str)
            or not re.fullmatch(r"[0-9a-f]{64}", sha)
        ):
            return None
        tail.append((left, right, size, sha))
        end = right
    if first_batch and tail and tail[0][0] != origin:
        return None
    return tuple(tail)


async def snapshot(db: AsyncSession, session_id: UUID) -> Snapshot | None:
    run = await db.scalar(
        select(RecordingRun)
        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
        .join(RecordingLease, RecordingLease.session_id == RecordingRun.session_id)
        .where(
            LiveSession.id == session_id,
            visible("live", LiveSession.id),
            LiveSession.state == "ACTIVE",
            LiveSession.platform_state == "LIVE",
            RecordingRun.state == "RECORDING",
            RecordingRun.ended_at.is_(None),
            RecordingLease.owner_id == cast(RecordingRun.id, Text),
            RecordingLease.fence == RecordingRun.fence,
            RecordingLease.expires_at > func.clock_timestamp(),
            RecordingLease.heartbeat_at > func.clock_timestamp() - timedelta(seconds=15),
        )
    )
    if not run:
        return None
    return _published(run)


def _published(run: RecordingRun) -> Snapshot | None:
    session_id = run.session_id
    info = run.process_info
    origin = info.get("start_ms")
    end = info.get("last_end_ms", origin)
    if type(origin) is not int or type(end) is not int or not 0 <= origin <= end:
        return None
    name, digest = info.get("manifest", ""), info.get("manifest_sha256", "")
    if end > origin:
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"rolling-[0-9]{6}\.json", name)
            or not isinstance(digest, str)
            or not re.fullmatch(r"[0-9a-f]{64}", digest)
        ):
            return None
    elif name or digest:
        return None
    tail = published_tail(info.get("hls_tail", []), end, origin, playback=True)
    if tail is None or (end == origin and not tail):
        return None
    start = info.get("live_window_start_ms", origin)
    if type(start) is not int or not origin <= start <= end:
        return None
    for left, right, _, _ in tail:
        if left - end > LIVE_WINDOW_BREAK_MS:
            start = left
        end = right
    return Snapshot(
        LiveWindow(run_id=run.id, start_ms=start, end_ms=end),
        session_id,
        run.fence,
        name,
        digest,
        tail,
        origin,
    )


def _read(directory: int, name: str, limit: int, digest: str) -> bytes:
    fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
    with os.fdopen(fd, "rb") as stream:
        meta = os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or not 0 < meta.st_size <= limit:
            raise ValueError("无效分片")
        data = stream.read(meta.st_size)
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("摘要不符")
    return data


@dataclass(frozen=True)
class _Playlist:
    rows: list[tuple[str, int, int, int]]
    digests: list[str]
    first: int
    stop: int
    prior_breaks: int
    closed: tuple[tuple[int, int, int], ...]


def _playlist(directory: int, snap: Snapshot) -> _Playlist:
    """核验整个发布前缀。只有直播解码窗口可裁剪，录像、音频和原序号不变。"""
    window = snap.window
    origin = window.start_ms if snap.origin_ms is None else snap.origin_ms
    rows, digests = [], []
    if snap.filename:
        data = json.loads(_read(directory, snap.filename, 4 * 1024**2, snap.digest))
        if (data["session"], data["run"], data["fence"]) != (
            str(snap.session_id),
            str(window.run_id),
            snap.fence,
        ):
            raise ValueError("清单归属错误")
        rows, digests = data["segments"], data["spool_sha256"]
        if (
            not isinstance(rows, list)
            or not isinstance(digests, list)
            or not rows
            or len(rows) != len(digests)
            or len(rows) != int(snap.filename[8:14]) * 5
        ):
            raise ValueError("清单不完整")
        if spool_gaps(rows, origin) != data.get("spool_gaps", []):
            raise ValueError("直播缺口清单不符")
    for left, right, size, sha in snap.tail:
        rows.append([f"spool-{len(rows):06d}.ts", left, right, size])
        digests.append(sha)
    if not rows:
        raise ValueError("空直播清单")
    gaps = spool_gaps(rows, origin)
    if window_start(gaps, origin) != window.start_ms:
        raise ValueError("直播窗口与清单断点不符")
    if rows[-1][2] != window.end_ms:
        raise ValueError("清单范围不符")
    closed: list[tuple[int, int, int]] = []
    first = stop = prior_breaks = discontinuities = 0
    for index, (name, left, right, size) in enumerate(rows):
        if (
            name != f"spool-{index:06d}.ts"
            or type(size) is not int
            or size <= 0
            or not isinstance(digests[index], str)
            or not re.fullmatch(r"[0-9a-f]{64}", digests[index])
            or right - left >= 2**32
        ):
            raise ValueError("分片位置异常")
        # TS 内部时钟跳变也会造成过长分片，但不会出现在片间 spool_gaps。
        # 未等到后继时保持上一可播前缀，不把长片的跨度加在前一片上。
        if right - left > _LIVE_PART_MS or size > _PART_LIMIT:
            continue
        if index != stop or (index and left - rows[index - 1][2] > LIVE_WINDOW_BREAK_MS):
            if stop > first:
                closed.append((first, stop, prior_breaks))
            first = index
            discontinuities += 1
            prior_breaks = discontinuities
        elif index and left - rows[index - 1][2] > 5:
            discontinuities += 1
        stop = index + 1
    if not stop:
        raise HTTPException(404, "尚无适合直播播放的分片")
    return _Playlist(rows, digests, first, stop, prior_breaks, tuple(closed))


async def pending_snapshots(
    db: AsyncSession, session_id: UUID, run_id: UUID | None = None
) -> list[Snapshot]:
    # 只读旧代次已经公布的清单，不再借用它失效的录制租约。归档完成立即退出。
    from .input_reservation import valid_reservation

    query = (
        select(RecordingRun)
        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
        .where(
            RecordingRun.session_id == session_id,
            visible("live", LiveSession.id),
            ~recording_files_retired(),
            RecordingRun.state == "STOPPED",
            RecordingRun.ended_at > func.clock_timestamp() - timedelta(days=7),
            RecordingRun.process_info["deferred_archive"].astext.is_not(None),
        )
    )
    if run_id is not None:
        query = query.where(RecordingRun.id == run_id)
    result = []
    for run in await db.scalars(query.order_by(RecordingRun.run_no.desc()).limit(128)):
        info = run.process_info
        reservation = info.get("deferred_archive")
        if info.get("synthetic") is not False or not valid_reservation(info, reservation):
            continue
        snap = _published(run)
        if snap and snap.window.end_ms <= info["deferred_archive"]["end_ms"]:
            result.append(snap)
    return result


def playback_windows(
    root: Path, snap: Snapshot, *, stopped: bool
) -> tuple[LiveWindow | None, list[LiveWindow]]:
    """按已核验的连续范围分别播放。直播使用最后一段，旧段只提供有限清单。"""
    try:
        with _folder(root / snap.window.run_id.hex) as directory:
            playlist = _playlist(directory, snap)
    except (OSError, ValueError, KeyError, TypeError, IndexError, HTTPException):
        return None, []

    def window(first: int, stop: int) -> LiveWindow:
        return LiveWindow(
            run_id=snap.window.run_id,
            start_ms=playlist.rows[first][1],
            end_ms=playlist.rows[stop - 1][2],
        )

    prior = [window(a, b) for a, b, _ in playlist.closed]
    latest = window(playlist.first, playlist.stop)
    if stopped:
        return None, [*prior, latest]
    return latest, prior


def playable_window(root: Path, snap: Snapshot) -> LiveWindow | None:
    return playback_windows(root, snap, stopped=False)[0]


def _audio_part(part: bytes) -> bytes:
    # 仅从已校验的封存片复制音轨，保留跨分片时间戳，禁止 FFmpeg 访问外部资源。
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-copyts",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "mpegts",
            "-i",
            "pipe:0",
            "-map",
            "0:a:0",
            "-map_metadata",
            "-1",
            "-c:a",
            "copy",
            "-mpegts_copyts",
            "1",
            "-f",
            "mpegts",
            "pipe:1",
        ],
        input=part,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        timeout=8,
        check=True,
    )
    if not result.stdout:
        raise ValueError("分片没有可播放的音轨")
    return result.stdout


def render(
    root: Path,
    snap: Snapshot,
    sequence: int | None,
    audio_only: bool = False,
    history_start_ms: int | None = None,
    stopped: bool = False,
) -> bytes:
    with _folder(root / snap.window.run_id.hex) as directory:
        playlist = _playlist(directory, snap)
        rows, digests = playlist.rows, playlist.digests
        first, stop, prior_breaks = playlist.first, playlist.stop, playlist.prior_breaks
        if history_start_ms is not None:
            windows = list(playlist.closed)
            if stopped:
                windows.append((first, stop, prior_breaks))
            selected = next((w for w in windows if rows[w[0]][1] == history_start_ms), None)
            if not selected or (sequence is not None and not selected[0] <= sequence < selected[1]):
                raise HTTPException(404, "历史窗口不可用")
            first, stop, prior_breaks = selected
        if sequence is not None:
            if not 0 <= sequence < len(rows):
                raise HTTPException(404, "该片尚不可用")
            name, left, right, size = rows[sequence]
            if right - left > _LIVE_PART_MS or size > _PART_LIMIT:
                raise HTTPException(404, "该片不适用于直播播放")
            part = _read(directory, name, size, digests[sequence])
            if len(part) != size:
                raise ValueError("分片长度异常")
            return _audio_part(part) if audio_only else part
    suffix = "?audio_only=true" if audio_only else ""
    if history_start_ms is not None:
        suffix += ("&" if suffix else "?") + f"history_start_ms={history_start_ms}"
    target_duration = _LIVE_PART_MS // 1000
    lines = []
    for index in range(first, stop):
        _, left, right, _ = rows[index]
        if index > first and left - rows[index - 1][2] > 5:
            lines.append("#EXT-X-DISCONTINUITY\n")
        until = rows[index + 1][1] if index + 1 < stop else right
        target_duration = max(target_duration, (until - left + 999) // 1000)
        lines.append(f"#EXTINF:{(until - left) / 1000:.3f},\n{index}.ts{suffix}\n")
    historical = history_start_ms is not None
    return (
        f"#EXTM3U\n#EXT-X-VERSION:3\n#EXT-X-TARGETDURATION:{target_duration}\n"
        f"#EXT-X-MEDIA-SEQUENCE:{first}\n#EXT-X-DISCONTINUITY-SEQUENCE:{prior_breaks}\n"
        + (
            "#EXT-X-PLAYLIST-TYPE:VOD\n"
            if historical
            else ""
            if first
            else "#EXT-X-PLAYLIST-TYPE:EVENT\n"
        )
        + "".join(lines)
        + ("#EXT-X-ENDLIST\n" if historical else "")
    ).encode()


HistoryStart = Annotated[int | None, Query(ge=0)]


def mount_hls(router: APIRouter, database: Database, root: Path) -> None:
    slots = asyncio.Semaphore(4)

    async def serve(
        session_id: UUID,
        run_id: UUID,
        sequence: int | None,
        audio_only: bool,
        history_start_ms: int | None,
    ) -> Response:
        async with database.session() as db:
            snap = await snapshot(db, session_id)
            stopped = False
            if history_start_ms is not None and (not snap or snap.window.run_id != run_id):
                pending = await pending_snapshots(db, session_id, run_id)
                snap = pending[0] if pending else None
                stopped = True
        if not snap or snap.window.run_id != run_id:
            raise HTTPException(404, "本次直播源已结束或尚未就绪")
        if slots.locked():
            raise HTTPException(429, "直播播放繁忙")
        try:
            async with slots:
                body = await asyncio.to_thread(
                    render, root, snap, sequence, audio_only, history_start_ms, stopped
                )
        except (OSError, ValueError, KeyError, TypeError, IndexError, subprocess.SubprocessError):
            raise HTTPException(503, "直播分片尚不可用或校验失败") from None
        return Response(
            body,
            media_type="video/mp2t" if sequence is not None else "application/vnd.apple.mpegurl",
            headers=_HEADERS,
        )

    @router.get(
        "/live-sessions/{session_id}/hls/{run_id}/index.m3u8",
        operation_id="readLivePlaylist",
        response_class=Response,
    )
    async def playlist(
        session_id: UUID,
        run_id: UUID,
        audio_only: bool = False,
        history_start_ms: HistoryStart = None,
    ) -> Response:
        return await serve(session_id, run_id, None, audio_only, history_start_ms)

    @router.get(
        "/live-sessions/{session_id}/hls/{run_id}/{sequence}.ts",
        operation_id="readLivePart",
        response_class=Response,
    )
    async def part(
        session_id: UUID,
        run_id: UUID,
        sequence: int,
        audio_only: bool = False,
        history_start_ms: HistoryStart = None,
    ) -> Response:
        return await serve(session_id, run_id, sequence, audio_only, history_start_ms)
