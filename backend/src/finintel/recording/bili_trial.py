"""双平台单场录制及按在播状态重连，兼容 ADR-064、065 试录。"""

import asyncio
import contextlib
import logging
import subprocess
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from urllib.parse import urlsplit
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from finintel.auth.bili_media import (
    MEDIA_DENIED,
    MEDIA_LIMITED,
    MEDIA_NOT_FOUND,
    MEDIA_OK,
    MEDIA_REDIRECT_REJECTED,
    MEDIA_TEMPORARY,
    read_failure_detail,
)
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import (
    RECORDING_GRACE_SECONDS,
    PlatformSessions,
    SessionBlocked,
    SessionLease,
)
from finintel.auth.poll_errors import (
    ENTER_RECOVERABLE,
    POLL_TEMPORARY_REASONS,
    EnterUnavailable,
    Limited,
    PollTemporary,
    VerificationStopped,
)
from finintel.collection.live_poll import probe_started_after
from finintel.collection.monitor_limits import platform_cooldown
from finintel.collection.rooms import Observation
from finintel.db.models import MonitorCursor, PlatformAccount
from finintel.db.session import Database

from .bili import BiliBinding, BiliPoll
from .bili_sources import (
    DouyinReflowReader,
    PlayReader,
    bili_routes,
    route_host_key,
)
from .candidates import _expiry
from .douyin import douyin_flvs, douyin_reflow_as_enter
from .flv_continuity import (
    FlvClockRegression,
    FlvConfigurationChanged,
    FlvContinuity,
    FlvContinuityError,
    media_track,
)
from .flv_transfer import FlvTransfer
from .hls_input import HlsInput, HlsNetworkFailure, fetch_resource
from .lease import LeaseConflict, PgLeaseStore, Ticket
from .media_progress import MEDIA_IDLE_SECONDS, TRACK_IDLE_SECONDS, MediaProgress, MediaStalled
from .preflight import ManualStop, PreflightBlocked, _require_current, _target
from .reconcile import recover_real_prefix
from .retry import TRANSIENT_PREFLIGHT_STATUS, AutoRetry
from .rolling import SpoolTimelineError, StoragePressure, live_rolling_policy
from .route_feedback import FAILURE_TTL, FlvHandoff
from .session import Session
from .supervisor import (
    FeedGuard,
    MediaPermissionDenied,
    RecorderProcessFailed,
    RecorderSupervisor,
    TrialStream,
)

HEADER = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"
STATUS_REFRESH_AFTER_GRACE_SECONDS = 45
EOF_RECHECK_SECONDS = 8.0
# ADR-217 约定 EOF 后等待同场复核的总上限。独立于监控探测时限，
# 避免调整平台网络超时时连带推迟录制封存。
EOF_RECHECK_WAIT_SECONDS = 24.0
FAST_CONNECT_SECONDS = 5.0
FAST_HEADER_SECONDS = 3.0
TRANSIENT_CAPTURE_CODES = frozenset(
    {
        "STATUS_STALE",
        "STATUS_UNAVAILABLE",
        "TARGET_STALE",
        "LEASE_STALE",
        "NETWORK",
        "NOT_FOUND",
        "HEADER_INTERRUPTED",
        "REFLOW_UNAVAILABLE",
        "REFLOW_NOT_LIVE",
        "REFLOW_STREAM_MISSING",
        "ENTER_STREAM_MISSING",
        "ENTER_NOT_LIVE",
        "FLV_UNAVAILABLE",
    }
)


TEMPORARY_ROUTE_FAILURES = (
    TRANSIENT_CAPTURE_CODES | ENTER_RECOVERABLE | POLL_TEMPORARY_REASONS | {"ENTER_HEVC_ONLY"}
)


class FlvBoundaryEOF(asyncio.IncompleteReadError):
    """对端在读取下一个标签头之前关闭，区别于已接收标签头的截断。"""


@dataclass(slots=True)
class _FlvReceipt:
    """只记录本条连接的完整媒体标签，守卫通过后才用于续录。"""

    last_media: float | None = None
    local_wait_ms: int = 0
    first_media_at: datetime | None = None
    run_id: UUID | None = None


async def _douyin_header(reader: asyncio.StreamReader, budget: float = 8) -> bool:
    """仅在媒体 200 后，首包网络中断或有效前缀被截断时允许等待同场换线。"""
    try:
        async with asyncio.timeout(budget):
            header = await reader.readexactly(len(HEADER))
    except asyncio.IncompleteReadError as exc:
        if not HEADER.startswith(exc.partial):
            raise PreflightBlocked("FLV_HEADER") from None
        return False
    except (ConnectionError, TimeoutError):
        return False
    if header != HEADER:
        raise PreflightBlocked("FLV_HEADER")
    return True


async def flv_tags(
    reader: asyncio.StreamReader,
    guard: FeedGuard,
    *,
    continuous: bool = False,
    warn: Callable[[], None] | None = None,
    recovered: FeedGuard | None = None,
    receipt: _FlvReceipt | None = None,
) -> AsyncIterator[bytes]:
    """逐枚读取完整 FLV 标签；不自行补头，供首连和同进程换线共用。"""
    first = None
    loop = asyncio.get_running_loop()
    check = loop.time() + 2
    progress = MediaProgress(loop.time(), MEDIA_IDLE_SECONDS, TRACK_IDLE_SECONDS)
    warned = False
    # StreamReader 的有界缓冲在本地复核及落盘期间继续接收。仅给已积压的
    # 完整标签一次短暂排空机会，同一媒体截止点不能靠元数据或重复包不断延长。
    probe_for: float | None = None
    probe_until = 0.0
    local_pause = 0.0

    def stalled(stage: str) -> MediaStalled:
        # 取流超时不能推断对端停流。仅在失败时记录这一次的等待，不采集标签正文。
        now = loop.time()
        logging.getLogger(__name__).warning(
            "FLV 媒体超时 run=%s stage=%s probe=%s last_local_ms=%d "
            "audio_idle_ms=%d video_idle_ms=%d",
            receipt.run_id if receipt else None,
            stage,
            probe_for == progress.deadline(),
            round(local_pause * 1000),
            round((now - progress.last["audio"]) * 1000),
            round((now - progress.last["video"]) * 1000),
        )
        return MediaStalled("FLV_MEDIA_STALLED")

    async def read(size: int, deadline: float) -> bytes:
        nonlocal warned
        if (
            continuous
            and warn
            and not warned
            and deadline != probe_until
            and progress.warning_at() < deadline
        ):
            if loop.time() >= progress.warning_at():
                warned = True
                warn()
            else:
                try:
                    async with asyncio.timeout_at(progress.warning_at()):
                        return await reader.readexactly(size)
                except TimeoutError:
                    # readexactly 取消时保留未消费的缓冲。预警仅启动元数据查询，
                    # 本次完整标签仍使用原 hard deadline，避免丢掉迟来的有效帧。
                    warned = True
                    warn()
        async with asyncio.timeout_at(deadline):
            return await reader.readexactly(size)

    while True:
        # 脚本、解码配置和半截标签均不刷新完整媒体截止时间。
        deadline = progress.deadline() if continuous else loop.time() + 18
        if continuous and loop.time() >= deadline:
            now = loop.time()
            if probe_for != deadline and local_pause >= 0.05:
                probe_for, probe_until = deadline, now + 0.1
            if probe_for != deadline or now >= probe_until:
                raise stalled("DEADLINE")
            deadline = probe_until
        try:
            tag = await read(11, deadline)
        except asyncio.IncompleteReadError as exc:
            if not exc.partial:
                raise FlvBoundaryEOF(exc.partial, exc.expected) from exc
            raise
        except TimeoutError:
            if continuous:
                raise stalled("HEADER") from None
            raise
        size = int.from_bytes(tag[1:4])
        if tag[0] not in (8, 9, 18) or size > 4 * 1024**2 or tag[8:] != bytes(3):
            raise ValueError("FLV 标签无效")
        stamp = int.from_bytes(tag[7:8] + tag[4:7])
        if tag[0] != 18:
            if first is None:
                first = stamp
            if not continuous and stamp - first >= 20000:
                return
        try:
            payload = await read(size + 4, deadline)
        except TimeoutError:
            if continuous:
                raise stalled("PAYLOAD") from None
            raise
        if int.from_bytes(payload[-4:]) != size + 11:
            raise ValueError("FLV 长度无效")
        complete = tag + payload
        track = media_track(complete)
        if track:
            arrived = loop.time()
            progress.observe(track, stamp, arrived)
            # 预取收尾和守卫可能阻塞。先记完整标签读毕时刻，仍待检查通过才交付。
            if receipt is not None:
                receipt.last_media = arrived
                if receipt.first_media_at is None:
                    receipt.first_media_at = datetime.now(UTC)
        ready_at = loop.time()
        if warned and loop.time() < progress.warning_at():
            warned = False
            if recovered:
                await recovered()
        if loop.time() >= check:
            await guard()
            check = loop.time() + 2
        yield complete
        local_pause = loop.time() - ready_at
        if receipt is not None:
            receipt.local_wait_ms = max(receipt.local_wait_ms, round(local_pause * 1000))


async def flv_chunks(
    reader: asyncio.StreamReader, guard: FeedGuard, *, continuous: bool = False
) -> AsyncIterator[bytes]:
    """相容入口：首连接写 FLV 头，标签仍按完整帧交付。"""
    yield HEADER
    try:
        async for tag in flv_tags(reader, guard, continuous=continuous):
            yield tag
    except ManualStop:
        return


