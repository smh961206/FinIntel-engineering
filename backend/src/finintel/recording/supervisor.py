"""单机合成 TS 及有限 FLV 的录制监管。没有网络、任意路径或平台凭证输入。"""

import asyncio
import csv
import errno
import fcntl
import os
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from uuid import UUID, uuid4

from .capacity import reserve_capacity
from .lease import LeaseConflict, LeaseStore, Ticket, Video
from .rolling import (
    RollingIndex,
    RollingPolicy,
    SpoolTimelineError,
    StoragePressure,
    publish_manifest,
    sealed_digest,
    spool_bounds,
    spool_gaps,
)
from .session import Gap, Session

FeedGuard = Callable[[], Awaitable[None]]


class MediaPermissionDenied(RuntimeError):
    """媒体服务器明确拒绝，保留平台登录和开播状态。"""


class RecorderProcessFailed(RuntimeError):
    """直接录制子进程异常退出；只携带固定诊断，不保存 stderr 原文。"""

    def __init__(
        self, message: str, *, exit_code: int | None = None, category: str = "UNKNOWN"
    ) -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.category = category


@dataclass(frozen=True, slots=True)
class TrialStream:
    chunks: AsyncIterator[bytes]
    continuous: bool = False


@dataclass(frozen=True, slots=True)
class Segment:
    path: Path
    start_ms: int
    end_ms: int


@dataclass(frozen=True, slots=True)
class Capture:
    run_id: UUID
    session: Session
    videos: tuple[Segment, ...]
    spools: tuple[Segment, ...]
    gaps: tuple[Gap, ...]


