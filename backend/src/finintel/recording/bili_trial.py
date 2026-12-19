"""双平台单场录制及按在播状态重连，兼容 ADR-064、065 试录。"""

import asyncio
import contextlib
import logging
import subprocess
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from finintel.auth.bili_media import (
    MEDIA_DENIED,
    MEDIA_LIMITED,
    MEDIA_NOT_FOUND,
    MEDIA_OK,
    MEDIA_REDIRECT_REJECTED,
    MEDIA_TEMPORARY,
)
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import (
    RECORDING_GRACE_SECONDS,
    PlatformSessions,
    SessionBlocked,
    SessionLease,
)
from finintel.auth.poll_errors import EnterUnavailable, Limited, PollTemporary, VerificationStopped
from finintel.collection.rooms import Observation
from finintel.db.models import MonitorCursor, PlatformAccount
from finintel.db.session import Database

from .bili import BiliBinding, BiliPoll
from .bili_sources import DouyinReflowReader, PlayReader, bili_routes
from .douyin import douyin_flvs, douyin_reflow_as_enter
from .lease import LeaseConflict, PgLeaseStore, Ticket
from .preflight import ManualStop, PreflightBlocked, _require_current, _target
from .reconcile import recover_real_prefix
from .retry import AutoRetry
from .rolling import RollingPolicy, SpoolTimelineError, StoragePressure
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


async def _douyin_header(reader: asyncio.StreamReader) -> bool:
    """仅在媒体 200 后，首包网络中断或有效前缀被截断时允许等待同场换线。"""
    try:
        async with asyncio.timeout(8):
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


async def flv_chunks(
    reader: asyncio.StreamReader, guard: FeedGuard, *, continuous: bool = False
) -> AsyncIterator[bytes]:
    """只传完整标签，不按字节截断帧。拒绝加密、超大或格式异常的标签。"""
    yield HEADER
    first = None
    loop = asyncio.get_running_loop()
    check = loop.time() + 2
    while True:
        async with asyncio.timeout(18):
            tag = await reader.readexactly(11)
        size = int.from_bytes(tag[1:4])
        if tag[0] not in (8, 9, 18) or size > 4 * 1024**2 or tag[8:] != bytes(3):
            raise ValueError("FLV 标签无效")
        stamp = int.from_bytes(tag[7:8] + tag[4:7])
        if tag[0] != 18:
            if first is None:
                first = stamp
            if not continuous and stamp - first >= 20000:
                return
        async with asyncio.timeout(18):
            payload = await reader.readexactly(size + 4)
        if int.from_bytes(payload[-4:]) != size + 11:
            raise ValueError("FLV 长度无效")
        if loop.time() >= check:
            try:
                await guard()
            except ManualStop:
                return
            check = loop.time() + 2
        yield tag + payload