def _playlist_failure(exc: Exception) -> str:
    if isinstance(exc, HlsNetworkFailure):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return "TIMEOUT"
    if isinstance(exc, ValueError):
        return "INVALID_PLAYLIST"
    return "NETWORK"


def auth_stop_detail(exc: Exception) -> dict[str, str]:
    """只记安全分类。平台权限、凭据失效及不明阻断不能作为身份复核恢复。"""
    if not isinstance(exc, SessionBlocked) or str(exc) == "UNKNOWN":
        return {}
    if str(exc) == "VERIFY" and exc.identity and exc.platform == "douyin":
        return {"auth_block_kind": "IDENTITY_VERIFY"}
    code = str(exc)
    if code not in {
        "LIMITED",
        "PERMISSION_DENIED",
        "MISSING",
        "REVOKED",
        "UNREADABLE",
        "EXPIRED",
        "STALE",
    }:
        code = "OTHER"
    return {"auth_block_kind": code}


def stop_reason(exc: Exception) -> tuple[str, bool]:
    """只有瞬时故障允许在封存后等待同一授权下的新 LIVE。"""
    if isinstance(exc, SessionBlocked):
        return ("AUTH_UNKNOWN", True) if str(exc) == "UNKNOWN" else ("AUTH_BLOCKED", False)
    if isinstance(exc, PreflightBlocked):
        if str(exc) == "STATUS_STALE":
            return "STATUS_STALE", True
        if str(exc) == "NETWORK":
            return "NETWORK", True
        if str(exc) == "OFFLINE":
            return "OFFLINE", False
        if str(exc) == "SWITCH_HLS":
            return "STREAM_ENDED", True
        return "TARGET_CHANGED", False
    if isinstance(exc, TimeoutError):
        return "TIMEOUT", True
    if isinstance(exc, asyncio.IncompleteReadError):
        return "STREAM_ENDED", True
    if isinstance(exc, ConnectionError):
        return "NETWORK", True
    return "FAILURE", False


def status_fresh(
    last_success_at: datetime | None, now: datetime, grace_until: datetime | None
) -> bool:
    """身份宽限期间不能把监控未刷新误判成目标失联；只宽限到独立截止时间。"""
    if last_success_at is not None and timedelta(0) <= now - last_success_at <= timedelta(
        seconds=75
    ):
        return True
    return grace_until is not None and now < grace_until