@contextmanager
def _claim(root: Path, creator_id: UUID) -> Iterator[tuple[int, str]]:
    # 父进程被强制退出后，继承描述符的子进程继续持锁。不能显式 LOCK_UN。
    fd = os.open(root / f"{creator_id}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise LeaseConflict("录制进程仍持锁") from exc
        identity = os.read(fd, 64)
        if not identity:
            identity = uuid4().hex.encode()
            os.write(fd, identity)
            os.fsync(fd)
        yield fd, UUID(hex=identity.decode()).hex
    finally:
        os.close(fd)


def _identity(pid: int, marker: str) -> dict[str, str | int]:
    info: dict[str, str | int] = {"pid": pid, "pgid": pid, "marker": marker}
    # 仅作诊断。macOS 无 /proc，接管安全性只依赖继承锁，不凭 PID 或时钟猜测。
    if Path("/proc/self/ns/pid").exists():
        info["pid_namespace"] = os.readlink("/proc/self/ns/pid")
        for current, key in ((1, "pid1_start_ticks"), (pid, "start_ticks")):
            stat = Path(f"/proc/{current}/stat").read_text()
            info[key] = int(stat.rsplit(")", 1)[1].split()[19])
    return info


def _output(kind: str, extension: str, seconds: int, *, resilient: bool = False) -> list[str]:
    return [
        *(["-max_muxing_queue_size", "1024"] if resilient else []),
        "-map",
        "0:v:0",
        "-map",
        "0:a:0",
        "-c",
        "copy",
        "-f",
        "segment",
        "-segment_time",
        str(seconds),
        "-segment_list",
        f"{kind}.csv",
        "-segment_list_type",
        "csv",
        f"{kind}-%06d.{extension}",
    ]


def ffmpeg_failure_code(raw: bytes, return_code: int, *, early_exit: bool) -> str:
    """把 FFmpeg 诊断压成固定分类；原始 stderr 不进入日志、数据库或错误响应。"""
    text = raw.decode("utf-8", "replace").lower()
    if "no space left on device" in text or "disk quota exceeded" in text:
        return "STORAGE"
    if "permission denied" in text:
        return "OUTPUT_PERMISSION"
    if "non monotonically increasing dts" in text or "non-monotonous dts" in text:
        return "TIMESTAMP"
    if "invalid data found" in text or "corrupt" in text or "error while decoding" in text:
        return "INPUT"
    if "could not find codec parameters" in text or "invalid argument" in text:
        return "FORMAT"
    if early_exit:
        return "EARLY_EXIT"
    if return_code < 0:
        return "SIGNAL"
    return "EXIT"


def _sealed(
    folder: Path,
    kind: str,
    extension: str,
    start_ms: int,
    *,
    allow_gap: bool = False,
    allow_terminal_incomplete: bool = False,
) -> tuple[Segment, ...]:
    items: list[Segment] = []
    with (folder / f"{kind}.csv").open(encoding="utf-8") as stream:
        rows = list(csv.reader(stream))
        for i, (name, start, end) in enumerate(rows):
            path = folder / f"{kind}-{i:06d}.{extension}"
            previous = items[-1].end_ms if items else start_ms
            try:
                left, right = spool_bounds(
                    start,
                    end,
                    start_ms,
                    previous if i else None,
                    # 录像片之间的正向间隔是真实媒体缺口，由 Session.media
                    # 登记；不能用 TS 分片的默认严格连续规则拒绝它。
                    allow_gap=kind == "video" or allow_gap,
                    adjacent=(items[-1].path, path) if i else None,
                )
            except SpoolTimelineError:
                # 上游自然结束时，最后一片 TS 可能只剩几个包，无法独立
                # 核验首尾时间。完整 MKV 仍由 video.csv 和后续双轨解码
                # 门禁确认；只允许省略这个末端 TS，不影响已核验前缀。
                if (
                    kind == "spool"
                    and allow_terminal_incomplete
                    and i == len(rows) - 1
                    and items
                    and path.is_file()
                    and not path.is_symlink()
                ):
                    from .packet_edges import edges

                    try:
                        edges(path)
                    except ValueError as exc:
                        if str(exc) == "缺少足够的视频包":
                            break
                raise
            if name != path.name or not path.stat().st_size or left >= right or left < previous:
                raise ValueError("封存片清单不一致")
            items.append(Segment(path, left, right))
    if not items:
        raise ValueError("没有封存片")
    return tuple(items)


def _prepare_manifest(
    folder: Path,
    ticket: Ticket,
    session: Session,
    start_ms: int,
    index: RollingIndex,
    *,
    continuous: bool = False,
) -> tuple[Capture, tuple[Video, ...], dict[str, object]]:
    videos = _sealed(folder, "video", "mkv", start_ms, allow_gap=ticket.trial)
    spools = _sealed(
        folder,
        "spool",
        "ts",
        start_ms,
        allow_gap=ticket.trial,
        allow_terminal_incomplete=continuous and not ticket.trial,
    )
    hashed = []
    gaps = []
    for video in videos:
        digest = sealed_digest(video.path)
        hashed.append(
            Video(video.path.name, digest, video.path.stat().st_size, video.start_ms, video.end_ms)
        )
        session, gap = session.media(ticket.run_no, video.start_ms, video.end_ms, precision="PTS")
        if gap:
            gaps.append(gap)
    if hashed[: len(index.closed_videos)] != index.closed_videos:
        raise ValueError("已封存录像前缀发生变化")
    digests = [sealed_digest(piece.path) for piece in spools]
    index.verify(
        [(p.path.name, p.start_ms, p.end_ms, p.path.stat().st_size) for p in spools], digests
    )
    # 只有 FFmpeg 成功退出且两个清单均通过检查后，才写入完整性标志。
    manifest = {
        "session": str(ticket.session_id),
        "run": str(ticket.run_id),
        "fence": ticket.fence,
        "videos": [asdict(item) for item in hashed],
        "spool_sha256": digests,
        "spool_gaps": spool_gaps(
            [(p.path.name, p.start_ms, p.end_ms, p.path.stat().st_size) for p in spools],
            start_ms,
        ),
        "segments": [
            [s.path.name, s.start_ms, s.end_ms, s.path.stat().st_size] for s in (*videos, *spools)
        ],
    }
    return (
        Capture(ticket.run_id, session.disconnected(ticket.run_no), videos, spools, tuple(gaps)),
        tuple(hashed),
        manifest,
    )


class RecorderSupervisor:
    def __init__(
        self, root: Path, store: LeaseStore, *, rolling: RollingPolicy | None = None
    ) -> None:
        self.policy = rolling or RollingPolicy()
        self.root = root.resolve(strict=True)
        self.store = store
        self.epoch = uuid4()

    async def capture(
        self,
        session: Session,
        creator_id: UUID,
        source: bytes | TrialStream,
        *,
        start_ms: int,
        resume: bool = False,
        before_start: Callable[[Ticket], Awaitable[FeedGuard | None]] | None = None,
    ) -> Capture:
        trial = isinstance(source, TrialStream)
        continuous = isinstance(source, TrialStream) and source.continuous
        if trial and (before_start is None or (start_ms and not continuous) or resume):
            raise ValueError("试录必须复核且禁止续录")
        if isinstance(source, bytes) and (
            not source
            or len(source) > 64 * 1024**2
            or len(source) % 188
            or source[::188] != b"G" * (len(source) // 188)
        ):
            raise ValueError("仅支持受限的合成 TS 管道输入")
        if start_ms < (session.last_end_ms or 0) or (session.last_end_ms is None and start_ms):
            raise ValueError("无效会话偏移")
        starting = session.begin_run(resume=resume)
        size = len(source) if isinstance(source, bytes) else 32 * 1024**2
        with (
            await reserve_capacity(self.root, self.policy, size) as capacity,
            _claim(self.root, creator_id) as (fd, lock_id),
        ):
            ticket = await self.store.acquire(
                creator_id,
                session.session_id,
                {
                    "lock_id": lock_id,
                    "epoch": str(self.epoch),
                    "synthetic": not trial,
                    **({"continuous": True} if continuous else {}),
                    "start_ms": start_ms,
                    "previous_end_ms": session.last_end_ms,
                    "gap_reason": session.gap_reason,
                    "gap_precision": session.gap_precision,
                },
            )
            folder = self.root / ticket.run_id.hex
            try:
                before_feed = None
                if before_start is not None:
                    # 已取得租约且事务已结束。拒绝时复用失败收尾，避免留下空媒体目录。
                    before_feed = await before_start(ticket)
                folder.mkdir(mode=0o700)
                index = RollingIndex(folder, ticket, start_ms)
                await self._record(
                    (fd, capacity.fileno()), folder, ticket, source, index, before_feed
                )
                await asyncio.to_thread(self.policy.check, folder)
                # 短片可能在首次周期心跳前结束，写最终清单前先复核并续租。
                await self.store.update(ticket, {})
                result, videos, manifest = await asyncio.to_thread(
                    _prepare_manifest,
                    folder,
                    ticket,
                    replace(starting, run_no=ticket.run_no),
                    start_ms,
                    index,
                    continuous=continuous,
                )
                # 摘要计算和落盘同步可能跨过租约截止时间。旧代不能继续发布清单。
                await self.store.update(ticket, {})
                manifest_hash = await asyncio.to_thread(
                    publish_manifest, folder / "manifest.json", manifest
                )
            except MediaPermissionDenied:
                with suppress(LeaseConflict):
                    await self.store.update(
                        ticket, {"error_code": "PERMISSION_DENIED"}, terminal="PERMISSION_REVIEW"
                    )
                raise
            except BaseException as exc:
                # 旧代失败不得覆盖已经接管的进程。
                with suppress(LeaseConflict):
                    reason = (
                        "STORAGE"
                        if (
                            isinstance(exc, StoragePressure)
                            or (
                                isinstance(exc, OSError)
                                and exc.errno in (errno.ENOSPC, errno.EDQUOT)
                            )
                        )
                        else ("PRECHECK" if not folder.exists() else "FAILURE")
                    )
                    info: dict[str, object] = {"stop_reason": reason} if trial else {}
                    if trial and isinstance(exc, (RecorderProcessFailed, SpoolTimelineError)):
                        info["recoverable_failure"] = type(exc).__name__
                    if isinstance(exc, RecorderProcessFailed):
                        info["ffmpeg_exit_code"] = exc.exit_code
                        info["ffmpeg_error_code"] = exc.category
                    await self.store.update(ticket, info, terminal="FAILED")
                raise
            # 先在旧代租约下确认已封存清单摘要，事务失败时仅凭磁盘文件不得补登。
            await self.store.update(ticket, {"pending_final_sha256": manifest_hash})
            await self.store.update(
                ticket,
                {
                    "manifest": "manifest.json",
                    "manifest_sha256": manifest_hash,
                    "audio_batches": (len(result.spools) + 4) // 5,
                    "videos": videos,
                    "last_end_ms": result.session.last_end_ms,
                    "gaps": [asdict(gap) for gap in result.gaps],
                },
                terminal="STOPPED" if trial else "RECONNECT_WAIT",
            )
            return result

    async def _feed(self, process: asyncio.subprocess.Process, source: bytes) -> None:
        if not self.policy.readrate:
            await process.communicate(source)
            return
        # 测试回放将合成流按 TS 包对齐分块，按每秒份数供给，不依赖编解码器时钟。
        parts = self.policy.feed_parts
        chunk = ((len(source) // 188 + parts - 1) // parts) * 188
        stream = process.stdin
        assert stream is not None
        try:
            for offset in range(0, len(source), chunk):
                stream.write(source[offset : offset + chunk])
                await stream.drain()
                await asyncio.sleep(1 / self.policy.readrate)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            stream.close()
        await process.wait()

    async def _record(
        self,
        fds: tuple[int, int],
        folder: Path,
        ticket: Ticket,
        source: bytes | TrialStream,
        index: RollingIndex,
        before_feed: FeedGuard | None,
    ) -> None:
        live = isinstance(source, TrialStream)
        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            # 参考 DouyinLiveRecorder 对真实直播的容错：丢弃损坏包并保留能解开
            # 的后续媒体，不再用 -xerror 把输入中的单次异常升级为整场退出。
            *(["-fflags", "+discardcorrupt"] if live else ["-xerror"]),
            "-n",
            "-protocol_whitelist",
            "pipe",
            "-f",
            "flv" if live else "mpegts",
            "-i",
            "pipe:0",
            *_output("video", "mkv", 60, resilient=live),
            *_output("spool", "ts", 6, resilient=live),
            cwd=folder,
            pass_fds=fds,
            start_new_session=True,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE if live else asyncio.subprocess.DEVNULL,
        )
        stderr_tail = bytearray()

        async def drain_stderr() -> None:
            assert process.stderr is not None
            while chunk := await process.stderr.read(4096):
                stderr_tail.extend(chunk)
                if len(stderr_tail) > 8192:
                    del stderr_tail[:-8192]

        diagnostics = asyncio.create_task(drain_stderr()) if live else None
        early_exit = False
        try:
            timeout: float | None = 60
            if isinstance(source, TrialStream):
                if source.continuous:
                    timeout = None
            elif self.policy.readrate:
                # 仅按合成供流的最长等待调整超时，保留默认的 60 秒下限。
                timeout = max(60, 20 + self.policy.feed_parts / self.policy.readrate)
            async with asyncio.timeout(timeout):
                await self.store.update(
                    ticket, await asyncio.to_thread(_identity, process.pid, folder.name)
                )

                async def feed() -> None:
                    nonlocal early_exit
                    # FFmpeg 仅从管道读入。复核与首次写入在同一协程中连续执行。
                    if before_feed is not None:
                        await before_feed()
                    if isinstance(source, bytes):
                        await self._feed(process, source)
                    else:
                        stream = process.stdin
                        assert stream is not None
                        try:
                            async for piece in source.chunks:
                                try:
                                    stream.write(piece)
                                    await stream.drain()
                                except (BrokenPipeError, ConnectionResetError):
                                    # 子进程先退出时由 returncode 与 stderr 固定分类
                                    # 说明原因；不把管道断开的表象误报成根因。
                                    early_exit = True
                                    return
                        finally:
                            stream.close()
                        await process.wait()

                worker = asyncio.create_task(feed())
                try:
                    clock = asyncio.get_running_loop().time
                    heartbeat = clock() + 5
                    while not worker.done():
                        await asyncio.wait(
                            {worker},
                            timeout=1
                            if isinstance(source, TrialStream) and source.continuous
                            else 0.1,
                        )
                        if worker.done():
                            break
                        await asyncio.to_thread(self.policy.check, folder)
                        checkpoint = await asyncio.to_thread(
                            index.checkpoint,
                            publish_live=isinstance(source, TrialStream) and source.continuous,
                        )
                        if checkpoint or clock() >= heartbeat:
                            await self.store.update(
                                ticket,
                                checkpoint
                                or {"media_started": (folder / "video-000000.mkv").exists()},
                            )
                            heartbeat = clock() + 5
                    await worker
                finally:
                    worker.cancel()
                    await asyncio.gather(worker, return_exceptions=True)
                if process.returncode:
                    await asyncio.to_thread(self.policy.check, folder)
                    raise RecorderProcessFailed(
                        "FFmpeg 录制失败",
                        exit_code=process.returncode,
                        category=ffmpeg_failure_code(
                            bytes(stderr_tail), process.returncode, early_exit=early_exit
                        ),
                    )
                if early_exit:
                    raise RecorderProcessFailed(
                        "FFmpeg 提前退出",
                        exit_code=0,
                        category=ffmpeg_failure_code(bytes(stderr_tail), 0, early_exit=True),
                    )
        finally:
            # 只操作本次实际创建的直接子进程，不按数据库里的裸 PID 发信号。
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            if diagnostics is not None:
                if not diagnostics.done():
                    diagnostics.cancel()
                await asyncio.gather(diagnostics, return_exceptions=True)