def stop_reason(exc: Exception) -> tuple[str, bool]:
    """只有瞬时故障允许在封存后等待同一授权下的新 LIVE。"""
    if isinstance(exc, SessionBlocked):
        return ("AUTH_UNKNOWN", True) if str(exc) == "UNKNOWN" else ("AUTH_BLOCKED", False)
    if isinstance(exc, PreflightBlocked):
        if str(exc) == "STATUS_STALE":
            return "STATUS_STALE", True
        if str(exc) == "OFFLINE":
            return "OFFLINE", False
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
    ):
        if direct and (continue_from or rejected_preflight):
            raise ValueError("持续首录不能复用旧运行")
        self.platform = platform
        self.provider_room_id = provider_room_id
        self.douyin_reflow = douyin_reflow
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

    async def _live(self, binding: BiliBinding) -> bool:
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
                and (not self.resume or cursor.last_success_at > self.resume.observed_after)
                and (
                    self.disconnected_at is None or (cursor.last_success_at > self.disconnected_at)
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

        async def guard() -> None:
            record = await _require_current(self.sessions, previous)
            if continuous and not await self._live(binding):
                raise PreflightBlocked("STATUS_UNAVAILABLE")
            await _target(self.db, ticket, previous, final=True, feeding=True)
            if not self.sessions.current(lease, record):
                raise PreflightBlocked("LEASE_STALE")

        async def ongoing() -> None:
            nonlocal lease, previous, status_grace_until
            # 仅续期同一份授权，重新扫码或更换账号均终止。
            was_grace = lease.grace
            current = await self.sessions.maintain_recording(self.platform, lease)
            if current.credential_id != lease.credential_id or current.digest != lease.digest:
                raise PreflightBlocked("LEASE_STALE")
            now = datetime.now(UTC)
            if current.grace and not was_grace:
                status_grace_until = now + timedelta(
                    seconds=RECORDING_GRACE_SECONDS + STATUS_REFRESH_AFTER_GRACE_SECONDS
                )
            lease = current
            previous = replace(previous, lease=current)
            await _target(self.db, ticket, previous, feeding=True)
            async with self.db.session() as db:
                cursor = await db.scalar(
                    select(MonitorCursor).where(
                        MonitorCursor.account_id == a.id, MonitorCursor.kind == "live"
                    )
                )
                if cursor and cursor.state == "OFFLINE":
                    raise PreflightBlocked("OFFLINE")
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
                    raise PreflightBlocked("TARGET_STALE")
                fresh = status_fresh(cursor.last_success_at, now, status_grace_until)
                if not current.grace and cursor.state == "LIVE" and fresh:
                    status_grace_until = None
                if not fresh:
                    raise PreflightBlocked("STATUS_STALE")

        async def routes() -> AsyncIterator[tuple[str, str]]:
            async def fetch(read: PlayReader) -> dict[str, object]:
                async def refresh(state: bytes) -> dict[str, object]:
                    return await read(room, state)

                return await self.sessions.request(self.platform, lease, refresh, guard=guard)

            if self.platform == "douyin":
                assert self.provider_room_id
                # 监控确认 LIVE 后，reflow 可能先携带完整房间与媒体轨道。
                # 这里只接受同一主播、场次、长期房间和访问门禁全部通过的结果；
                # 明确的未就绪或无可用候选仍回退 web/enter。
                if self.douyin_reflow is not None:
                    reflow = self.douyin_reflow
                    try:
                        reflow_payload = await self.sessions.request(
                            self.platform,
                            lease,
                            lambda state: reflow(
                                self.provider_room_id or "", a.external_uid, state
                            ),
                            guard=guard,
                        )
                        await guard()
                        normalized = douyin_reflow_as_enter(
                            reflow_payload, a.external_uid, self.provider_room_id, room
                        )
                        reflow_urls = douyin_flvs(
                            normalized,
                            a.external_uid,
                            self.provider_room_id,
                            room,
                            attempt=self.restarts,
                            automatic=self.auto_identity is not None,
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
                        for url in reflow_urls:
                            yield "DOUYIN", url
                        return
                # 页面加载可能跨过一次录制租约。等待时只复核和续租，不发布媒体进度。
                request = asyncio.create_task(fetch(self.read))
                try:
                    while not request.done():
                        done, _ = await asyncio.wait({request}, timeout=8)
                        if not done:
                            await guard()
                            await store.update(ticket, {})
                    payload = await request
                except EnterUnavailable as exc:
                    await store.update(ticket, {"douyin_enter_failure": exc.reason})
                    raise PreflightBlocked(exc.reason) from None
                finally:
                    if not request.done():
                        request.cancel()
                        await asyncio.gather(request, return_exceptions=True)
                await guard()
                try:
                    urls = douyin_flvs(
                        payload,
                        a.external_uid,
                        self.provider_room_id,
                        room,
                        attempt=self.restarts,
                        automatic=self.auto_identity is not None,
                    )
                except PreflightBlocked as exc:
                    # 解析器仅抛出固定分类。身份、权限和格式错误均不进入临时故障白名单。
                    await store.update(ticket, {"douyin_enter_failure": str(exc)})
                    raise
                # 每个地址都来自当前官方授权响应并通过同一主机/编码/期限校验。
                # 单条线路在出口跳转处被拒时，可以尝试下一候选，但绝不复用被拒地址。
                for url in urls:
                    yield "DOUYIN", url
                return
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
            ):
                yield item

        async def prepare(active: Ticket) -> FeedGuard:
            nonlocal writer, reader, ticket, attempted_ticket
            ticket = active
            attempted_ticket = active
            await store.update(ticket, {"reconnect_attempt": self.restarts})
            switch = self.platform == "bilibili" and self.auto_identity is not None
            # 参考 DouyinLiveRecorder 的候选回退思路：同一官方响应中的候选都是
            # 独立线路。临时网络错误、首包中断或单候选失效不能代表整场无法录制，
            # 自动录制应在同一次预检内尝试其余已核验候选。权限、限流和格式错误
            # 仍按原规则停止。
            retry_douyin = self.platform == "douyin" and self.auto_identity is not None
            failure = "FLV_UNAVAILABLE"
            count = 0

            async def discard_probe() -> None:
                nonlocal writer
                if writer is None:
                    return
                writer.close()
                with contextlib.suppress(OSError):
                    await writer.wait_closed()
                writer = None

            try:
                async with asyncio.timeout(55 if self.platform == "douyin" else 23):
                    async for source, url in routes():
                        await guard()
                        count += 1
                        await store.update(
                            ticket,
                            {
                                "media_requested": True,
                                "media_source": source,
                                "media_attempts": count,
                            },
                        )
                        await guard()
                        try:
                            reader, writer = await asyncio.open_unix_connection(self.socket)
                            writer.write(f"{self.scope} {room} {url}\n".encode())
                            await writer.drain()
                            status = await reader.readexactly(4)
                        except (ConnectionError, TimeoutError):
                            failure = "NETWORK"
                            await discard_probe()
                            if retry_douyin:
                                continue
                            raise
                        if status == MEDIA_DENIED:
                            await discard_probe()
                            raise MediaPermissionDenied("PERMISSION_DENIED")
                        if status == MEDIA_LIMITED:
                            await discard_probe()
                            await store.update(ticket, {"media_failure": "LIMITED"})
                            raise Limited()
                        if status == MEDIA_REDIRECT_REJECTED:
                            failure = "REDIRECT_REJECTED"
                            await discard_probe()
                            if retry_douyin:
                                continue
                            break
                        if status in (MEDIA_TEMPORARY, MEDIA_NOT_FOUND):
                            failure = "NETWORK" if status == MEDIA_TEMPORARY else "NOT_FOUND"
                            await discard_probe()
                            if switch or retry_douyin:
                                continue
                            break
                        if status != MEDIA_OK:
                            await discard_probe()
                            raise PreflightBlocked("FLV_HEADER")
                        if retry_douyin:
                            if not await _douyin_header(reader):
                                failure = "HEADER_INTERRUPTED"
                                await discard_probe()
                                continue
                        elif await reader.readexactly(len(HEADER)) != HEADER:
                            await discard_probe()
                            raise PreflightBlocked("FLV_HEADER")
                        await guard()
                        await store.update(ticket, {})
                        return guard
            except (ConnectionError, TimeoutError):
                if not switch or not count:
                    raise
                failure = "NETWORK"
            # 保持已部署的停录和重连协议。细分原因只用于诊断，不存放播放地址。
            category = "NETWORK" if failure in ("NOT_FOUND", "HEADER_INTERRUPTED") else failure
            await store.update(ticket, {"media_failure": category, "media_failure_detail": failure})
            raise PreflightBlocked(failure)

        async def chunks() -> AsyncIterator[bytes]:
            nonlocal disconnected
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
                    {"stop_reason": reason, "disconnected_at": datetime.now(UTC).isoformat()},
                )
            finally:
                if writer:
                    writer.close()

        store = PgLeaseStore(
            self.db,
            rejected_preflight=self.rejected_preflight,
            reviewed_run=self.reviewed_run,
            continue_from=self.continue_from,
            restart_failed_run=self.restart_failed_run,
            retry_precheck_run=self.retry_precheck_run,
            auto_identity=self.auto_identity,
            resume=self.resume,
        )
        log = logging.getLogger(__name__)
        try:
            identity = (binding, lease.credential_id, lease.digest)
            if self.continuous:
                if self.original is not None and identity != self.original:
                    log.warning("取消续录 reason=TARGET_CHANGED attempt=%d", self.restarts)
                    return
                if not await self._live(binding):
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
                policy = RollingPolicy(
                    reserve_bytes=5 * 1024**3,
                    max_spool_bytes=8 * 1024**3,
                    max_output_bytes=16 * 1024**3,
                )
            async with asyncio.timeout(None if continuous else 55):
                result = await RecorderSupervisor(self.root, store, rolling=policy).capture(
                    session,
                    a.creator_id,
                    TrialStream(chunks(), continuous=continuous),
                    start_ms=start,
                    before_start=prepare,
                )
            log.warning("录制已封存 segments=%d", len(result.videos))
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
            if writer:
                writer.close()