class BiliTrial:
    def __init__(
        self,
        scope: UUID,
        db: Database,
        sessions: PlatformSessions,
        read: PlayReader,
        root: Path,
        socket: Path,
        *,
        backup: PlayReader | None = None,
        douyin_reflow: DouyinReflowReader | None = None,
        media_hint: tuple[str, dict[str, object]] | None = None,
        preferred_source: str | None = None,
        preferred_host: str | None = None,
        standby: FlvHandoff | None = None,
        failed_routes: dict[str, datetime] | None = None,
        direct: bool = False,
        platform: Platform = "bilibili",
        provider_room_id: str | None = None,
        continue_from: UUID | None = None,
        reviewed_run: UUID | None = None,
        rejected_preflight: UUID | None = None,
        restart_failed_run: UUID | None = None,
        retry_precheck_run: UUID | None = None,
        auto_identity: str | None = None,
        resume: AutoRetry | None = None,
        hls_previous: dict[str, object] | None = None,
        defer_archive: bool = False,
        recheck: Callable[[PlatformAccount, UUID, datetime], Awaitable[None]] | None = None,
        report_limit: Callable[[PlatformAccount, float | None], Awaitable[None]] | None = None,
    ):
        if direct and (continue_from or rejected_preflight):
            raise ValueError("持续首录不能复用旧运行")
        self.platform = platform
        self.provider_room_id = provider_room_id
        self.douyin_reflow = douyin_reflow
        self.media_hint = media_hint
        self.preferred_source = preferred_source
        self.preferred_host = preferred_host
        self.standby = standby
        self.handoff: FlvHandoff | None = None
        self.incoming: FlvTransfer | None = None
        self.outgoing: FlvTransfer | None = None
        self.failed_routes = failed_routes or {}
        if platform == "douyin" and ((not direct and not resume) or not provider_room_id):
            raise ValueError("抖音持续录制需绑定本场标识")
        if restart_failed_run and (
            platform != "bilibili"
            or not direct
            or continue_from
            or reviewed_run
            or rejected_preflight
        ):
            raise ValueError("首次失败重录范围冲突")
        self.continuous = direct or continue_from is not None
        self.auto_identity = auto_identity
        self.resume = resume
        self.hls_previous = hls_previous
        self.defer_archive = defer_archive
        self.recheck = recheck
        self.report_limit = report_limit
        self.disconnected_at: datetime | None = (
            resume.since
            if resume
            and not resume.reviewed_redirect
            and not resume.reviewed_douyin
            and not resume.reviewed_auth
            else None
        )
        self.original: tuple[BiliBinding, UUID, bytes] | None = None
        self.scope = scope
        self.continue_from = continue_from
        self.restarts = resume.attempt if resume else 0
        self.reviewed_run = reviewed_run
        self.rejected_preflight = rejected_preflight
        self.restart_failed_run = restart_failed_run
        self.retry_precheck_run = retry_precheck_run
        if retry_precheck_run and (
            not continue_from or restart_failed_run or reviewed_run or rejected_preflight
        ):
            raise ValueError("复核启动失败授权冲突")
        self.db = db
        self.sessions = sessions
        self.read = read
        self.backup = backup
        self.root = root
        self.socket = socket
        self.used = False

    async def _cooling_down(self) -> bool:
        async with self.db.session() as db:
            return await db.scalar(platform_cooldown(self.platform, datetime.now(UTC))) is not None

    async def _live(self, binding: BiliBinding, *, observed_after: datetime | None = None) -> bool:
        async with self.db.session() as db:
            cursor = await db.scalar(
                select(MonitorCursor).where(
                    MonitorCursor.account_id == binding.account_id, MonitorCursor.kind == "live"
                )
            )
            now = datetime.now(UTC)
            return bool(
                cursor
                and cursor.state == "LIVE"
                and cursor.cursor_data.get("provider_room_id") == self.provider_room_id
                and cursor.cursor_data.get("session_id") == str(self.scope)
                and cursor.cursor_data.get("revision") == binding.revision
                and cursor.last_success_at
                and timedelta(0) <= now - cursor.last_success_at <= timedelta(seconds=75)
                and (observed_after is None or probe_started_after(cursor, observed_after))
                and (not self.resume or probe_started_after(cursor, self.resume.observed_after))
                and (
                    self.disconnected_at is None
                    or probe_started_after(cursor, self.disconnected_at)
                )
            )

    async def __call__(self, a: PlatformAccount, lease: SessionLease, session_id: UUID) -> None:
        room = a.web_rid if self.platform == "douyin" else a.room_id
        if (
            self.used
            or a.platform != self.platform
            or not room
            or lease.platform != self.platform
            or session_id != self.scope
        ):
            return
        self.used = True
        now = datetime.now(UTC)
        binding = BiliBinding(
            a.id,
            a.creator_id,
            a.external_uid,
            room,
            a.room_binding_revision,
            self.platform,
            self.provider_room_id,
        )
        previous = BiliPoll(
            now,
            Observation("LIVE", self.provider_room_id, binding=room),
            binding=binding,
            lease=lease,
        )
        continuous = self.continuous
        disconnected = False
        status_grace_until: datetime | None = None
        writer: asyncio.StreamWriter | None = None
        reader: asyncio.StreamReader
        ticket: Ticket
        attempted_ticket: Ticket | None = None
        route_cache: list[tuple[str, str]] | None = None
        bili_hint_used = False
        douyin_hint_used = False
        connect_round = -1
        media_connections = 0
        candidate_failures: dict[str, int] = {}
        failed_hosts = self.failed_routes.copy()
        candidate_started = asyncio.get_running_loop().time()
        connected_host: str | None = None
        connected_source = ""
        transferred: tuple[bytes, ...] = ()
        longest_wait = 0
        flv_attempts = 0
        hls_attempts = 0
        stream_reconnects = 0
        source_hls: HlsInput | None = None
        primed_hls: AsyncGenerator[bytes, None] | None = None
        hls_prefix: list[bytes] = []
        input_format = "flv"
        source_locked = False
        deferred_limit: Limited | None = None

        async def record_limit(exc: Limited) -> None:
            nonlocal deferred_limit
            if deferred_limit is not None:
                return
            if self.report_limit is not None:
                try:
                    await self.report_limit(a, exc.delay)
                    return
                except (SQLAlchemyError, TimeoutError, ConnectionError) as failure:
                    log.warning("限频登记未确认 reason=%s", type(failure).__name__)
            # 登记未确认时，本运行不得再外发。仍让已接收的媒体正常封存，
            # 随后把限频交还给轮询器，沿用未配置回调时的处理方式。
            deferred_limit = exc

        async def before_request() -> None:
            if deferred_limit is not None:
                raise deferred_limit
            # 限频前取得的 LIVE 不能再放行新请求。沿用可恢复的失新分类，
            # 避免当成新收到的 429 再次写回期限或取消原流的续录资格。
            if await self._cooling_down():
                raise PreflightBlocked("STATUS_STALE")

        async def guard() -> None:
            record = await _require_current(self.sessions, previous)
            if continuous and not await self._live(binding):
                raise PreflightBlocked("STATUS_UNAVAILABLE")
            await _target(self.db, ticket, previous, final=True, feeding=True)
            if not self.sessions.current(lease, record):
                raise PreflightBlocked("LEASE_STALE")

        async def ongoing(*, draining: bool = True, reverify: bool = False) -> None:
            nonlocal lease, previous, status_grace_until
            # 仅续期同一份授权，重新扫码或更换账号均终止。
            was_grace = lease.grace
            current = await self.sessions.maintain_recording(self.platform, lease)
            if current.credential_id != lease.credential_id or current.digest != lease.digest:
                raise PreflightBlocked("TARGET_CHANGED")
            now = datetime.now(UTC)
            if current.grace and not was_grace:
                status_grace_until = now + timedelta(
                    seconds=RECORDING_GRACE_SECONDS + STATUS_REFRESH_AFTER_GRACE_SECONDS
                )
            lease = current
            previous = replace(previous, lease=current)
            try:
                await _target(self.db, ticket, previous, feeding=True)
            except ManualStop:
                raise
            except PreflightBlocked:
                # 这里是现有媒体连接的实时身份门禁，无启动前的非阻塞行锁。
                # 真实目标变化不能当作临时取流失败进入同进程无限重连。
                raise PreflightBlocked("TARGET_CHANGED") from None
            async with self.db.session() as db:
                cursor = await db.scalar(
                    select(MonitorCursor).where(
                        MonitorCursor.account_id == a.id, MonitorCursor.kind == "live"
                    )
                )
                if (
                    not cursor
                    or cursor.cursor_data.get("session_id") != str(session_id)
                    or (
                        cursor.state == "LIVE"
                        and cursor.cursor_data.get("provider_room_id") != self.provider_room_id
                    )
                    or cursor.cursor_data.get("revision") != binding.revision
                    or cursor.cursor_data.get("reason") in ("AUTH", "BINDING", "VERIFY", "PAUSED")
                ):
                    raise PreflightBlocked("TARGET_CHANGED")
                if cursor.state == "OFFLINE":
                    since = cursor.cursor_data.get("offline_since")
                    # 当前已授权连接仍交付完整标签时，允许自然排空；禁止从已
                    # 离线房间重新连接，持续离线两分钟也必须结束当前连接。
                    if (
                        not draining
                        or not isinstance(since, str)
                        or now - datetime.fromisoformat(since) >= timedelta(seconds=120)
                    ):
                        raise PreflightBlocked("OFFLINE")
                if not draining and cursor.cursor_data.get("reason") == "LIMITED":
                    # 本账号尚无新鲜观测，期限届满后也不能直接消费旧候选。
                    raise PreflightBlocked("STATUS_STALE")
                fresh = status_fresh(cursor.last_success_at, now, status_grace_until)
                if not current.grace and cursor.state == "LIVE" and fresh:
                    status_grace_until = None
                if not fresh and not draining and not reverify:
                    raise PreflightBlocked("STATUS_STALE")

        async def refresh_guard() -> None:
            # 已知同场的官方房间复核可以自行取得新鲜 LIVE 证据；授权、账号、
            # 场次、代次及明确离线门禁仍执行，不能用旧缓存重连。
            await ongoing(draining=False, reverify=True)

        async def routes(
            check: FeedGuard = guard, *, hls_only: bool = False, prefetch: bool = False
        ) -> AsyncGenerator[tuple[str, str], None]:
            nonlocal bili_hint_used, douyin_hint_used
            now = datetime.now(UTC)
            discouraged = {
                host for host, failed in failed_hosts.items() if now - failed < FAILURE_TTL
            }
            if source_locked and connected_host is not None:
                discouraged.add(connected_host)

            async def request_guard() -> None:
                await check()
                await before_request()

            async def fetch(read: PlayReader) -> dict[str, object]:
                async def refresh(state: bytes) -> dict[str, object]:
                    return await read(room, state)

                return await self.sessions.request(
                    self.platform, lease, refresh, guard=request_guard
                )

            if self.platform == "douyin":
                enter_key = (
                    "douyin_alternate_enter_failure"
                    if prefetch or hls_only
                    else "douyin_enter_failure"
                )
                assert self.provider_room_id
                request: asyncio.Task[dict[str, object]] | None = None
                preferred_host = (
                    self.preferred_host if connect_round == 0 and not hls_only else None
                )

                alternate_consumed = False
                try:
                    fallback_hls: list[str] = []
                    selection_attempt = (
                        0
                        if self.hls_previous and connect_round == 0
                        else self.restarts + connect_round
                    )
                    # 监控确认 LIVE 后，reflow 可能先携带完整房间与媒体轨道。
                    # 这里只接受同一主播、场次、长期房间和访问门禁全部通过的结果；
                    # 明确的未就绪或无可用候选仍回退 web/enter。
                    use_hint = (
                        self.media_hint is not None and not source_locked and not douyin_hint_used
                    )
                    primary_attempted = False
                    if use_hint or self.douyin_reflow is not None:
                        try:
                            if use_hint:
                                assert self.media_hint is not None
                                kind, media_payload = self.media_hint
                                douyin_hint_used = True
                            else:
                                kind, media_payload = "reflow", None
                            if media_payload is None:
                                reflow = self.douyin_reflow
                                assert reflow is not None
                                media_payload = await self.sessions.request(
                                    self.platform,
                                    lease,
                                    lambda state: reflow(
                                        self.provider_room_id or "", a.external_uid, state
                                    ),
                                    guard=request_guard,
                                )
                            await check()
                            candidate_payload = (
                                media_payload
                                if kind == "enter"
                                else douyin_reflow_as_enter(
                                    media_payload, a.external_uid, self.provider_room_id, room
                                )
                            )
                            media_urls = douyin_flvs(
                                candidate_payload,
                                a.external_uid,
                                self.provider_room_id,
                                room,
                                attempt=selection_attempt,
                                preferred_host=preferred_host,
                                discouraged_hosts=discouraged,
                                automatic=self.auto_identity is not None,
                                include_hls=self.auto_identity is not None,
                            )
                        except PreflightBlocked as exc:
                            category = str(exc)
                            await store.update(ticket, {"douyin_reflow_failure": category})
                            if category not in {
                                "REFLOW_UNAVAILABLE",
                                "REFLOW_NOT_LIVE",
                                "REFLOW_STREAM_MISSING",
                                "ENTER_STREAM_MISSING",
                                "ENTER_HEVC_ONLY",
                                "FLV_UNAVAILABLE",
                            }:
                                raise
                        except PollTemporary as exc:
                            await store.update(ticket, {"douyin_reflow_failure": exc.reason})
                        else:
                            for url in media_urls:
                                if (
                                    self.auto_identity is not None
                                    and not hls_only
                                    and urlsplit(url).path.endswith(".m3u8")
                                ):
                                    fallback_hls.append(url)
                                    continue
                                primary_attempted = True
                                yield "DOUYIN", url
                                # 第一条候选已失败，才并行获取新鲜官方响应。其余候选
                                # 仍逐条打开媒体，保持单上游。成功时关闭生成器并取消备用查询。
                                if (
                                    request is None
                                    and self.auto_identity is not None
                                    and not source_locked
                                    and not hls_only
                                ):
                                    request = asyncio.create_task(fetch(self.read))
                            if self.auto_identity is None:
                                return
                            # 已核验的 FLV 候选全部失败，先尝试新鲜官方 enter 的
                            # FLV 线路；主响应的 HLS 暂存为真正的备用协议。
                    # 页面加载可能跨过一次录制租约。等待时只复核和续租，不发布媒体进度。
                    if request is None:
                        request = asyncio.create_task(fetch(self.read))
                    alternate_consumed = True
                    try:
                        while not request.done():
                            done, _ = await asyncio.wait({request}, timeout=8)
                            if not done:
                                await check()
                                await store.update(ticket, {})
                        payload = await request
                    except (EnterUnavailable, PollTemporary) as exc:
                        transient = exc.reason in ENTER_RECOVERABLE | POLL_TEMPORARY_REASONS
                        if transient and (primary_attempted or fallback_hls):
                            await store.update(
                                ticket, {"douyin_alternate_enter_failure": exc.reason}
                            )
                            for url in fallback_hls:
                                yield "DOUYIN", url
                            return
                        await store.update(ticket, {enter_key: exc.reason})
                        raise PreflightBlocked(exc.reason) from None
                    await check()
                    try:
                        urls = douyin_flvs(
                            payload,
                            a.external_uid,
                            self.provider_room_id,
                            room,
                            attempt=selection_attempt,
                            preferred_host=preferred_host,
                            discouraged_hosts=discouraged,
                            automatic=self.auto_identity is not None,
                            include_hls=self.auto_identity is not None,
                        )
                    except PreflightBlocked as exc:
                        # 解析器仅抛出固定分类。身份、权限和格式错误均不进入临时故障白名单。
                        if (primary_attempted or fallback_hls) and str(exc) in ENTER_RECOVERABLE | {
                            "ENTER_HEVC_ONLY",
                            "FLV_UNAVAILABLE",
                        }:
                            await store.update(ticket, {"douyin_alternate_enter_failure": str(exc)})
                            for url in fallback_hls:
                                yield "DOUYIN", url
                            return
                        await store.update(ticket, {enter_key: str(exc)})
                        raise
                    # 每个地址都来自当前官方授权响应并通过同一主机/编码/期限校验。
                    # 单条线路在出口跳转处被拒时，可以尝试下一候选，但绝不复用被拒地址。
                    for url in dict.fromkeys([*urls, *fallback_hls]):
                        yield "DOUYIN", url
                    return
                finally:
                    if request is not None:
                        # 已经得到的备用响应仍要通过严格门禁。若另一候选成功后
                        # 提前结束枚举，不能忽略已经收到的权限、身份或场次拒绝。
                        if request.done() and not request.cancelled() and not alternate_consumed:
                            try:
                                payload = request.result()
                                await check()
                                douyin_flvs(
                                    payload,
                                    a.external_uid,
                                    self.provider_room_id,
                                    room,
                                    attempt=selection_attempt,
                                    preferred_host=preferred_host,
                                    discouraged_hosts=discouraged,
                                    automatic=True,
                                    include_hls=True,
                                )
                            except (EnterUnavailable, PollTemporary, PreflightBlocked) as exc:
                                category = str(exc)
                                if category not in ENTER_RECOVERABLE | POLL_TEMPORARY_REASONS | {
                                    "ENTER_HEVC_ONLY",
                                    "FLV_UNAVAILABLE",
                                }:
                                    await store.update(ticket, {"douyin_enter_failure": category})
                                    raise PreflightBlocked(category) from None
                                await store.update(
                                    ticket, {"douyin_alternate_enter_failure": category}
                                )
                        else:
                            if not request.done():
                                request.cancel()
                            await asyncio.gather(request, return_exceptions=True)
            try:
                use_hint = bool(
                    self.media_hint is not None
                    and self.media_hint[0] == "bili_play_info"
                    and not bili_hint_used
                )
                if use_hint:
                    assert self.media_hint is not None
                    payload = self.media_hint[1]
                    bili_hint_used = True
                else:
                    payload = await fetch(self.read)

                async def alternate() -> dict[str, object]:
                    assert self.backup
                    return await fetch(self.backup)

                async for item in bili_routes(
                    payload,
                    a.external_uid,
                    room,
                    automatic=self.auto_identity is not None,
                    backup=alternate if self.backup else None,
                    prefer_hls=hls_only,
                    prefer_backup=self.preferred_source == "PLAY_URL" and connect_round == 0,
                    preferred_host=self.preferred_host if connect_round == 0 else None,
                    discouraged_hosts=discouraged,
                ):
                    yield item
            except PollTemporary as exc:
                # 与抖音共用固定临时分类：监控恢复节奏、预检热重试和同进程换线
                # 都只把已识别的网络/服务故障视为可重试，不扩大授权或权限边界。
                await store.update(
                    ticket,
                    {"alternate_media_failure": exc.reason}
                    if prefetch or hls_only
                    else {"media_failure": "NETWORK", "media_failure_detail": exc.reason},
                )
                raise PreflightBlocked("NETWORK") from None

        async def discard_source() -> None:
            nonlocal writer
            if writer is None:
                return
            # 私有出口在收到客户端 EOF 后取消旧请求，并在释放 busy 槽位后关闭
            # 响应端。等待该 EOF 作为交接确认，避免固定 sleep 或抢占仍在用的槽位。
            if not reader.at_eof() and writer.can_write_eof():
                with contextlib.suppress(OSError, RuntimeError, TimeoutError):
                    writer.write_eof()
                    async with asyncio.timeout(0.25):
                        while await reader.read(65536):
                            pass
            writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                async with asyncio.timeout(2):
                    await writer.wait_closed()
            writer = None

        prefetched_routes: AsyncGenerator[tuple[str, str], None] | None = None
        prefetched_first: asyncio.Task[tuple[str, str]] | None = None
        reporting_prefetch_limit = False
        prepared_at: datetime | None = None
        last_prefetch: float | None = None
        prefetch_attempts = 0

        def warn_source() -> None:
            nonlocal prefetched_routes, prefetched_first, last_prefetch, prefetch_attempts
            now = asyncio.get_running_loop().time()
            if (
                deferred_limit is not None
                or prefetched_first is not None
                or (last_prefetch is not None and now - last_prefetch < 5)
            ):
                return
            last_prefetch = now
            prefetch_attempts += 1
            candidates = routes(refresh_guard, prefetch=True)
            prefetched_routes = candidates

            async def first_candidate() -> tuple[str, str]:
                nonlocal prepared_at, reporting_prefetch_limit
                try:
                    async for candidate in candidates:
                        if candidate[1] in rejected_urls:
                            continue
                        expiry = _expiry(candidate[1])
                        if expiry is None or expiry > datetime.now(UTC):
                            prepared_at = datetime.now(UTC)
                            return candidate
                except Limited as exc:
                    # 预取被限频只放弃本次候选，原连接仍须接收完整媒体。
                    reporting_prefetch_limit = True
                    try:
                        await record_limit(exc)
                    finally:
                        reporting_prefetch_limit = False
                    raise PreflightBlocked("STATUS_STALE") from None
                raise StopAsyncIteration

            # 只预取并核验官方候选，当前媒体连接继续读取，绝不并行连接 CDN。
            prefetched_first = asyncio.create_task(first_candidate())

        async def cancel_prefetch(*, check_terminal: bool = False) -> tuple[str, str] | None:
            nonlocal prefetched_first, prefetched_routes
            first, candidates = prefetched_first, prefetched_routes
            prefetched_first = prefetched_routes = None
            if first is None or candidates is None:
                return None
            # 原流此时恰好恢复也要等已收到的限频写回，不能取消落库。
            if not first.done() and not reporting_prefetch_limit:
                first.cancel()
            result = (await asyncio.gather(first, return_exceptions=True))[0]
            await candidates.aclose()
            if isinstance(result, tuple):
                return result
            if check_terminal and isinstance(result, Exception):
                if isinstance(
                    result, (PollTemporary, TimeoutError, ConnectionError, StopAsyncIteration)
                ):
                    return None
                if isinstance(result, EnterUnavailable) and result.reason in ENTER_RECOVERABLE:
                    return None
                if isinstance(result, SessionBlocked) and str(result) in ("STALE", "UNKNOWN"):
                    # 预取与在录续租可以交叠；旧流恢复后仍由 ongoing 核验当前租约。
                    return None
                if isinstance(result, PreflightBlocked) and str(result) in (
                    TEMPORARY_ROUTE_FAILURES | {"ROOM_UNAVAILABLE", "OFFLINE"}
                ):
                    # 现有媒体恢复时仍允许自然排空，不能用短暂取流异常作下播证据。
                    return None
                raise result
            return None

        def prepared_flv(candidate: tuple[str, str] | None, margin: int = 0) -> FlvHandoff | None:
            if not candidate or not self.auto_identity or prepared_at is None:
                return None
            source, url = candidate
            if url in rejected_urls or urlsplit(url).path.endswith(".m3u8"):
                return None
            ready = FlvHandoff(ticket.run_id, self.auto_identity, prepared_at, source, url)
            until = datetime.now(UTC) + timedelta(seconds=margin)
            return ready if ready.current(ticket.run_id, self.auto_identity, until) else None

        def standby_ready() -> bool:
            first = prefetched_first
            if not first or not first.done() or first.cancelled() or first.exception() is not None:
                return False
            # 预留下一次同场复核与交接时间。真正消费仍重新检查授权及有效性。
            return prepared_flv(first.result(), margin=3) is not None

        async def recovered_source() -> None:
            await cancel_prefetch(check_terminal=True)

        async def prime_hls(candidate: HlsInput, fmt: str) -> None:
            # 清单与 fMP4 初始化块均不能证明已取到媒体。首片前失败必须保留
            # PRECHECK 续录资格，避免空原件被当成录制处理故障而终止整场。
            nonlocal primed_hls

            async def first_guard() -> None:
                if source_locked:
                    await ongoing()
                else:
                    await guard()

            stream = candidate.chunks(first_guard)

            async def first_media() -> list[bytes]:
                return [await anext(stream) for _ in range(2 if fmt == "mp4" else 1)]

            task = asyncio.create_task(first_media())
            try:
                while not task.done():
                    done, _ = await asyncio.wait({task}, timeout=8)
                    if not done:
                        await guard()
                        await store.update(ticket, {})
                hls_prefix.extend(await task)
                primed_hls = stream
            except StopAsyncIteration:
                raise HlsNetworkFailure("NO_NEW_MEDIA") from None
            finally:
                if primed_hls is not stream:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    await stream.aclose()

        async def hls_pieces(
            current: HlsInput, prior: HlsInput | None
        ) -> AsyncGenerator[bytes, None]:
            # 只预取元数据。到达的新分片优先写盘，旧媒体出口完全释放后才交接。
            nonlocal primed_hls
            current.standby_ready = standby_ready
            current.warn = warn_source
            current.recovered = recovered_source
            try:
                stream, primed_hls = primed_hls or current.chunks(ongoing, prior=prior), None
                async with contextlib.aclosing(stream):
                    while hls_prefix:
                        yield hls_prefix.pop(0)
                    async for piece in stream:
                        yield piece
            except (TimeoutError, ConnectionError):
                prepared = await cancel_prefetch(check_terminal=True)
                self.handoff = prepared_flv(prepared, margin=3)
                raise
            finally:
                await cancel_prefetch(check_terminal=True)

        rejected_urls: set[str] = set()

        def mark_failed(host_key: str) -> dict[str, str]:
            now = datetime.now(UTC)
            expired = [host for host, failed in failed_hosts.items() if now - failed >= FAILURE_TTL]
            for host in expired:
                failed_hosts.pop(host)
            failed_hosts[host_key] = now
            return {host: failed.isoformat() for host, failed in failed_hosts.items()}

        async def candidate_failed(source: str, protocol: str, reason: str, url: str) -> None:
            key = f"{source}:{protocol}:{reason}"
            candidate_failures[key] = candidate_failures.get(key, 0) + 1
            host_key = route_host_key(url)
            await store.update(
                ticket,
                {
                    "candidate_failures": dict(candidate_failures),
                    "route_failed_at": mark_failed(host_key),
                    "last_candidate_failure": key,
                    "last_failed_route_key": host_key,
                    "last_candidate_elapsed_ms": round(
                        (asyncio.get_running_loop().time() - candidate_started) * 1000
                    ),
                },
            )

        async def connected(source: str, url: str, protocol: str) -> None:
            nonlocal connected_host, connected_source
            connected_source = source
            connected_host = route_host_key(url)
            failed_hosts.pop(connected_host, None)
            await store.update(
                ticket,
                {
                    "input_protocol": protocol,
                    "connected_media_source": source,
                    "connected_route_key": connected_host,
                    "route_failed_at": {
                        key: value.isoformat() for key, value in failed_hosts.items()
                    },
                    "media_opened_at": datetime.now(UTC).isoformat(),
                },
            )

        async def open_source(*, prefer_cache: bool, fast: bool = False) -> None:
            """打开一条已核验媒体线路；同进程重连先复用本次已发布的候选。"""
            nonlocal \
                reader, \
                writer, \
                route_cache, \
                connect_round, \
                media_connections, \
                flv_attempts, \
                hls_attempts, \
                candidate_started, \
                source_hls, \
                input_format
            connect_round += 1
            # 失新之后的官方取流参数必须重新核验。仅新鲜取流响应可在监控
            # 暂时 UNKNOWN 时辅助确认同场；明确 OFFLINE/目标变化仍禁止连接。
            check = refresh_guard if source_locked and not prefer_cache else guard
            # 自动录制只把当前已读取的官方响应候选保存在内存。首连成功即开始
            # 录制，不为了预热未来线路而额外调用备用接口；同进程断线先复用本次
            # 已确认线路，临时失败才继续读取候选项，缓存不可用再重新查询授权。
            # 被明确拒绝的 URL 立即失效，绝不在后续轮次复用。
            switch_bili = self.platform == "bilibili" and self.auto_identity is not None
            retry_douyin = self.platform == "douyin" and self.auto_identity is not None
            failure = "FLV_UNAVAILABLE"
            passes = 2 if prefer_cache and route_cache else 1
            tried_urls: set[str] = set()

            async def cached_items(
                values: list[tuple[str, str]],
            ) -> AsyncGenerator[tuple[str, str], None]:
                for item in values:
                    yield item

            async def fresh_items() -> AsyncGenerator[tuple[str, str], None]:
                nonlocal route_cache, prefetched_first, prefetched_routes
                route_cache = []
                # 只有结束后新一次 LIVE 校验通过的同一授权/场次，才可消费预警
                # 取得的候选。新鲜监控自带取流信息时先解析并核验该响应。
                standby, self.standby = self.standby, None

                def take_standby() -> tuple[str, str] | None:
                    nonlocal standby
                    ready, standby = standby, None
                    if (
                        not ready
                        or not self.resume
                        or not self.auto_identity
                        or not ready.current(
                            self.resume.prior_id, self.auto_identity, datetime.now(UTC)
                        )
                        or ready.url in tried_urls
                        or ready.url in rejected_urls
                    ):
                        return None
                    return ready.source, ready.url

                if self.media_hint is None and (ready := take_standby()):
                    route_cache.append(ready)
                    yield ready
                # 每次新连接重新从官方 FLV 候选开始，旧运行的 HLS 意图仅作证据。
                first, prepared = prefetched_first, prefetched_routes
                prefetched_first = prefetched_routes = None
                async with contextlib.aclosing(prepared or routes(check)) as candidates:
                    if first is not None:
                        try:
                            item = await first
                        except StopAsyncIteration:
                            return
                        except SessionBlocked as exc:
                            if str(exc) == "STALE":
                                raise PreflightBlocked("LEASE_STALE") from None
                            raise
                        route_cache.append(item)
                        yield item
                    async for item in candidates:
                        assert route_cache is not None
                        if urlsplit(item[1]).path.endswith(".m3u8") and (ready := take_standby()):
                            route_cache.append(ready)
                            yield ready
                        route_cache.append(item)
                        yield item
                        # 新提示的首个 FLV 未连接时，优先消费已校验的不同备用线路。
                        if ready := take_standby():
                            route_cache.append(ready)
                            yield ready
                    if ready := take_standby():
                        route_cache.append(ready)
                        yield ready

            for pass_no in range(passes):
                if pass_no == 0 and prefer_cache and route_cache:
                    cached = [
                        *route_cache[stream_reconnects + 1 :],
                        *route_cache[: stream_reconnects + 1],
                    ]
                    items = cached_items(cached)
                else:
                    items = fresh_items()

                async with contextlib.aclosing(items):
                    async for source, url in items:
                        if url in rejected_urls or url in tried_urls:
                            continue
                        expiry = _expiry(url)
                        if expiry is not None and expiry <= datetime.now(UTC):
                            continue
                        tried_urls.add(url)
                        await check()
                        await before_request()
                        candidate_started = asyncio.get_running_loop().time()
                        media_connections += 1
                        is_hls = urlsplit(url).path.endswith(".m3u8")
                        if is_hls:
                            hls_attempts += 1
                        else:
                            flv_attempts += 1
                        await store.update(
                            ticket,
                            {
                                "media_requested": True,
                                "media_source": source,
                                "media_attempts": media_connections,
                                "flv_attempts": flv_attempts,
                                "hls_attempts": hls_attempts,
                            },
                        )
                        await check()
                        if is_hls:
                            if source_locked:
                                # FLV 与 HLS 的输入封装不能拼进同一个 FFmpeg 管道。
                                # 交给同场新运行重新核验官方响应及 HLS 清单。
                                await store.update(ticket, {"next_input_protocol": "HLS"})
                                raise PreflightBlocked("SWITCH_HLS")

                            async def fetch_hls_resource(
                                address: str, *, short_segment: bool = False
                            ) -> tuple[str, bytes]:
                                if source_locked:
                                    await ongoing()
                                else:
                                    await check()
                                await before_request()
                                return await fetch_resource(
                                    self.socket,
                                    self.scope,
                                    room,
                                    address,
                                    self.platform,
                                    short_segment=short_segment,
                                )

                            candidate = HlsInput(
                                url,
                                self.platform,
                                fetch_hls_resource,
                                self.hls_previous,
                                short_fetch=partial(fetch_hls_resource, short_segment=True),
                            )
                            try:
                                fmt = await candidate.probe()
                                await store.update(ticket, {})
                                await prime_hls(candidate, fmt)
                            except PreflightBlocked as exc:
                                if str(exc) == "ACCESS_UNAVAILABLE":
                                    raise MediaPermissionDenied("PERMISSION_DENIED") from None
                                if str(exc) != "HLS_REFERENCE_REJECTED":
                                    raise
                                failure = "HLS_REFERENCE_REJECTED"
                                await candidate_failed(source, "HLS", failure, url)
                                continue
                            except (ConnectionError, TimeoutError, ValueError) as exc:
                                failure = "NETWORK"
                                if candidate.initial:
                                    await store.update(ticket, candidate.diagnostics())
                                else:
                                    # 保留固定分类，不持久化地址、清单正文或原始异常文本。
                                    await store.update(
                                        ticket, {"hls_playlist_failure": _playlist_failure(exc)}
                                    )
                                detail = (
                                    "FIRST_SEGMENT_STALLED"
                                    if isinstance(exc, MediaStalled)
                                    else "FIRST_SEGMENT_FAILED"
                                    if candidate.initial
                                    else "PLAYLIST_FAILED"
                                )
                                await candidate_failed(source, "HLS", detail, url)
                                continue
                            await check()
                            source_hls, input_format = candidate, fmt
                            await connected(source, url, "HLS")
                            return
                        await before_request()
                        try:
                            async with asyncio.timeout(FAST_CONNECT_SECONDS if fast else 22):
                                reader, writer = await asyncio.open_unix_connection(
                                    self.socket, limit=2 * 1024**2
                                )
                                writer.write(f"{self.scope} {room} {url}\n".encode())
                                await writer.drain()
                                status = await reader.readexactly(4)
                        except (
                            asyncio.IncompleteReadError,
                            ConnectionError,
                            TimeoutError,
                            FileNotFoundError,
                        ) as exc:
                            failure = "NETWORK"
                            detail = "IPC_UNAVAILABLE"
                            if isinstance(exc, asyncio.IncompleteReadError):
                                detail = "IPC_EOF"
                            elif isinstance(exc, TimeoutError):
                                detail = "IPC_TIMEOUT"
                            await candidate_failed(source, "FLV", detail, url)
                            await discard_source()
                            if switch_bili or retry_douyin:
                                continue
                            raise
                        if status == MEDIA_DENIED:
                            await discard_source()
                            raise MediaPermissionDenied("PERMISSION_DENIED")
                        if status == MEDIA_LIMITED:
                            await discard_source()
                            await store.update(ticket, {"media_failure": "LIMITED"})
                            raise Limited()
                        if status == MEDIA_REDIRECT_REJECTED:
                            failure = "REDIRECT_REJECTED"
                            await candidate_failed(source, "FLV", failure, url)
                            rejected_urls.add(url)
                            await discard_source()
                            # 自动录制丢弃被拒线路后继续尝试本轮其他已核验候选；
                            # 被拒 URL 永不复用，全部拒绝时仍按原规则停止并等待复核。
                            if switch_bili or retry_douyin:
                                continue
                            break
                        if status in (MEDIA_TEMPORARY, MEDIA_NOT_FOUND):
                            failure = "NETWORK" if status == MEDIA_TEMPORARY else "NOT_FOUND"
                            detail = (
                                await read_failure_detail(reader)
                                if status == MEDIA_TEMPORARY
                                else failure
                            )
                            await candidate_failed(source, "FLV", detail, url)
                            await discard_source()
                            if switch_bili or retry_douyin:
                                continue
                            break
                        if status != MEDIA_OK:
                            await discard_source()
                            raise PreflightBlocked("FLV_HEADER")
                        await store.update(ticket, {})
                        if not await _douyin_header(reader, FAST_HEADER_SECONDS if fast else 8):
                            failure = "HEADER_INTERRUPTED"
                            await candidate_failed(source, "FLV", failure, url)
                            await discard_source()
                            if switch_bili or retry_douyin:
                                continue
                            break
                        await check()
                        await connected(source, url, "FLV")
                        return
            # 细分原因只用于固定诊断，不存放或输出播放地址。
            category = "NETWORK" if failure in ("NOT_FOUND", "HEADER_INTERRUPTED") else failure
            await store.update(ticket, {"media_failure": category, "media_failure_detail": failure})
            raise PreflightBlocked(failure)

        async def prepare(active: Ticket) -> FeedGuard:
            nonlocal ticket, attempted_ticket, source_locked, primed_hls, source_hls
            nonlocal \
                reader, \
                writer, \
                connected_host, \
                connected_source, \
                transferred, \
                media_connections, \
                flv_attempts
            ticket = active
            attempted_ticket = active
            await store.update(ticket, {"reconnect_attempt": self.restarts})
            transfer = self.incoming
            if transfer and self.resume and self.auto_identity:
                await guard()
                await before_request()
                if transfer.claim(session_id, self.resume.prior_id, self.auto_identity):
                    reader, writer = transfer.reader, transfer.writer
                    transferred = transfer.prefix
                    connected_host, connected_source = transfer.host, transfer.source
                    media_connections = flv_attempts = 1
                    source_locked = True
                    await store.update(
                        ticket,
                        {
                            "input_protocol": "FLV",
                            "media_requested": True,
                            "connected_route_key": connected_host,
                            "connected_media_source": connected_source,
                            "media_source": connected_source,
                            "reused_connection": True,
                            "media_attempts": 1,
                            "flv_attempts": 1,
                            "media_opened_at": datetime.now(UTC).isoformat(),
                        },
                    )
                    return guard
            # 预检失败时仍处于同一已发现直播的启动阶段。参考持续尝试策略，
            # 对无终止结论的连接、租约和线路瞬时失败在本轮内快速复验，避免
            # 让一次短抖动先落成 FAILED，再靠新代重建而扩大首录空档。
            for retry in range(3):
                fast_resume = self.auto_identity is not None and self.hls_previous is not None
                try:
                    await open_source(
                        prefer_cache=False, fast=retry == 0 and self.auto_identity is not None
                    )
                    source_locked = True
                    if retry:
                        await store.update(
                            ticket,
                            {"precheck_retry_count": retry, "precheck_recovered": True},
                        )
                    return guard
                except PreflightBlocked as exc:
                    if primed_hls is not None:
                        await primed_hls.aclose()
                        primed_hls = source_hls = None
                        hls_prefix.clear()
                    # 两平台常态自动录制持有监控刚核验的响应时，对固定网络/
                    # 首包瞬时失败在同一运行内快速复验；限流、授权、目标、
                    # 试录、手停和永久格式错误仍停止。
                    temporary = (
                        ENTER_RECOVERABLE
                        | POLL_TEMPORARY_REASONS
                        | {
                            "NETWORK",
                            "HEADER_INTERRUPTED",
                            "NOT_FOUND",
                        }
                    )
                    transient_start = (self.media_hint is not None or fast_resume) and str(
                        exc
                    ) in temporary
                    if str(exc) in TRANSIENT_PREFLIGHT_STATUS:
                        await store.update(ticket, {"precheck_transient": str(exc)})
                    elif str(exc) not in temporary | TRANSIENT_CAPTURE_CODES:
                        await store.update(ticket, {"precheck_terminal": str(exc)})
                    if not transient_start or retry == 2:
                        raise
                    await store.update(
                        ticket,
                        {
                            "precheck_retry_count": retry + 1,
                            "precheck_retry_reason": str(exc),
                        },
                    )
                    await asyncio.sleep(0.25 if retry == 0 else 0.5)
                except (Limited, VerificationStopped):
                    await store.update(ticket, {"precheck_terminal": "ACCESS_OR_RATE_LIMIT"})
                    raise
            raise AssertionError("precheck retry loop exhausted")

        def reconnectable(exc: BaseException) -> bool:
            if isinstance(exc, (asyncio.IncompleteReadError, ConnectionError, TimeoutError)):
                return True
            if isinstance(exc, SessionBlocked) and str(exc) == "UNKNOWN":
                # 在录宽限由 ongoing() 续租；只有宽限已经耗尽后才允许结束当前运行。
                return status_grace_until is not None and datetime.now(UTC) < status_grace_until
            return isinstance(exc, PreflightBlocked) and str(exc) in TEMPORARY_ROUTE_FAILURES

        async def chunks() -> AsyncIterator[bytes]:
            max_stream_gap = 0
            nonlocal \
                disconnected, \
                stream_reconnects, \
                writer, \
                source_hls, \
                media_connections, \
                longest_wait
            if source_hls is not None:
                prior = None
                auth_detail: dict[str, str] = {}
                for attempt in range(3):
                    reason, retryable = "STREAM_ENDED", True
                    try:
                        async with contextlib.aclosing(hls_pieces(source_hls, prior)) as pieces:
                            async for piece in pieces:
                                yield piece
                        break
                    except ManualStop:
                        return
                    except Limited as exc:
                        await record_limit(exc)
                        reason, retryable = "LIMITED", False
                        break
                    except (ConnectionError, TimeoutError, SessionBlocked, PreflightBlocked) as exc:
                        reason, retryable = stop_reason(exc)
                        auth_detail = auth_stop_detail(exc)
                        await store.update(
                            ticket,
                            {
                                "hls_failure": str(exc)
                                if isinstance(exc, HlsNetworkFailure)
                                else type(exc).__name__,
                                **(
                                    {
                                        "media_stall_at": datetime.now(UTC).isoformat(),
                                        "media_prefetch_attempts": prefetch_attempts,
                                        "flv_standby_ready": self.handoff is not None,
                                        "route_failed_at": mark_failed(
                                            route_host_key(source_hls.url)
                                        ),
                                        **source_hls.diagnostics(),
                                    }
                                    if isinstance(exc, MediaStalled)
                                    else {}
                                ),
                            },
                        )
                        if isinstance(exc, MediaStalled) or (
                            retryable
                            and self.handoff is not None
                            and isinstance(exc, (TimeoutError, ConnectionError))
                            and source_hls.diagnostics().get("hls_stall_phase") == "PLAYLIST"
                        ):
                            # 完整分片已经失新，尽快封存当前输入并优先探测新 FLV。
                            # 清单已耗尽本地重试且预警拿到 FLV 时也直接交接。
                            # 已知序号的分片仍先在原时限内刷新签名，抢救同一片。
                            break
                    except ValueError:
                        # 清单跳变或坏片必须独立封存已取得媒体，再从新鲜官方候选续录。
                        await store.update(ticket, {"hls_failure": "TIMELINE_OR_FORMAT"})
                        break
                    if not retryable or attempt == 2:
                        break
                    # 刷新已授权的官方媒体地址，不重复使用监控缓存或已过期签名。
                    # 同一媒体清单、序号和初始化配置全部匹配才可在同一进程续接。
                    candidate = None
                    try:
                        await refresh_guard()
                        async with asyncio.timeout_at(source_hls.refresh_deadline()):
                            async for source, url in routes(refresh_guard, hls_only=True):
                                if not urlsplit(url).path.endswith(".m3u8"):
                                    continue
                                media_connections += 1
                                await store.update(
                                    ticket,
                                    {"media_source": source, "media_attempts": media_connections},
                                )
                                opened = HlsInput(
                                    url,
                                    self.platform,
                                    source_hls.fetch,
                                    source_hls.boundary(),
                                    short_fetch=source_hls.short_fetch,
                                )
                                try:
                                    await opened.probe()
                                except (ConnectionError, TimeoutError, ValueError):
                                    continue
                                if opened.continues(source_hls):
                                    candidate = opened
                                    break
                    except ManualStop:
                        return
                    except Limited as exc:
                        await record_limit(exc)
                        reason, retryable = "LIMITED", False
                        break
                    except (PollTemporary, EnterUnavailable):
                        break
                    except (ConnectionError, TimeoutError, SessionBlocked, PreflightBlocked) as exc:
                        # 续录查询若取得明确离线或权限/身份终止结论，保留该业务原因。
                        # 暂时的取流页错误仍保留原网络故障及后续自动重试资格。
                        if not (
                            isinstance(exc, PreflightBlocked)
                            and str(exc) in TEMPORARY_ROUTE_FAILURES
                        ):
                            refresh_reason, refresh_retry = stop_reason(exc)
                            if not refresh_retry:
                                reason, retryable = refresh_reason, False
                                auth_detail = auth_stop_detail(exc)
                        break
                    if candidate is None:
                        break
                    self.handoff = None
                    prior, source_hls = source_hls, candidate
                    stream_reconnects += 1
                    await store.update(ticket, {"stream_reconnect_count": stream_reconnects})
                hls_boundary = source_hls.boundary()
                diagnostics = source_hls.diagnostics()
                disconnected = retryable and reason != "STREAM_ENDED"
                if disconnected:
                    self.disconnected_at = datetime.now(UTC)
                await store.update(
                    ticket,
                    {
                        "stop_reason": reason,
                        **auth_detail,
                        # HLS 只负责本次备用输入。终止后下一次取流重新优先 FLV，
                        # 如 FLV 仍不可用，再尝试带原 HLS 序号证据的备用源。
                        **({"next_input_protocol": "FLV"} if retryable else {}),
                        **(
                            {"disconnected_at": self.disconnected_at.isoformat()}
                            if disconnected and self.disconnected_at
                            else {}
                        ),
                        **({"hls_boundary": hls_boundary} if hls_boundary else {}),
                        **{
                            key: diagnostics[key]
                            for key in (
                                "hls_playlist_retries",
                                "hls_segment_retries",
                                "hls_segment_retry_reason",
                            )
                            if diagnostics.get(key)
                        },
                    },
                )
                return
            # 单场试录与手工指定续录保持原有一次连接语义；常态自动录制才启用
            # 同一 FFmpeg 进程内的自动上游续接。
            if not continuous or self.auto_identity is None:
                try:
                    async with asyncio.timeout(None if continuous else 25):
                        async for piece in flv_chunks(
                            reader, ongoing if continuous else guard, continuous=continuous
                        ):
                            yield piece
                except (
                    asyncio.IncompleteReadError,
                    ConnectionError,
                    TimeoutError,
                    SessionBlocked,
                    PreflightBlocked,
                ) as exc:
                    if not continuous:
                        raise
                    reason, retryable = stop_reason(exc)
                    disconnected = retryable
                    if disconnected:
                        self.disconnected_at = datetime.now(UTC)
                    log.warning(
                        "持续录制中断 reason=%s attempt=%d retry=%s",
                        reason,
                        self.restarts,
                        disconnected,
                    )
                    await store.update(
                        ticket,
                        {
                            "stop_reason": reason,
                            **auth_stop_detail(exc),
                            "disconnected_at": datetime.now(UTC).isoformat(),
                        },
                    )
                    return
                return

            loop = asyncio.get_running_loop()
            continuity = FlvContinuity()
            continuity.begin(resumed=False, now=loop.time())
            first = True
            resume_at = loop.time()
            interrupted_at: float | None = None
            previous_media_at: float | None = None
            stall_count = 0
            reconnect_reason = "STREAM_ENDED"
            stall_check: asyncio.Task[None] | None = None

            async def check_stall(observed_after: datetime) -> None:
                # 复用监控的同场锁、间隔和平台冷却。复核只更新监控证据，
                # 不阻塞候选换线，也不能以查询失败替代下播或中断新媒体。
                assert self.recheck is not None
                try:
                    await self.recheck(a, session_id, observed_after)
                except Exception as exc:
                    log.warning("失新复核未完成 reason=%s", type(exc).__name__)

            try:
                while True:
                    if first:
                        yield HEADER
                        for header_tag in transferred:
                            continuity.accept(header_tag, now=loop.time())
                            yield header_tag
                        first = False
                    else:
                        # 只有 FLV 头或脚本元数据时尚无媒体时间轴，继续使用首连解码配置。
                        gap = continuity.begin(
                            resumed=continuity.max_timestamp is not None, now=resume_at
                        )
                        await store.update(
                            ticket,
                            {
                                "stream_reconnect_count": stream_reconnects,
                                "last_stream_gap_ms": gap,
                                "reconnect_open_ms": round((resume_at - interrupted_at) * 1000)
                                if interrupted_at is not None
                                else None,
                            },
                        )
                    reason = "STREAM_ENDED"
                    auth_detail = {}
                    retryable = True
                    clean_eof_at = None
                    stalled = False
                    receipt = _FlvReceipt(run_id=ticket.run_id)
                    prefix: list[bytes] = []
                    keep_prefix = bool(continuity.resumed and self.defer_archive)
                    waiting_keyframe = bool(transferred and not stream_reconnects)
                    try:
                        async for tag in flv_tags(
                            reader,
                            ongoing,
                            continuous=True,
                            warn=warn_source,
                            recovered=recovered_source,
                            receipt=receipt,
                        ):
                            arrived = (
                                receipt.last_media
                                if receipt.last_media is not None
                                else loop.time()
                            )
                            if waiting_keyframe and media_track(tag) == "video":
                                if tag[11] >> 4 != 1:
                                    continue
                                waiting_keyframe = False
                            if keep_prefix:
                                if (
                                    receipt.first_media_at is not None
                                    or len(prefix) >= 32
                                    or len(tag) + sum(map(len, prefix)) > 1024 * 1024
                                ):
                                    keep_prefix = False
                                    prefix.clear()
                                else:
                                    prefix.append(tag)
                            try:
                                normalized = continuity.accept(tag, now=arrived)
                            except (FlvConfigurationChanged, FlvClockRegression) as exc:
                                # 只接受已经核验过的同配置媒体。变化的连接不能拼入旧流，
                                # 正常结束生成器以便封存旧原件，并等同场新观测后独立开录。
                                disconnected = True
                                self.disconnected_at = datetime.now(UTC)
                                await store.update(
                                    ticket,
                                    {
                                        "source_continuity_failure": str(exc),
                                        (
                                            "source_config_changed_track"
                                            if isinstance(exc, FlvConfigurationChanged)
                                            else "source_clock_regression_track"
                                        ): exc.track,
                                        "stop_reason": reconnect_reason,
                                        "disconnected_at": self.disconnected_at.isoformat(),
                                        "next_input_protocol": "FLV",
                                    },
                                )
                                if (
                                    isinstance(exc, FlvConfigurationChanged)
                                    and keep_prefix
                                    and connected_host
                                    and writer
                                    and self.auto_identity
                                    and not reader.at_eof()
                                ):
                                    self.outgoing = FlvTransfer(
                                        session_id,
                                        ticket.run_id,
                                        self.auto_identity,
                                        reader,
                                        writer,
                                        tuple(prefix),
                                        connected_host,
                                        connected_source,
                                    )
                                    writer = None
                                log.warning("重连配置或时钟异常，切换独立运行 track=%s", exc.track)
                                return
                            except FlvContinuityError as exc:
                                log.warning("媒体上游续接失败 reason=%s", exc)
                                await store.update(ticket, {"source_continuity_failure": str(exc)})
                                raise RecorderProcessFailed(
                                    "FLV 同流续接失败", category="FLV_CONTINUITY"
                                ) from exc
                            if normalized is not None:
                                yield normalized
                                if (
                                    interrupted_at is not None
                                    and receipt.first_media_at is not None
                                ):
                                    if previous_media_at is not None:
                                        max_stream_gap = max(
                                            max_stream_gap,
                                            round((arrived - previous_media_at) * 1000),
                                        )
                                    await store.update(
                                        ticket,
                                        {
                                            "max_stream_input_gap_ms": max_stream_gap,
                                            "last_stream_gap_ms": continuity.inserted_gap_ms,
                                            "stream_first_media_after_reconnect_at": (
                                                receipt.first_media_at.isoformat()
                                            ),
                                            "last_stream_recovery_ms": round(
                                                (arrived - interrupted_at) * 1000
                                            ),
                                            "last_stream_input_gap_ms": round(
                                                (arrived - previous_media_at) * 1000
                                            )
                                            if previous_media_at is not None
                                            else None,
                                        },
                                    )
                                    interrupted_at = previous_media_at = None
                    except ManualStop:
                        return
                    except (
                        asyncio.IncompleteReadError,
                        ConnectionError,
                        TimeoutError,
                        SessionBlocked,
                        PreflightBlocked,
                    ) as exc:
                        longest_wait = max(longest_wait, receipt.local_wait_ms)
                        if interrupted_at is None:
                            interrupted_at = loop.time()
                            previous_media_at = continuity.last_arrival
                        reason, _ = stop_reason(exc)
                        auth_detail = auth_stop_detail(exc)
                        if isinstance(exc, MediaStalled):
                            stalled = True
                            stall_count += 1
                            stalled_at = datetime.now(UTC)
                            if self.recheck is not None and (
                                stall_check is None or stall_check.done()
                            ):
                                stall_check = asyncio.create_task(check_stall(stalled_at))
                            await store.update(
                                ticket,
                                {
                                    "media_stall_count": stall_count,
                                    "local_wait_ms": longest_wait,
                                    "flv_boundary_clock": "media_v2",
                                    "media_stall_at": stalled_at.isoformat(),
                                    "media_prefetch_attempts": prefetch_attempts,
                                },
                            )
                        # 完整标签边界 EOF 也可能是 CDN 换线；优先保持同一运行，
                        # 新连接前由 ongoing/guard 复核同场仍为 LIVE。
                        retryable = reconnectable(exc)
                        if isinstance(exc, FlvBoundaryEOF):
                            clean_eof_at = datetime.now(UTC)
                    if not retryable:
                        disconnected = False
                        await store.update(
                            ticket,
                            {"stop_reason": reason, **auth_detail, "local_wait_ms": longest_wait},
                        )
                        return

                    # 参考 DouyinLiveRecorder 的持续尝试：上游 HTTP 连接结束并不结束
                    # 录制进程。保留当前 FFmpeg 与已写标签，立即用内存候选换线；缓存
                    # 全部失效才重新查询授权，并把整个恢复时间如实写进 FLV 时间戳。
                    log.warning("媒体上游重连 reason=%s count=%d", reason, stream_reconnects + 1)
                    reconnect_reason = reason
                    if connected_host is not None:
                        mark_failed(connected_host)
                    await discard_source()
                    if clean_eof_at is not None:
                        await cancel_prefetch(check_terminal=True)
                        # CDN 正常 EOF 与真实下播具有相同字节边界。不得用 EOF 前的
                        # LIVE 缓存重新打开刚结束的流，等待下一次独立同场观测。
                        deadline = loop.time() + EOF_RECHECK_SECONDS
                        wait_deadline = loop.time() + EOF_RECHECK_WAIT_SECONDS
                        observation = (
                            asyncio.ensure_future(self.recheck(a, session_id, clean_eof_at))
                            if self.recheck is not None
                            else None
                        )
                        try:
                            while True:
                                await ongoing(draining=False)
                                pending_at_read = observation is not None and not observation.done()
                                if await self._live(binding, observed_after=clean_eof_at):
                                    break
                                now = loop.time()
                                recheck_pending = observation is not None and not observation.done()
                                if pending_at_read and not recheck_pending:
                                    # 查询可能读到复核提交前的游标。仅在完成瞬间重读一次，
                                    # 不延长截止时间、不发起新的平台请求。
                                    continue
                                if now >= wait_deadline or (
                                    now >= deadline and not recheck_pending
                                ):
                                    await store.update(ticket, {"stop_reason": "STREAM_ENDED"})
                                    return
                                remaining = (
                                    wait_deadline - now
                                    if recheck_pending and now >= deadline
                                    else deadline - now
                                )
                                await asyncio.sleep(min(0.25, max(0.0, remaining)))
                        except ManualStop:
                            return
                        except (SessionBlocked, PreflightBlocked) as exc:
                            next_reason, _ = stop_reason(exc)
                            await store.update(
                                ticket, {"stop_reason": next_reason, **auth_stop_detail(exc)}
                            )
                            return
                        finally:
                            if observation is not None:
                                if not observation.done():
                                    observation.cancel()
                                outcome = (
                                    await asyncio.gather(observation, return_exceptions=True)
                                )[0]
                                if isinstance(outcome, Exception):
                                    log.warning("主动复核结束 reason=%s", type(outcome).__name__)
                    delay = 0.25
                    fast = True
                    while True:
                        try:
                            fresh = stalled or prefetched_first is not None
                            if fresh:
                                await refresh_guard()
                            else:
                                await ongoing(draining=False)
                            await open_source(prefer_cache=not fresh, fast=fast)
                            stream_reconnects += 1
                            resume_at = loop.time()
                            break
                        except Limited as exc:
                            await record_limit(exc)
                            await store.update(ticket, {"stop_reason": "LIMITED"})
                            return
                        except ManualStop:
                            return
                        except (
                            ConnectionError,
                            TimeoutError,
                            SessionBlocked,
                            PreflightBlocked,
                        ) as exc:
                            next_reason, _ = stop_reason(exc)
                            if not reconnectable(exc):
                                disconnected = False
                                await store.update(
                                    ticket, {"stop_reason": next_reason, **auth_stop_detail(exc)}
                                )
                                return
                            await store.update(
                                ticket,
                                {
                                    "source_reconnect_attempt": stream_reconnects + 1,
                                    "source_reconnect_reason": next_reason,
                                },
                            )
                            await asyncio.sleep(delay)
                            delay = min(2.0, delay * 2)
                            fast = False
            finally:
                if stall_check is not None:
                    stall_check.cancel()
                    await asyncio.gather(stall_check, return_exceptions=True)
                await cancel_prefetch()
                await discard_source()

        store = PgLeaseStore(
            self.db,
            rejected_preflight=self.rejected_preflight,
            reviewed_run=self.reviewed_run,
            continue_from=self.continue_from,
            restart_failed_run=self.restart_failed_run,
            retry_precheck_run=self.retry_precheck_run,
            auto_identity=self.auto_identity,
            resume=self.resume,
            defer_archive=self.defer_archive,
        )
        log = logging.getLogger(__name__)
        try:
            identity = (binding, lease.credential_id, lease.digest)
            if self.continuous:
                if self.original is not None and identity != self.original:
                    log.warning("取消续录 reason=TARGET_CHANGED attempt=%d", self.restarts)
                    return
                if not await self._live(binding) or await self._cooling_down():
                    # 旧回调或尚无断流后的新观测。不消耗录制机会，也不发起取流。
                    self.used = False
                    return
                self.original = identity
            session = Session(session_id, now)
            start = 0
            policy = None
            if self.restart_failed_run:
                start = await store.failed_restart_offset(session_id)
                session = replace(
                    session,
                    last_end_ms=0,
                    gap_reason="CAPTURE_PAUSE",
                    gap_precision="WALL_CLOCK_ESTIMATE",
                )
            elif self.resume and not self.continue_from:
                if (
                    self.resume.reviewed_redirect
                    or self.resume.reviewed_douyin
                    or self.resume.reviewed_auth
                ):
                    # 显式人工复核仍需保留从原场次原点经过的时间。
                    start = await store.failed_restart_offset(session_id)
                    session = replace(
                        session,
                        last_end_ms=0,
                        gap_reason="CAPTURE_PAUSE",
                        gap_precision="WALL_CLOCK_ESTIMATE",
                    )
                else:
                    # 自动重试通常来自尚未产生媒体的首次预检失败。它没有可恢复
                    # 的录像终点，也没有被中断的录像；从第一份真实媒体重新计零，
                    # 不能把开录前等待登记为“录制暂停”。
                    start = 0
            elif self.continue_from:
                prior_end, start = await store.continuation(session_id)
                session = replace(
                    session,
                    last_end_ms=prior_end,
                    gap_reason="DISCONNECT" if self.restarts else "CAPTURE_PAUSE",
                    gap_precision="WALL_CLOCK_ESTIMATE",
                )
            if continuous:
                policy = live_rolling_policy(self.root)
            async with asyncio.timeout(None if continuous else 55):
                result = await RecorderSupervisor(self.root, store, rolling=policy).capture(
                    session,
                    a.creator_id,
                    TrialStream(chunks(), continuous=continuous, input_format=lambda: input_format),
                    start_ms=start,
                    before_start=prepare,
                )
            log.warning("录制已封存 segments=%d", len(result.videos))
            if deferred_limit is not None:
                raise deferred_limit
            if continuous and disconnected:
                self.restarts += 1
                self.reviewed_run = None
                self.restart_failed_run = None
                self.retry_precheck_run = None
                self.continue_from = result.run_id
                self.used = False
        except (Limited, VerificationStopped):
            raise
        except PreflightBlocked as exc:
            log.warning("录制拒绝 %s", exc.args[0])
        except Exception as exc:
            log.warning("录制停止 %s", type(exc).__name__)
            if continuous and attempted_ticket:
                try:
                    await recover_real_prefix(
                        self.db, self.root, session_id, attempted_ticket.run_id
                    )
                except (
                    LeaseConflict,
                    OSError,
                    ValueError,
                    TypeError,
                    KeyError,
                    StoragePressure,
                    subprocess.SubprocessError,
                ) as recovery_error:
                    log.warning("录制前缀待复核 %s", type(recovery_error).__name__)
                else:
                    if isinstance(exc, (RecorderProcessFailed, SpoolTimelineError)):
                        self.disconnected_at = datetime.now(UTC)
                        self.restarts += 1
                        self.reviewed_run = None
                        self.restart_failed_run = None
                        self.retry_precheck_run = None
                        self.continue_from = attempted_ticket.run_id
                        self.used = False
        finally:
            if primed_hls is not None:
                await primed_hls.aclose()
            if writer:
                writer.close()
            if self.incoming and not self.incoming.timer.cancelled():
                self.incoming.close()
            if self.outgoing and self.continue_from != self.outgoing.prior_id:
                self.outgoing.close()
                self.outgoing = None
