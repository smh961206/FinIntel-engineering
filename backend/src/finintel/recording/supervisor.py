"""单机合成 TS 及有限 FLV 的录制监管。没有网络、任意路径或平台凭证输入。"""

import asyncio
import csv
import errno
import fcntl
import hashlib
import logging
import os
import stat
import subprocess
import time
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import ExitStack, contextmanager, suppress
from dataclasses import asdict, dataclass, replace
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

from finintel.db.models import LiveSession, RecordingRun

from .capacity import reserve_capacity
from .input_journal import InputEvidence
from .input_recovery import recover_input
from .lease import (
    LeaseConflict,
    LeaseStore,
    PgLeaseStore,
    RecordingDatabaseBusy,
    RecordingLockBusy,
    Ticket,
    Video,
)
from .media_discontinuity import media_gap_evidence
from .packet_edges import edges
from .rolling import (
    RollingIndex,
    RollingPolicy,
    SpoolTimelineError,
    StoragePressure,
    publish_manifest,
    sealed_digest,
    spool_bounds,
    spool_gaps,
    spool_inventory,
)
from .session import Gap, Session

FeedGuard = Callable[[], Awaitable[None]]
logger = logging.getLogger(__name__)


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
    input_format: Callable[[], str] | None = None

    def media_format(self) -> str:
        value = self.input_format() if self.input_format is not None else "flv"
        if value not in ("flv", "mpegts", "mp4"):
            raise ValueError("直播输入封装无效")
        return value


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
def _claim(root: Path, scope: UUID) -> Iterator[tuple[int, str]]:
    # 父进程被强制退出后，继承描述符的子进程继续持锁。不能显式 LOCK_UN。
    fd = os.open(root / f"{scope}.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise RecordingLockBusy("录制进程仍持锁") from exc
        identity = os.read(fd, 64)
        if not identity:
            identity = uuid4().hex.encode()
            os.write(fd, identity)
            os.fsync(fd)
        yield fd, UUID(hex=identity.decode()).hex
    finally:
        os.close(fd)


def original_lock_scope(live: LiveSession, run: RecordingRun) -> UUID:
    """历史运行保留原博主文件锁；新版使用已冻结的平台账号文件锁。"""
    recorded = run.process_info.get("lock_account_id")
    if recorded is None:
        return live.creator_id
    if recorded != str(live.account_id):
        raise LeaseConflict("原录制锁账号不匹配")
    return live.account_id


@contextmanager
def claim_existing(
    root: Path, scope: UUID, *, account_scope: UUID | None = None
) -> Iterator[tuple[int, str]]:
    lock = root / f"{scope}.lock"
    if lock.is_symlink() or not lock.is_file() or lock.stat().st_size != 32:
        raise LeaseConflict("缺少原录制锁")
    with ExitStack() as stack:
        claimed = stack.enter_context(_claim(root, scope))
        if account_scope is not None and account_scope != scope:
            stack.enter_context(_claim(root, account_scope))
        yield claimed


@contextmanager
def claim_recorded_runs(
    root: Path, live: LiveSession, runs: Sequence[RecordingRun]
) -> Iterator[None]:
    """同场跨版本续录可能同时存在两种锁；逐一核对原身份。"""
    scopes = {run.id: original_lock_scope(live, run) for run in runs}
    with ExitStack() as stack:
        identities = {
            scope: stack.enter_context(claim_existing(root, scope))[1]
            for scope in sorted(set(scopes.values()))
        }
        if live.account_id not in identities:
            stack.enter_context(_claim(root, live.account_id))
        if any(run.process_info.get("lock_id") != identities[scopes[run.id]] for run in runs):
            raise LeaseConflict("原录制锁身份不匹配")
        yield


def _identity(pid: int, marker: str) -> dict[str, str | int]:
    info: dict[str, str | int] = {"pid": pid, "pgid": pid, "marker": marker}
    # 仅作诊断。macOS 无 /proc，接管安全性只依赖继承锁，不凭 PID 或时钟猜测。
    if Path("/proc/self/ns/pid").exists():
        info["pid_namespace"] = os.readlink("/proc/self/ns/pid")
        for current, key in ((1, "pid1_start_ticks"), (pid, "start_ticks")):
            try:
                stat = Path(f"/proc/{current}/stat").read_text()
            except (FileNotFoundError, ProcessLookupError):
                # 子进程可能在打开或读取 stat 时退出，仅缺省它的启动时间。
                if current == 1:
                    raise
                continue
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
    inspect_empty_video_tail: bool = False,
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
            empty_tail = (
                inspect_empty_video_tail and kind == "video" and i == len(rows) - 1 and i > 0
            )
            if (
                name != path.name
                or (not path.stat().st_size and not empty_tail)
                or left >= right
                or left < previous
            ):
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
    partial_spool = False
    try:
        spools = _sealed(
            folder,
            "spool",
            "ts",
            start_ms,
            allow_gap=ticket.trial,
            allow_terminal_incomplete=continuous and not ticket.trial,
        )
    except (ValueError, ArithmeticError, FileNotFoundError, subprocess.SubprocessError) as exc:
        if not (continuous and ticket.trial):
            raise
        logger.warning("封存核验异常 run=%s stage=SPOOL type=%s", ticket.run_id, type(exc).__name__)
        # MKV 是正式录像，TS 是独立的播放/音频派生源。TS 后缀无法核验时，
        # 逐包及完整解码独立证明 MKV，同时只保留曾公布的可信 TS 范围。
        verified_videos, _ = verify_closed_videos(folder, start_ms)
        if tuple((v.start_ms, v.end_ms) for v in verified_videos) != tuple(
            (v.start_ms, v.end_ms) for v in videos
        ):
            raise SpoolTimelineError("独立录像核验范围不一致") from None
        spools = tuple(
            Segment(folder / name, left, right) for name, left, right, _ in index.pieces
        ) + tuple(
            Segment(folder / f"spool-{i:06d}.ts", left, right)
            for i, (left, right, _, _) in enumerate(index.pending, len(index.pieces))
        )
        partial_spool = True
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
    if partial_spool:
        if tuple(hashed) != verified_videos:
            raise SpoolTimelineError("独立录像核验后摘要变化")
        manifest["spool_validation"] = {
            "state": "PARTIAL",
            "reason": "SPOOL_EVIDENCE",
            "verified_count": len(spools),
        }
    if ticket.trial:
        gaps.extend(media_gap_evidence(folder, hashed, start_ms, manifest))
    return (
        Capture(ticket.run_id, session.disconnected(ticket.run_no), videos, spools, tuple(gaps)),
        tuple(hashed),
        manifest,
    )


class DamagedFinalVideo(ValueError):
    def __init__(self, csv_digest: str, tail_digest: str) -> None:
        super().__init__("尾片未通过独立核验，已公布前缀全部通过")
        self.csv_digest = csv_digest
        self.tail_digest = tail_digest


def _decode_closed_segment(segment: Segment, row: list[str], i: int) -> None:
    tracks = edges(segment.path)
    start = round(Decimal(row[1]) * 1000)
    end = round(Decimal(row[2]) * 1000)
    video = tracks["video"]
    if i:
        # FFmpeg 按视频关键帧切片，音频包可能先于本片视频起点。
        valid_start = abs(video.first - start) <= 5
    else:
        first = min(track.first for track in tracks.values())
        # FLV 含 B 帧时，首片 CSV 仍从零开始，而展示时间包含编码重排延迟。
        valid_start = abs(first - start) <= 5 or (start == 0 and 0 <= first <= 1000)
    if not valid_start or abs(video.last + video.duration - end) > 5:
        raise SpoolTimelineError("录像包时间与清单不符")
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-threads",
            "1",
            "-protocol_whitelist",
            "file",
            "-i",
            str(segment.path),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-f",
            "null",
            "-",
        ],
        check=True,
        timeout=180,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )


def verify_closed_videos(
    folder: Path,
    origin: int,
    *,
    check_idle: Callable[[], None] | None = None,
    published_prefix: tuple[Video, ...] = (),
) -> tuple[tuple[Video, ...], str]:
    """仅核验已关闭 CSV 中的原始 MKV，独立于 TS；不修改原件。"""
    csv_path = folder / "video.csv"
    if (
        folder.is_symlink()
        or csv_path.is_symlink()
        or not csv_path.is_file()
        or csv_path.stat().st_size > 4 * 1024**2
        or not csv_path.read_bytes().endswith(b"\n")
    ):
        raise SpoolTimelineError("录像清单未关闭")
    csv_digest = sealed_digest(csv_path)
    segments = _sealed(
        folder,
        "video",
        "mkv",
        origin,
        allow_gap=True,
        inspect_empty_video_tail=bool(published_prefix),
    )
    rows = list(csv.reader(csv_path.read_text().splitlines()))
    verified: list[Video] = []
    for i, (segment, row) in enumerate(zip(segments, rows, strict=True)):
        if check_idle:
            check_idle()
        # 空尾片不满足 sealed_digest 的封存条件，只能作为排除证据。
        # 不放宽整批核验、入库、读取以及原始文件清理的任何门槛。
        meta = segment.path.lstat()
        if not stat.S_ISREG(meta.st_mode):
            raise ValueError("录像片不是普通文件")
        if meta.st_size == 0:
            if (
                published_prefix
                and i == len(segments) - 1
                and tuple(verified) == published_prefix
                and sealed_digest(csv_path) == csv_digest
                and segment.path.lstat() == meta
            ):
                raise DamagedFinalVideo(csv_digest, hashlib.sha256(b"").hexdigest())
            raise ValueError("录像片为空")
        digest = sealed_digest(segment.path)
        size = segment.path.stat().st_size
        try:
            _decode_closed_segment(segment, row, i)
        except (ValueError, subprocess.CalledProcessError) as exc:
            # 只有最后一片自身不可解码时才能返回已经逐片核验的滚动前缀。
            # 超时、权限、文件变化、核验中途开播均不允许走此分支。
            if (
                not published_prefix
                or i != len(segments) - 1
                or tuple(verified) != published_prefix
                or sealed_digest(csv_path) != csv_digest
                or sealed_digest(segment.path) != digest
            ):
                raise
            raise DamagedFinalVideo(csv_digest, digest) from exc
        if sealed_digest(segment.path) != digest or segment.path.stat().st_size != size:
            raise SpoolTimelineError("录像核验期间发生变化")
        verified.append(Video(segment.path.name, digest, size, segment.start_ms, segment.end_ms))
    if sealed_digest(csv_path) != csv_digest:
        raise SpoolTimelineError("录像清单核验期间发生变化")
    return tuple(verified), csv_digest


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
        scope = (
            await self.store.lock_scope(creator_id, session.session_id)
            if isinstance(self.store, PgLeaseStore)
            else creator_id
        )
        with (
            await reserve_capacity(self.root, self.policy, size) as capacity,
            _claim(self.root, scope) as (fd, lock_id),
        ):
            ticket = await self.store.acquire(
                creator_id,
                session.session_id,
                {
                    "lock_id": lock_id,
                    **(
                        {"lock_account_id": str(scope)}
                        if isinstance(self.store, PgLeaseStore)
                        else {}
                    ),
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
            failure_stage = "PRECHECK"
            try:
                before_feed = None
                if before_start is not None:
                    # 已取得租约且事务已结束。拒绝时复用失败收尾，避免留下空媒体目录。
                    before_feed = await before_start(ticket)
                folder.mkdir(mode=0o700)
                index = RollingIndex(folder, ticket, start_ms)
                failure_stage = "CAPTURE"
                recorded_input = await self._record(
                    (fd, capacity.fileno()), folder, ticket, source, index, before_feed
                )
                failure_stage = "FINALIZE"
                await asyncio.to_thread(self.policy.check, folder)
                # 短片可能在首次周期心跳前结束，写最终清单前先复核并续租。
                await self.store.update(ticket, {})

                reserve_deferred = getattr(self.store, "reserve_deferred", None)
                if (
                    continuous
                    and recorded_input is not None
                    and getattr(self.store, "defer_archive", False)
                    and callable(reserve_deferred)
                ):
                    from .deferred_archive import deferred_boundary
                    from .input_journal import verify_closed_marker
                    from .input_reservation import INPUT_KIND

                    proof, needs_replay = recorded_input
                    reservation = None
                    if not needs_replay:
                        started = time.monotonic()
                        try:
                            reservation = await asyncio.to_thread(
                                deferred_boundary, folder, start_ms, proof
                            )
                        except (
                            OSError,
                            ValueError,
                            ArithmeticError,
                            subprocess.SubprocessError,
                        ) as exc:
                            # 子进程异常可能包含命令、路径和输出，不能直接记录。
                            logger.warning(
                                "封存核验异常 run=%s stage=RESERVE type=%s elapsed_ms=%d",
                                ticket.run_id,
                                type(exc).__name__,
                                round((time.monotonic() - started) * 1000),
                            )
                    if reservation is None:
                        # 失败进程即便留下完整 CSV，也只能证明前缀。终点由后台重放核定。
                        await asyncio.to_thread(
                            verify_closed_marker,
                            folder,
                            run=str(ticket.run_id),
                            session=str(ticket.session_id),
                            fence=ticket.fence,
                            evidence=proof,
                        )
                        reservation = {"kind": INPUT_KIND, "input": proof.metadata()}
                    if await reserve_deferred(ticket, reservation):
                        # 这里只释放采集代次，不声称录像已核验。后台持旧运行独立锁封存。
                        return Capture(
                            ticket.run_id,
                            replace(starting, run_no=ticket.run_no).disconnected(ticket.run_no),
                            (),
                            (),
                            (),
                        )

                # 独立 MKV 完整解码可能超过录制租约时长；核验阶段继续续租并保有排他锁。
                def finalize() -> tuple[Capture, tuple[Video, ...], dict[str, object]]:
                    local_session = replace(starting, run_no=ticket.run_no)
                    if recorded_input is not None and recorded_input[1]:
                        return recover_input(
                            folder,
                            ticket,
                            local_session,
                            start_ms,
                            index,
                            recorded_input[0],
                            self.policy,
                            (fd, capacity.fileno()),
                        )
                    try:
                        capture, final_videos, final_manifest = _prepare_manifest(
                            folder, ticket, local_session, start_ms, index, continuous=continuous
                        )
                    except (
                        ValueError,
                        ArithmeticError,
                        FileNotFoundError,
                        subprocess.SubprocessError,
                    ) as exc:
                        if recorded_input is None:
                            raise
                        logger.warning(
                            "封存核验异常 run=%s stage=INLINE type=%s",
                            ticket.run_id,
                            type(exc).__name__,
                        )
                        return recover_input(
                            folder,
                            ticket,
                            local_session,
                            start_ms,
                            index,
                            recorded_input[0],
                            self.policy,
                            (fd, capacity.fileno()),
                        )
                    if recorded_input is not None:
                        final_manifest["input_capture"] = recorded_input[0].metadata()
                    return capture, final_videos, final_manifest

                finalizing = asyncio.create_task(asyncio.to_thread(finalize))
                try:
                    if continuous:
                        while not finalizing.done():
                            await asyncio.wait({finalizing}, timeout=5)
                            if not finalizing.done():
                                await self.store.update(ticket, {})
                    result, videos, manifest = await asyncio.shield(finalizing)
                finally:
                    # to_thread 不能被强制中止，旧核验必须退出后才能释放目录锁。
                    await asyncio.gather(finalizing, return_exceptions=True)
                # 摘要计算和落盘同步可能跨过租约截止时间。旧代不能继续发布清单。
                await self.store.update(ticket, {})
                failure_stage = "PUBLISH"
                manifest_hash = await asyncio.to_thread(
                    publish_manifest, folder / "manifest.json", manifest
                )
            except MediaPermissionDenied:
                with suppress(LeaseConflict):
                    await self.store.update(
                        ticket,
                        {
                            "error_code": "PERMISSION_DENIED",
                            "stop_error_stage": failure_stage,
                            "stop_error_type": "MediaPermissionDenied",
                        },
                        terminal="PERMISSION_REVIEW",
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
                    if trial:
                        # 仅保存类型和系统错误编号，不保存可能包含地址或凭证的异常正文。
                        info.update(
                            stop_error_stage=failure_stage,
                            stop_error_type=type(exc).__name__,
                            stop_error_errno=exc.errno if isinstance(exc, OSError) else None,
                        )
                    if trial and (
                        isinstance(exc, (RecorderProcessFailed, SpoolTimelineError))
                        or (failure_stage == "CAPTURE" and isinstance(exc, RecordingDatabaseBusy))
                    ):
                        info["recoverable_failure"] = type(exc).__name__
                    if isinstance(exc, RecorderProcessFailed):
                        info["ffmpeg_exit_code"] = exc.exit_code
                        info["ffmpeg_error_code"] = exc.category
                    await self.store.update(ticket, info, terminal="FAILED")
                raise
            # 先在旧代租约下确认已封存清单摘要，事务失败时仅凭磁盘文件不得补登。
            validation_state = "PARTIAL" if manifest.get("spool_validation") else None
            await self.store.update(
                ticket,
                {
                    "pending_final_sha256": manifest_hash,
                    **spool_inventory(manifest),
                    **(
                        {"raw_recovery": manifest["raw_recovery"]}
                        if "raw_recovery" in manifest
                        else {}
                    ),
                },
            )
            await self.store.update(
                ticket,
                {
                    "manifest": "manifest.json",
                    "manifest_sha256": manifest_hash,
                    "audio_batches": (len(result.spools) + 4) // 5,
                    "videos": videos,
                    "last_end_ms": result.session.last_end_ms,
                    "gaps": [asdict(gap) for gap in result.gaps],
                    "media_validation_state": validation_state,
                    **(
                        {
                            "media_gap_validation": manifest["media_gap_validation"],
                            "media_gaps": manifest.get("media_gaps", []),
                            "audio_joins": manifest.get("audio_joins", []),
                        }
                        if "media_gap_validation" in manifest
                        else {}
                    ),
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
    ) -> tuple[InputEvidence, bool] | None:
        if isinstance(source, TrialStream) and source.continuous:
            from .continuous_processor import record_continuous

            return await record_continuous(self, fds, folder, ticket, source, index, before_feed)
        live = isinstance(source, TrialStream)
        media_format = source.media_format() if isinstance(source, TrialStream) else "mpegts"
        process = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            *(["-fflags", "+discardcorrupt"] if live else ["-xerror"]),
            "-n",
            "-protocol_whitelist",
            "pipe",
            "-f",
            media_format,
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
        early_exit = False

        async def drain_stderr() -> None:
            assert process.stderr is not None
            while chunk := await process.stderr.read(4096):
                stderr_tail.extend(chunk)
                if len(stderr_tail) > 8192:
                    del stderr_tail[:-8192]

        async def feed() -> None:
            nonlocal early_exit
            if before_feed is not None:
                await before_feed()
            if isinstance(source, bytes):
                await self._feed(process, source)
                return
            stream = process.stdin
            assert stream is not None
            try:
                async for piece in source.chunks:
                    stream.write(piece)
                    await stream.drain()
            except (BrokenPipeError, ConnectionResetError):
                early_exit = True
            finally:
                stream.close()
            await process.wait()

        diagnostics = asyncio.create_task(drain_stderr()) if live else None
        worker: asyncio.Task[None] | None = None
        check: asyncio.Task[dict[str, object] | None] | None = None
        try:
            timeout = 60.0
            if not live and self.policy.readrate:
                timeout = max(60, 20 + self.policy.feed_parts / self.policy.readrate)
            async with asyncio.timeout(timeout):
                await self.store.update(
                    ticket, await asyncio.to_thread(_identity, process.pid, folder.name)
                )
                worker = asyncio.create_task(feed())
                clock = asyncio.get_running_loop().time
                heartbeat = clock() + 5
                while not worker.done() or check is not None:
                    tasks = ({worker} if not worker.done() else set()) | (
                        {check} if check else set()
                    )
                    await asyncio.wait(tasks, timeout=0.1, return_when=asyncio.FIRST_COMPLETED)
                    if worker.done():
                        await worker
                    else:
                        await asyncio.to_thread(self.policy.check, folder)
                    if check is not None and check.done():
                        checkpoint = check.result()
                        if checkpoint:
                            await self.store.update(ticket, checkpoint)
                            heartbeat = clock() + 5
                        check = None
                    if clock() >= heartbeat:
                        await self.store.update(
                            ticket, {"media_started": (folder / "video-000000.mkv").exists()}
                        )
                        heartbeat = clock() + 5
                    if not worker.done() and check is None:
                        check = asyncio.create_task(asyncio.to_thread(index.checkpoint))
                await worker
                if process.returncode or early_exit:
                    code = process.returncode or 0
                    if code:
                        await asyncio.to_thread(self.policy.check, folder)
                    raise RecorderProcessFailed(
                        "FFmpeg 录制失败" if code else "FFmpeg 提前退出",
                        exit_code=code,
                        category=ffmpeg_failure_code(
                            bytes(stderr_tail), code, early_exit=early_exit
                        ),
                    )
                # 进程关闭后的最后一次已验证滚动前缀仍可恢复，避免最终清单事务
                # 尚未提交时遗漏刚关闭的 MKV。完整尾片继续由最终封存核验。
                if not live and self.policy.readrate:
                    checkpoint = await asyncio.to_thread(index.checkpoint)
                    if checkpoint:
                        await self.store.update(ticket, checkpoint)
        finally:
            if worker is not None:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
            if process.returncode is None:
                with suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
            if check is not None:
                await asyncio.gather(check, return_exceptions=True)
            if diagnostics is not None:
                diagnostics.cancel()
                await asyncio.gather(diagnostics, return_exceptions=True)
        return None
