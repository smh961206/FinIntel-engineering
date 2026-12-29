"""仅在 Collector 单实例锁内启动，按账号独立调度有界的平台探测。"""

import asyncio
import logging
import random
from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_credentials import ActiveCredential, Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked, SessionLease
from finintel.auth.poll_errors import (
    POLL_TEMPORARY_REASONS,
    EnterUnavailable,
    Limited,
    PollTemporary,
    VerificationStopped,
)
from finintel.auth.read_timeouts import (
    BILIBILI_PLAY_TIMEOUT,
    BILIBILI_READ_TIMEOUT,
    DIRECT_PROBE_TIMEOUT,
    DOUYIN_ROOM_TIMEOUT,
    read_timeout,
)
from finintel.collection.accounts import bump_creator
from finintel.collection.bili_next import NextBili
from finintel.collection.live_sessions import observe_session, reject_old_session
from finintel.collection.monitor_limits import (
    cooldown_until,
    keep_archived_limit,
    platform_cooldown,
)
from finintel.collection.poll_history import poll_entry
from finintel.collection.rooms import (
    Observation,
    bilibili_room,
    douyin_reflow,
    douyin_status,
)
from finintel.db.models import (
    AuditLog,
    Creator,
    LiveSession,
    MonitorCursor,
    PlatformCredential,
    RecordingRun,
)
from finintel.db.models import PlatformAccount as Account
from finintel.db.session import Database
from finintel.heartbeat import measure_activity
from finintel.recording.douyin import (
    douyin_enter_ended,
    douyin_enter_observation,
    douyin_enter_room_candidate,
)
from finintel.recording.preflight import PreflightBlocked
from finintel.recording.retry import automatic_retry
from finintel.runtime_settings import POLL_SECONDS, runtime_value

PERIOD = POLL_SECONDS
HOT_RETRY_MAX = 30.0
POLL_CONCURRENCY = 2
LIVE_PROBE_TIMEOUT = float(DIRECT_PROBE_TIMEOUT)
DOUYIN_ENTER_TIMEOUT = float(DOUYIN_ROOM_TIMEOUT)
DOUYIN_BROWSER_POLL_TIMEOUT = DOUYIN_ENTER_TIMEOUT + 2
DOUYIN_DISCOVERY_HEDGE = 1.0
BILIBILI_DISCOVERY_HEDGE = 3.0
BILIBILI_PLAY_PROBE_TIMEOUT = BILIBILI_PLAY_TIMEOUT + 2
BILIBILI_PROBE_TIMEOUT = BILIBILI_READ_TIMEOUT + 2
BILIBILI_TITLE_TIMEOUT = 5
# 一轮共享时限覆盖并发 enter、UID 和必要的串行 reflow，留出写入前核验余量。
DIRECT_POLL_TIMEOUT = 50
REGULAR_POLL_TIMEOUT = 18
MIN_IDLE_WAIT = 0.25


class Reader(Protocol):
    async def play_status(self, room_id: str, state: bytes) -> dict[str, object]: ...
    async def bilibili_room(self, room_id: str, state: bytes) -> dict[str, object]: ...
    async def douyin_status(self, uid: str, state: bytes) -> dict[str, object]: ...
    async def douyin_reflow(
        self, room_id: str, sec_uid: str, state: bytes
    ) -> dict[str, object]: ...


class Changed(Exception):
    pass


def configuration(account: Account) -> tuple[object, ...]:
    return (
        account.creator_id,
        account.platform,
        account.external_uid,
        account.platform_user_id,
        account.room_binding_revision,
        account.live_enabled,
    )


def probe_started_after(cursor: MonitorCursor, cutoff: datetime) -> bool:
    """只认断流后发起的成功观测，避免将迟到的旧 LIVE 当成续录依据。"""
    completed = cursor.last_success_at
    if completed is None or completed <= cutoff:
        return False
    if "probe_started_at" not in cursor.cursor_data:
        return True  # 旧版游标只有完成时间。
    value = cursor.cursor_data["probe_started_at"]
    if not isinstance(value, str):
        return False
    try:
        started = datetime.fromisoformat(value)
    except ValueError:
        return False
    return started.tzinfo is not None and cutoff < started <= completed


def backoff(errors: int, *, base: float = PERIOD) -> float:
    return min(900.0, base * (1 << min(errors, 5)) * random.uniform(0.9, 1.1))


def poll_deadline(now: datetime, wait: float) -> datetime:
    maximum = (datetime.max.replace(tzinfo=UTC) - now).total_seconds() - 1
    return now + timedelta(seconds=min(wait, maximum))


def hot_retry_delay(run: RecordingRun, now: datetime) -> float | None:
    """发现后仍可自动续录时，Collector 立即保持热重试并指数退避。"""
    info = run.process_info
    if info.get("stop_reason") == "OFFLINE":
        # 已离线时由常规轮询取得新鲜同场 LIVE，再恢复录制；不额外热探测离线房间。
        return None
    identity = info.get("auto_identity")
    if not isinstance(identity, str) or not identity:
        return None
    retry = automatic_retry(run, identity, now)
    if retry is None:
        return None
    # 已经打开新的 FLV，只有首个配置切换免额外退避，仍须执行新的同场探测。
    if (
        retry.attempt == 1
        and run.state == "STOPPED"
        and info.get("media_started") is True
        and info.get("input_protocol") == "FLV"
        and info.get("source_config_changed_track") in ("audio", "video")
    ):
        return 0.0
    # 每次确实收到新分片并等到媒体失新期限时，本轮已经有足够等待。
    # 不再叠加指数退避。无进展或快速 EOF 的重复故障仍受原重试预算约束。
    if (
        run.state == "STOPPED"
        and info.get("media_started") is True
        and info.get("input_protocol") == "HLS"
        and info.get("next_input_protocol") == "FLV"
        and info.get("stop_reason") in ("TIMEOUT", "NETWORK", "STREAM_ENDED")
        and (
            retry.attempt == 1
            or (
                info.get("hls_failure") == "MediaStalled"
                and info.get("input_first_media_at")
                and isinstance(info.get("hls_idle_ms"), int)
                and info["hls_idle_ms"] >= PERIOD * 1000
            )
        )
    ):
        return 0.0
    return min(HOT_RETRY_MAX, float(1 << min(max(retry.attempt - 1, 0), 5)))


def transient_probe(platform: Platform, diagnostic: str | None) -> bool:
    """两种平台共用固定临时故障分类；不把未知或权限错误当作临时故障。"""
    return platform in ("bilibili", "douyin") and diagnostic in (
        POLL_TEMPORARY_REASONS | {"SESSION_STALE", "OFFLINE_UNCONFIRMED"}
    )


def transient_poll_wait(
    errors: int, period: float, tracking: bool, diagnostic: str | None
) -> float:
    """两平台短暂故障先按正常周期恢复，持续故障仍保留有界退避。"""
    if errors <= 2 or diagnostic in {"NAV_TIMEOUT", "OFFLINE_UNCONFIRMED"}:
        return period
    return max(period, min(period * (2 if errors <= 4 else 3), 10 if tracking else 15))


def enter_failure_code(exc: Exception) -> str:
    """快速 enter 只记录固定分类，不把外部异常正文写入日志。"""
    if isinstance(exc, PollTemporary):
        return exc.reason
    if isinstance(exc, PreflightBlocked):
        return str(exc)
    if isinstance(exc, EnterUnavailable):
        return exc.reason
    if isinstance(exc, OSError):
        # 外部 OSError 文本可能包含地址或平台正文，只允许固定分类进入日志。
        return type(exc).__name__
    if isinstance(exc, ValueError):
        return "INVALID_RESPONSE"
    return type(exc).__name__


class LivePoll:
    def __init__(
        self,
        db: Database,
        sessions: PlatformSessions,
        reader: Reader,
        platform: Platform,
        *,
        reservation: NextBili | None = None,
        background: asyncio.TaskGroup | None = None,
        on_live: Callable[[Account, SessionLease, UUID], Awaitable[None]] | None = None,
    ):
        self.db = db
        self.sessions = sessions
        self.reader = reader
        self.platform = platform
        self.period = float(PERIOD)
        self.reservation = reservation
        self.on_live = on_live
        self.background = background
        self.captures: dict[UUID, asyncio.Task[None]] = {}
        self.poll_tasks: dict[UUID, asyncio.Task[None]] = {}
        self.poll_locks: dict[UUID, asyncio.Lock] = {}
        self.poll_slots = asyncio.Semaphore(POLL_CONCURRENCY)
        self.capture_hints: dict[UUID, tuple[datetime, str, dict[str, object]]] = {}
        self.capture_rechecks: dict[UUID, datetime] = {}
        self.confirmed: dict[UUID, tuple[int, str]] = {}
        self.title_checks: dict[UUID, tuple[int, datetime]] = {}
        self.enter_probe_failures: dict[UUID, str] = {}

    async def current(self, target: Account) -> None:
        async with self.db.session() as db:
            row = await db.scalar(
                select(Account)
                .join(Creator)
                .where(
                    Account.id == target.id,
                    Creator.active,
                    Creator.archived_at.is_(None),
                    Account.live_enabled,
                    # tick 之后排队、热重试和授权等待期间，另一账号也可能收到 429。
                    ~platform_cooldown(self.platform, datetime.now(UTC)).exists(),
                )
            )
            if not row or configuration(row) != configuration(target):
                raise Changed

    async def _old_room(self, a: Account, key: str) -> bool:
        # 仅用于选择下一只读接口，save 仍在正式事务中复验目标和场次。
        async with self.db.session() as db, db.begin():
            await db.get(Creator, a.creator_id, with_for_update=True)
            return await reject_old_session(db, a, key)

    async def observe(self, a: Account, lease: SessionLease) -> Observation:
        async def guard() -> None:
            await self.current(a)

        if self.platform == "bilibili":
            loop = asyncio.get_running_loop()
            title_deadline = loop.time() + REGULAR_POLL_TIMEOUT - 1
            room = a.room_id
            if not room or a.room_binding_state != "VERIFIED":
                return Observation(error="BINDING")

            async def read_status(
                state: bytes, reader: Callable[[str, bytes], Awaitable[dict[str, object]]]
            ) -> dict[str, object]:
                data = await reader(room, state)
                if type(data.get("code")) is int and data["code"] == -101:
                    raise SessionBlocked("EXPIRED", platform="bilibili")
                if data.get("code") in (-412, -509):
                    raise Limited()
                return data

            async def probe_play() -> Observation:
                try:
                    async with asyncio.timeout(
                        min(LIVE_PROBE_TIMEOUT, BILIBILI_PLAY_PROBE_TIMEOUT)
                    ):
                        payload = await self.sessions.request(
                            self.platform,
                            lease,
                            lambda state: read_status(state, self.reader.play_status),
                            guard=guard,
                        )
                except PollTemporary as exc:
                    return Observation(error=exc.reason)
                except TimeoutError:
                    return Observation(error="NO_RESPONSE")
                result = bilibili_room(payload, a.external_uid, expected_room_id=room)
                if result.status == "LIVE":
                    return replace(result, source=payload, source_kind="bili_play_info")
                return result

            async def probe_room() -> Observation:
                try:
                    async with asyncio.timeout(BILIBILI_PROBE_TIMEOUT):
                        payload = await self.sessions.request(
                            self.platform,
                            lease,
                            lambda state: read_status(state, self.reader.bilibili_room),
                            guard=guard,
                        )
                except (Limited, VerificationStopped, SessionBlocked):
                    raise
                except PollTemporary as exc:
                    return Observation(error=exc.reason)
                except TimeoutError:
                    return Observation(error="NO_RESPONSE")
                except (OSError, ValueError):
                    return Observation(error="ROOM_UNKNOWN")
                return bilibili_room(payload, a.external_uid, expected_room_id=room)

            async def discover_bili() -> Observation:
                primary = asyncio.create_task(probe_play())
                fallback: asyncio.Task[Observation] | None = None
                try:
                    await asyncio.wait({primary}, timeout=BILIBILI_DISCOVERY_HEDGE)
                    if primary.done():
                        observed = primary.result()
                        if not transient_probe(self.platform, observed.error):
                            return observed
                    fallback = asyncio.create_task(probe_room())
                    await asyncio.wait({primary, fallback}, return_when=asyncio.FIRST_COMPLETED)
                    if fallback.done():
                        alternate = fallback.result()
                        if not primary.done() and (
                            alternate.status == "LIVE" or alternate.error == "TARGET_MISMATCH"
                        ):
                            return alternate
                    observed = await primary
                    if not fallback.done() and not transient_probe(self.platform, observed.error):
                        return observed
                    alternate = await fallback
                    if observed.status == alternate.status == "UNKNOWN":
                        logging.getLogger(__name__).warning(
                            "bilibili_discovery primary=%s fallback=%s",
                            observed.error,
                            alternate.error,
                        )
                    if observed.error == "TARGET_MISMATCH":
                        return observed
                    if alternate.error == "TARGET_MISMATCH":
                        return alternate
                    if (
                        observed.status != "UNKNOWN"
                        and alternate.status != "UNKNOWN"
                        and observed.status != alternate.status
                    ):
                        return Observation(error="OFFLINE_UNCONFIRMED")
                    if (
                        transient_probe(self.platform, observed.error)
                        and alternate.status != "UNKNOWN"
                    ):
                        return alternate
                    return observed
                finally:
                    tasks = [primary] if fallback is None else [primary, fallback]
                    for task in tasks:
                        if not task.done():
                            task.cancel()
                    await asyncio.gather(*tasks, return_exceptions=True)

            result = await discover_bili()
            if result.status == "OFFLINE":
                self.title_checks.pop(a.id, None)
            if (
                result.status == "LIVE"
                and result.source_kind == "bili_play_info"
                and result.title is None
            ):
                # getRoomPlayInfo 通常没有标题。仅在本场缺少标题时补读现有房间信息接口。
                now = datetime.now(UTC)
                check = self.title_checks.get(a.id)
                if (
                    check
                    and check[0] == a.room_binding_revision
                    and now - check[1] < timedelta(minutes=5)
                ):
                    return result
                async with self.db.session() as db:
                    current = (
                        await db.execute(
                            select(LiveSession.platform_title, LiveSession.id)
                            .join(RecordingRun, RecordingRun.session_id == LiveSession.id)
                            .where(
                                LiveSession.account_id == a.id,
                                LiveSession.state == "ACTIVE",
                                LiveSession.room_id == room,
                                RecordingRun.state.in_(("STARTING", "RECORDING")),
                                RecordingRun.ended_at.is_(None),
                            )
                            .limit(1)
                        )
                    ).one_or_none()
                if current is None:
                    # 首次确认 LIVE 或录制尚未进入 STARTING/RECORDING 时先不查
                    # 可选标题；只有确认同场录制已独立运行后才补取。
                    return result
                known, _ = current
                if known:
                    self.title_checks[a.id] = (a.room_binding_revision, now)
                    return result
                # 慢探测已确认开播。整轮剩余时间不足时推迟可选标题，避免丢失 LIVE。
                if loop.time() + BILIBILI_TITLE_TIMEOUT > title_deadline:
                    return result
                self.title_checks[a.id] = (a.room_binding_revision, now)
                try:
                    async with asyncio.timeout(BILIBILI_TITLE_TIMEOUT):
                        metadata = await self.sessions.request(
                            self.platform,
                            lease,
                            lambda state: self.reader.bilibili_room(room, state),
                            guard=guard,
                        )
                except (Limited, VerificationStopped):
                    raise
                except (ValueError, OSError):
                    return result
                if metadata.get("code") in (-412, -509):
                    raise Limited()
                info = bilibili_room(metadata, a.external_uid, expected_room_id=room)
                if info.status == "LIVE" and info.title:
                    self.title_checks.pop(a.id, None)
                    result = replace(result, title=info.title)
            return result
        uid = a.platform_user_id
        enter = getattr(self.reader, "douyin_enter", None)
        can_enter = a.room_binding_state == "VERIFIED" and a.web_rid and callable(enter)
        confirmed = self.confirmed.get(a.id)
        tracked = confirmed is not None and confirmed[0] == a.room_binding_revision
        if not uid and not can_enter:
            return Observation(error="BINDING")

        async def read_reflow(single: str) -> Observation:
            async with read_timeout(LIVE_PROBE_TIMEOUT):
                data = await self.sessions.request(
                    self.platform,
                    lease,
                    lambda state: self.reader.douyin_reflow(single, a.external_uid, state),
                    guard=guard,
                )
            return douyin_reflow(data, a.external_uid, single)

        # 仅在本次观测中共享已跟踪房间的核验结果。慢 enter 补查缺失的主播时
        # 也可能用到同一房间，失败和超时同样不能再串行重读一轮。
        room_lock = asyncio.Lock()
        checked_room: Observation | None = None
        room_blocked: Exception | None = None

        async def check_tracked() -> Observation:
            nonlocal checked_room, room_blocked
            assert confirmed is not None
            assert tracked
            async with room_lock:
                if room_blocked is not None:
                    raise room_blocked
                if checked_room is None:
                    try:
                        checked_room = await read_reflow(confirmed[1])
                    except asyncio.CancelledError:
                        # 已核验的 enter LIVE 优先。如果随后认定是迟到旧场，
                        # 这轮已取消的复核不能再次串行请求或据此确认下播。
                        checked_room = Observation(error="REFLOW_UNKNOWN")
                        raise
                    except (Limited, VerificationStopped, SessionBlocked, Changed) as exc:
                        room_blocked = exc
                        raise
                    except (OSError, ValueError):
                        checked_room = Observation(error="REFLOW_UNKNOWN")
                    if checked_room.status != "UNKNOWN" and checked_room.binding != a.web_rid:
                        checked_room = Observation(error="TARGET_MISMATCH")
                return checked_room

        async def probe_enter() -> tuple[Observation | None, str]:
            assert callable(enter)
            assert a.web_rid
            try:
                async with read_timeout(DOUYIN_ENTER_TIMEOUT):
                    enter_payload = await self.sessions.request(
                        self.platform,
                        lease,
                        lambda state: enter(a.web_rid, state),
                        guard=guard,
                    )
                try:
                    observed = douyin_enter_observation(enter_payload, a.external_uid, a.web_rid)
                except PreflightBlocked as exc:
                    if str(exc) != "ENTER_ANCHOR_MISSING":
                        raise
                    candidate = douyin_enter_room_candidate(enter_payload)
                    if not candidate:
                        raise
                    observed = (
                        await check_tracked()
                        if confirmed == (a.room_binding_revision, candidate)
                        else await read_reflow(candidate)
                    )
                    if observed.status != "LIVE" or observed.binding != a.web_rid:
                        raise PreflightBlocked("ENTER_ANCHOR_MISSING") from None
                if observed.status == "OFFLINE":
                    if (
                        confirmed
                        and confirmed[0] == a.room_binding_revision
                        and not douyin_enter_ended(
                            enter_payload, a.external_uid, confirmed[1], a.web_rid
                        )
                    ):
                        return None, "ENTER_NOT_LIVE"
                    return observed, "ENTER_NOT_LIVE"
            except (Limited, VerificationStopped):
                raise
            except TimeoutError:
                return None, "ENTER_NAV_TIMEOUT"
            except (OSError, PollTemporary, PreflightBlocked, ValueError) as exc:
                return None, enter_failure_code(exc)
            return observed, "UNKNOWN"

        async def read_uid() -> Observation:
            if not uid:
                return Observation(error="STATUS_UNKNOWN")
            async with read_timeout(LIVE_PROBE_TIMEOUT):
                payload = await self.sessions.request(
                    self.platform,
                    lease,
                    lambda state: self.reader.douyin_status(uid, state),
                    guard=guard,
                )
            return douyin_status(payload, uid)

        async def resolve_uid(result: Observation) -> Observation:
            single = result.provider_room_id
            if (
                result.status != "LIVE"
                or not single
                or confirmed == (a.room_binding_revision, single)
            ):
                return result
            observed = await read_reflow(single)
            return (
                Observation(error="OFFLINE_UNCONFIRMED")
                if observed.status == "OFFLINE"
                else observed
            )

        async def hedge_uid() -> tuple[Observation | None, Observation | None]:
            # 长期房间探测慢时独立查询数字 UID。只有严格核验的 LIVE 才能提前交接；
            # 空响应、离线、临时异常都等待主入口复核。限频和本人验证立即传播。
            result = None
            try:
                result = await read_uid()
                return result, await resolve_uid(result)
            except (Limited, VerificationStopped):
                raise
            except (OSError, ValueError) as exc:
                # 已完成的失败探测也属于本轮的一次观测。此前丢弃结果后会再次
                # 串行请求同一 UID/reflow，最坏等待两轮超时而推迟发现下一场。
                if isinstance(exc, PollTemporary):
                    diagnostic = exc.reason
                elif isinstance(exc, TimeoutError):
                    diagnostic = "NAV_TIMEOUT"
                else:
                    diagnostic = "STATUS_UNKNOWN" if result is None else "REFLOW_UNKNOWN"
                unknown = Observation(error=diagnostic)
                return (unknown, None) if result is None else (result, unknown)

        async def discover() -> tuple[
            Observation | None, str, Observation | None, Observation | None
        ]:
            enter_task = asyncio.create_task(probe_enter())
            uid_task: asyncio.Task[tuple[Observation | None, Observation | None]] | None = None
            room_task: asyncio.Task[Observation] | None = None
            raw_uid = resolved_uid = None
            try:
                done, _ = await asyncio.wait({enter_task}, timeout=DOUYIN_DISCOVERY_HEDGE)
                if not done and uid:
                    uid_task = asyncio.create_task(hedge_uid())
                    probes: set[asyncio.Task[object]] = {enter_task, uid_task}
                    raced, _ = await asyncio.wait(
                        probes,
                        return_when=asyncio.FIRST_COMPLETED,
                        timeout=DOUYIN_DISCOVERY_HEDGE if tracked else None,
                    )
                    if not raced and tracked:
                        # 两条状态路径都慢时提前核验已知场次，避免等完两个超时才复核。
                        room_task = asyncio.create_task(check_tracked())
                        raced, _ = await asyncio.wait(
                            probes | {room_task}, return_when=asyncio.FIRST_COMPLETED
                        )
                        if room_task in raced:
                            room_task.result()
                            if not (raced & probes):
                                raced, _ = await asyncio.wait(
                                    probes, return_when=asyncio.FIRST_COMPLETED
                                )
                    if uid_task in raced:
                        raw_uid, resolved_uid = uid_task.result()
                        if (
                            enter_task not in raced
                            and resolved_uid
                            and resolved_uid.status == "LIVE"
                        ):
                            single = resolved_uid.provider_room_id
                            usable = single and (
                                confirmed == (a.room_binding_revision, single)
                                or (resolved_uid.binding and not await self._old_room(a, single))
                            )
                            # 等待场次锁时 enter 可能已收到限流、验证或授权拒绝。
                            if room_task is not None and room_task.done():
                                room_task.result()
                            if usable and not enter_task.done():
                                return None, "UID_DISCOVERED", raw_uid, resolved_uid
                        if (
                            tracked
                            and raw_uid is not None
                            and raw_uid.status == "OFFLINE"
                            and not enter_task.done()
                        ):
                            # UID 曾误报离线。并行核验已跟踪房间，仍等 enter 的 LIVE、
                            # 换场或验证信号。任一探测先报告限频或验证时立即停止。
                            if room_task is None:
                                room_task = asyncio.create_task(check_tracked())
                            probes = {enter_task, room_task}
                            await asyncio.wait(probes, return_when=asyncio.FIRST_COMPLETED)
                            if room_task.done():
                                room_task.result()
                observed, failure = await enter_task
                if room_task is not None and (
                    room_task.done() or not (observed and observed.status == "LIVE")
                ):
                    await room_task
                if uid_task is not None and uid_task.done():
                    raw_uid, resolved_uid = uid_task.result()
                elif uid_task is not None and not (observed and observed.status == "LIVE"):
                    raw_uid, resolved_uid = await uid_task
                return observed, failure, raw_uid, resolved_uid
            finally:
                tasks: list[asyncio.Task[object]] = [enter_task]
                if uid_task is not None:
                    tasks.append(uid_task)
                if room_task is not None:
                    tasks.append(room_task)
                for task in tasks:
                    if not task.done():
                        task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)

        failure = None
        enter_offline = False
        new_room = None
        raw_uid = resolved_uid = None
        if can_enter:
            # 参考 DouyinLiveRecorder，长期房间每轮以 web/enter 为主入口。
            # 已核验房间的 LIVE 可立即交接；非 LIVE 时保留独立的数字 UID
            # → 当次房间 → reflow 自动发现链路，旧长期房间离线也可能已换绑。
            observed, failure, raw_uid, resolved_uid = await discover()
            if checked_room is not None and checked_room.error == "TARGET_MISMATCH":
                return checked_room
            if failure == "UID_DISCOVERED":
                assert resolved_uid is not None
                self.enter_probe_failures.pop(a.id, None)
                return resolved_uid
            enter_offline = observed is not None and observed.status == "OFFLINE"
            if enter_offline and not tracked and not uid:
                self.enter_probe_failures.pop(a.id, None)
                return Observation("OFFLINE")
            if observed is not None and observed.status == "LIVE":
                assert observed.provider_room_id
                if tracked and confirmed is not None and observed.provider_room_id == confirmed[1]:
                    self.enter_probe_failures.pop(a.id, None)
                    return observed
                if tracked:
                    new_room = observed
                elif not await self._old_room(a, observed.provider_room_id):
                    self.enter_probe_failures.pop(a.id, None)
                    logging.getLogger(__name__).warning(
                        "直播监控 enter 独立发现 LIVE 数字状态=未请求"
                    )
                    return observed
                else:
                    failure = "ENTER_ROOM_STALE"
        try:
            result = raw_uid if raw_uid is not None else await read_uid()
        except TimeoutError:
            if not tracked:
                raise PollTemporary("NAV_TIMEOUT") from None
            result = Observation(error="STATUS_UNKNOWN")
        except (Limited, VerificationStopped):
            raise
        except (OSError, ValueError):
            if not tracked:
                raise
            result = Observation(error="STATUS_UNKNOWN")
        single = result.provider_room_id
        if new_room is not None:
            assert new_room.provider_room_id
            if (single is None or single == new_room.provider_room_id) and not await self._old_room(
                a, new_room.provider_room_id
            ):
                self.enter_probe_failures.pop(a.id, None)
                return new_room
            failure = "ENTER_ROOM_MISMATCH"
        if single and confirmed == (a.room_binding_revision, single):
            self.enter_probe_failures.pop(a.id, None)
            return result
        if enter_offline and result.status == "OFFLINE":
            self.enter_probe_failures.pop(a.id, None)
            if checked_room is not None and checked_room.status == "LIVE":
                return checked_room
            return Observation("OFFLINE")
        if result.status != "LIVE" and tracked:
            checked = await check_tracked()
            if checked.error == "TARGET_MISMATCH" or checked.status == "LIVE":
                return checked
            if checked.status == "OFFLINE" and result.status == "OFFLINE":
                return Observation("OFFLINE")
        if failure is not None:
            if result.status == "LIVE":
                logging.getLogger(__name__).warning(
                    "直播监控 enter 未确认 reason=%s，立即回退 reflow", failure
                )
            elif result.status == "OFFLINE" and self.enter_probe_failures.get(a.id) != failure:
                logging.getLogger(__name__).warning(
                    "直播监控 enter 离线探测未确认 reason=%s", failure
                )
                self.enter_probe_failures[a.id] = failure
        if result.status != "LIVE" and tracked:
            return Observation(error="OFFLINE_UNCONFIRMED")
        if can_enter and result.status == "OFFLINE" and not enter_offline:
            # 已绑定房间的主入口失败时，弱 UID 状态不足以证明未开播。
            return Observation(error="OFFLINE_UNCONFIRMED")
        if result.status != "LIVE" or not single:
            return result
        try:
            observed = resolved_uid if resolved_uid is not None else await resolve_uid(result)
        except TimeoutError:
            raise PollTemporary("NAV_TIMEOUT") from None
        return observed

    async def poll(self, a: Account) -> tuple[Account, SessionLease, UUID] | None:
        if self.background is None:
            return await self._poll(a)
        async with self.poll_locks.setdefault(a.id, asyncio.Lock()), self.poll_slots:
            return await self._poll(a)

    async def recheck_capture(self, a: Account, session_id: UUID, observed_after: datetime) -> None:
        """EOF 主动复核，复用正常轮询的场次发现、授权和并发限制。"""
        if self.background is None or session_id not in self.captures:
            return
        async with self.poll_locks.setdefault(a.id, asyncio.Lock()), self.poll_slots:
            now = datetime.now(UTC)
            last = self.capture_rechecks.get(session_id)
            # 同一次 EOF 的重复复核仍按监控周期合并。上一次复核若早于本次
            # EOF，其结果不能满足断流后的独立观测，不能再用周期冷却挡掉。
            if (
                last is not None
                and last > observed_after
                and now - last < timedelta(seconds=self.period)
            ):
                return
            async with self.db.session() as db:
                cursor = await db.scalar(
                    select(MonitorCursor).where(
                        MonitorCursor.account_id == a.id, MonitorCursor.kind == "live"
                    )
                )
                if (
                    cursor is None
                    or cursor.state not in ("LIVE", "UNKNOWN")
                    or cursor.cursor_data.get("session_id") != str(session_id)
                    or cursor.cursor_data.get("revision") != a.room_binding_revision
                    or cursor.cursor_data.get("reason") is not None
                    or probe_started_after(cursor, observed_after)
                ):
                    return
                verifying = (
                    select(MonitorCursor.id)
                    .join(Account)
                    .where(
                        Account.platform == self.platform,
                        MonitorCursor.kind == "live",
                        MonitorCursor.cursor_data["reason"].astext == "VERIFY",
                    )
                )
                if await db.scalar(
                    select(verifying.exists() | platform_cooldown(self.platform, now).exists())
                ):
                    return
            self.capture_rechecks[session_id] = now
            await self._poll(a)

    async def _poll(self, a: Account) -> tuple[Account, SessionLease, UUID] | None:
        started = datetime.now(UTC)
        verified: tuple[SessionLease, ActiveCredential] | None = None
        reason = None
        diagnostic = None
        delay = None
        result = Observation()
        lease: SessionLease | None = None
        try:
            await self.current(a)
            if (
                self.platform == "douyin"
                and a.id not in self.confirmed
                and self.background is not None
            ):
                async with self.db.session() as db:
                    tracked = await db.scalar(
                        select(LiveSession.external_session_key).where(
                            LiveSession.account_id == a.id,
                            LiveSession.room_id == a.web_rid,
                            LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
                        )
                    )
                if tracked:
                    self.confirmed[a.id] = (a.room_binding_revision, tracked)
            # 房间查询可等待官方响应，避免新一轮刚启动便跨过旧租约终点，
            # 将可信 OFFLINE/LIVE 错误降级为 UNKNOWN。两平台使用同一余量。
            direct = self.sessions.live_transport_enabled(self.platform) is True
            timeout: float = DIRECT_POLL_TIMEOUT if direct else REGULAR_POLL_TIMEOUT
            lease = (
                await self.sessions.acquire_direct(self.platform, min_remaining=timeout + 5)
                if direct
                else await self.sessions.acquire(self.platform, min_remaining=timeout + 2)
            )
            if self.platform == "douyin" and not direct:
                # 普通浏览器加载房间页需要导航和页面观察两段时间。只用已有租约
                # 的可用余量，保留写前复核时间，不因此提前触发额外身份请求。
                timeout = min(
                    DOUYIN_BROWSER_POLL_TIMEOUT, max(0, self.sessions.remaining(lease) - 2)
                )
            try:
                async with read_timeout(timeout):
                    result = await self.observe(a, lease)
            except TimeoutError:
                raise PollTemporary("NAV_TIMEOUT") from None
            record = await self.sessions.store.active(self.platform)
            if not record or not self.sessions.current(lease, record):
                raise SessionBlocked("STALE")
            verified = lease, record
            if result.error:
                diagnostic = (
                    result.error
                    if result.error
                    in POLL_TEMPORARY_REASONS
                    | {
                        "STATUS_UNKNOWN",
                        "REFLOW_UNKNOWN",
                        "TARGET_MISMATCH",
                        "BINDING",
                        "OFFLINE_UNCONFIRMED",
                    }
                    else "INVALID_RESPONSE"
                )
                reason = "BINDING" if result.error in ("TARGET_MISMATCH", "BINDING") else "ERROR"
        except Changed:
            # 排队后目标失效或进入冷却，热重试和 EOF 复核也须安静退出，
            # 不能让异常向上取消同一任务组的其他录制，或写入虚假的失败观测。
            return None
        except SessionBlocked as exc:
            # 只有身份复核导致的暂停能在身份恢复后解除。房间权限拒绝和业务验证保持暂停。
            identity_blocked = lease is None or exc.identity
            if str(exc) in ("LIMITED", "VERIFY"):
                reason = str(exc)
                delay = exc.retry_after
                if identity_blocked and reason == "VERIFY":
                    diagnostic = "SESSION_VERIFY"
            elif str(exc) == "PERMISSION_DENIED":
                reason = "PAUSED"
                diagnostic = (
                    "SESSION_PERMISSION_DENIED" if identity_blocked else "PERMISSION_DENIED"
                )
            else:
                reason = "AUTH" if exc.requires_scan else "ERROR"
                diagnostic = (
                    "SESSION_UNKNOWN" if lease is None and str(exc) == "UNKNOWN" else exc.diagnostic
                ) or (
                    "AUTH_BLOCKED"
                    if reason == "AUTH"
                    else "SESSION_UNKNOWN"
                    if str(exc) == "UNKNOWN"
                    else "SESSION_STALE"
                )
                if diagnostic == "SESSION_UNKNOWN":
                    delay = exc.retry_after
        except Limited as exc:
            reason = "LIMITED"
            delay = exc.delay
        except VerificationStopped:
            reason = "VERIFY"
        except PollTemporary as exc:
            reason = "ERROR"
            diagnostic = exc.reason
        except (ValueError, OSError) as exc:
            # 异常正文、文件名和 URL 可能包含凭据，只记录类型和系统错误号。
            logging.getLogger(__name__).warning(
                "直播读取异常 platform=%s account=%s type=%s errno=%s",
                self.platform,
                a.id,
                type(exc).__name__,
                exc.errno if isinstance(exc, OSError) and isinstance(exc.errno, int) else None,
            )
            reason = "ERROR"
            diagnostic = "READ_INVALID" if isinstance(exc, ValueError) else "READ_FAILED"
        if reason:
            result = Observation()
            logging.getLogger(__name__).warning(
                "直播监控失败 platform=%s account=%s reason=%s detail=%s",
                self.platform,
                a.id,
                reason,
                diagnostic or reason,
            )
        session_id = await self.save(
            a, result, reason, delay, verified=verified, started=started, diagnostic=diagnostic
        )
        if session_id and result.source is not None:
            # 官方响应已由监控在同一租约和门禁下取得；只保存在内存，供本次
            # 自动录制优先使用，不能写入日志、游标或数据库。
            self.capture_hints[session_id] = (
                started,
                result.source_kind or "reflow",
                result.source,
            )
        if session_id and self.on_live and verified:
            if self.background:
                if session_id not in self.captures:
                    task = self.background.create_task(self._capture(a, verified[0], session_id))
                    self.captures[session_id] = task

                    def finished(_: asyncio.Task[None]) -> None:
                        self.captures.pop(session_id, None)
                        self.capture_hints.pop(session_id, None)
                        self.capture_rechecks.pop(session_id, None)

                    task.add_done_callback(finished)
                else:
                    return a, verified[0], session_id
            else:
                await self._capture(a, verified[0], session_id)
        return None

    async def _hot_retry_delay(self, session_id: UUID) -> float | None:
        async with self.db.session() as db:
            live = await db.get(LiveSession, session_id)
            run = await db.scalar(
                select(RecordingRun)
                .where(RecordingRun.session_id == session_id)
                .order_by(RecordingRun.run_no.desc())
                .limit(1)
            )
        if (
            live is None
            or run is None
            or live.ended_at is not None
            or live.state not in ("ACTIVE", "SUSPECT_END", "FINALIZING")
        ):
            return None
        return hot_retry_delay(run, datetime.now(UTC))

    async def capture_limited(self, a: Account, delay: float | None) -> None:
        """预取时原流可能仍在交付，不能等录制结束才登记平台限频。"""
        await self.save(a, Observation(), "LIMITED", delay)

    async def _capture(self, a: Account, lease: SessionLease, session_id: UUID) -> None:
        assert self.on_live
        while True:
            stop_hot = False
            # 每份监控响应只交接一次；反复 prime 同一旧响应会错误延长其有效期。
            hint = self.capture_hints.pop(session_id, None)
            prime = getattr(self.on_live, "prime_reflow", None)
            if (
                hint is not None
                and callable(prime)
                and datetime.now(UTC) - hint[0] <= timedelta(seconds=30)
            ):
                prime(session_id, hint[2], hint[1])
            try:
                await self.on_live(a, lease, session_id)
            except Limited as exc:
                await self.capture_limited(a, exc.delay)
                stop_hot = True
            except VerificationStopped:
                await self.save(a, Observation(), "VERIFY", None)
                stop_hot = True
            except Exception as exc:
                logging.getLogger(__name__).error(
                    "录制调度失败 session=%s type=%s", session_id, type(exc).__name__
                )
                stop_hot = True
            if stop_hot:
                self.capture_hints.pop(session_id, None)
                return
            delay = await self._hot_retry_delay(session_id)
            if delay is None:
                self.capture_hints.pop(session_id, None)
                return
            await asyncio.sleep(delay)
            handoff = await self.poll(a)
            if handoff is None or handoff[2] != session_id:
                self.capture_hints.pop(session_id, None)
                return
            a, lease, session_id = handoff

    async def save(
        self,
        a: Account,
        result: Observation,
        reason: str | None,
        delay: float | None,
        *,
        verified: tuple[SessionLease, ActiveCredential] | None = None,
        started: datetime | None = None,
        diagnostic: str | None = None,
    ) -> UUID | None:
        now = datetime.now(UTC)
        async with self.db.session() as db, db.begin():
            owner = await db.get(Creator, a.creator_id, with_for_update=True)
            row = await db.get(Account, a.id, with_for_update=True)
            if not row or not owner or row.platform != self.platform:
                return None
            valid = (
                owner.active
                and not owner.archived_at
                and not row.archived_at
                and row.live_enabled
                and configuration(row) == configuration(a)
            )
            if not valid and reason != "LIMITED":
                return None
            cursor = await db.scalar(
                select(MonitorCursor)
                .where(MonitorCursor.account_id == a.id, MonitorCursor.kind == "live")
                .with_for_update()
            )
            if not cursor:
                cursor = MonitorCursor(
                    account_id=a.id, kind="live", state="UNKNOWN", cursor_data={}
                )
                db.add(cursor)
            prior = cursor.cursor_data
            previous_limit = cooldown_until(cursor)
            stale = (
                started is not None
                and prior.get("checked")
                and datetime.fromisoformat(prior["checked"]) > started
            )
            if stale and reason != "LIMITED":
                return None
            errors = 0
            wait = self.period
            if reason in ("LIMITED", "ERROR"):
                errors = 1 + (
                    int(str(prior.get("errors", 0)))
                    if prior.get("revision") == row.room_binding_revision
                    else 0
                )
                wait = (
                    max(self.period, delay)
                    if delay is not None and delay > 0
                    else backoff(errors, base=self.period)
                )
            if reason == "LIMITED" and (
                stale or not valid or prior.get("reason") in ("VERIFY", "PAUSED", "BINDING", "AUTH")
            ):
                # 取流和状态请求可能交错返回。只延长平台限制，不覆盖新观测或解除验证。
                deadline = poll_deadline(now, wait)
                if row.archived_at:
                    # 在途请求晚于解绑返回。仍尊重 429，不复活旧账号的 UNKNOWN 观测。
                    keep_archived_limit(cursor, max(deadline, previous_limit or deadline))
                elif previous_limit is None or deadline > previous_limit:
                    if prior.get("reason") == "LIMITED":
                        cursor.next_poll_at = deadline
                    else:
                        cursor.cursor_data = {**prior, "limited_until": deadline.isoformat()}
                return None
            if result.status != "UNKNOWN":
                if verified is None:
                    return None
                lease, record = verified
                # 等待博主锁时可能已撤销或重新扫码。通用连接只读取凭证元数据。
                current = await db.scalar(
                    select(PlatformCredential.id).where(
                        PlatformCredential.id == record.id,
                        PlatformCredential.platform == self.platform,
                        PlatformCredential.state.in_(
                            ("VALID", "UNKNOWN") if lease.direct else ("VALID",)
                        ),
                        PlatformCredential.revoked_at.is_(None),
                        PlatformCredential.checked_at == record.checked_at,
                    )
                )
                if not current or not self.sessions.current(lease, record):
                    result, reason = Observation(), "AUTH"
            if (
                self.platform == "bilibili"
                and result.status != "UNKNOWN"
                and (
                    row.room_binding_state != "VERIFIED"
                    or not row.room_id
                    or result.binding != row.room_id
                    or result.provider_room_id
                )
            ):
                result, reason = Observation(), "BINDING"
            if result.status == "LIVE" and self.platform == "douyin":
                single = result.provider_room_id
                if not single or (
                    not result.binding
                    and self.confirmed.get(a.id) != (row.room_binding_revision, single)
                ):
                    result, reason = Observation(), "BINDING"
                elif await reject_old_session(db, row, single):
                    # 迟到的旧场不能改写当前 web_rid 或让已结束场次复活。
                    result, reason = Observation(), "ERROR"
            if (
                result.binding
                and self.platform == "douyin"
                and (row.web_rid != result.binding or row.room_binding_state != "VERIFIED")
            ):
                row.web_rid = result.binding
                row.room_id_source = "DOUYIN_PROFILE"
                row.room_binding_state = "VERIFIED"
                row.room_checked_at = now
                row.room_error_code = None
                row.room_binding_revision += 1
                db.add(
                    AuditLog(
                        actor="collector",
                        operation="account.room_checked",
                        object_id=row.id,
                        changes={
                            "revision": row.room_binding_revision,
                            "state": "VERIFIED",
                            "status": "LIVE",
                            "error": None,
                        },
                    )
                )
                await bump_creator(db, row.creator_id)
            revision = row.room_binding_revision
            session_data = await observe_session(
                db, owner, row, cursor, result, now, reservation=self.reservation
            )
            if reason == "ERROR" and transient_probe(self.platform, diagnostic):
                # 同场已被发现时优先修复状态观测，防止健康媒体流仅因轮询
                # 退避超过录制守卫的有效期而停止。空闲房间仍有更宽的退避。
                tracking = bool(session_data.get("session_id"))
                wait = transient_poll_wait(errors, self.period, tracking, diagnostic)
            elif reason == "ERROR" and not delay:
                # 普通读取失败不永久停检。平台限频与授权复核的明确等待时间优先。
                wait = min(wait, 10 if session_data.get("session_id") else 300)
            elif (
                reason is None
                and result.status == "OFFLINE"
                and not session_data.get("session_id")
                and not prior.get("session_id")
                and prior.get("last_known") != "LIVE"
            ):
                # 只延长明确空闲房间的下一轮。开播、疑似下播、热重试、冷却均沿用原时钟。
                wait = max(wait, await runtime_value(db, "poll_seconds", PERIOD))
            cursor.next_poll_at = (
                None if reason in ("PAUSED", "VERIFY", "BINDING") else poll_deadline(now, wait)
            )
            if reason == "LIMITED" and previous_limit and cursor.next_poll_at:
                # 并发请求后到的短等待指令不能缩短已经承诺的冷却。
                cursor.next_poll_at = max(previous_limit, cursor.next_poll_at)
            # 只审计已确认的状态变化，未知和重复采样不重复报告开播。
            last = prior.get("last_known", cursor.state)
            if prior.get("revision") != a.room_binding_revision:
                last = None
            if result.status != "UNKNOWN":
                if last != result.status and (last == "LIVE" or result.status == "LIVE"):
                    db.add(
                        AuditLog(
                            actor="collector",
                            operation="account.live_changed",
                            object_id=row.id,
                            changes={
                                "revision": revision,
                                "platform": self.platform,
                                "previous": last,
                                "status": result.status,
                            },
                        )
                    )
                last = result.status
            cursor.state = result.status
            if result.status != "UNKNOWN":
                cursor.last_success_at = now
            elif prior.get("revision") != revision:
                cursor.last_success_at = None
            cursor.cursor_data = {
                **session_data,
                "provider_room_id": result.provider_room_id,
                "revision": revision,
                "probe_started_at": (started or now).isoformat(),
                "checked": now.isoformat(),
                "last_known": last,
                "reason": reason,
                "diagnostic": diagnostic,
                "errors": errors,
            }
            if reason != "LIMITED" and previous_limit and previous_limit > now:
                cursor.cursor_data["limited_until"] = previous_limit.isoformat()
            # 关场时游标会解除关联。只接受这一轮刚刚关闭的本账号场次。
            observed_id = session_data.get("session_id")
            if (
                not observed_id
                and result.status == "OFFLINE"
                and prior.get("session_id")
                and prior.get("revision") == revision
            ):
                try:
                    previous_id = UUID(str(prior["session_id"]))
                except ValueError:
                    previous_id = None
                closed = await db.get(LiveSession, previous_id) if previous_id else None
                if closed and closed.ended_at == now and closed.account_id == row.id:
                    observed_id = str(closed.id)
            if observed_id:
                db.add(
                    poll_entry(
                        UUID(str(observed_id)),
                        row.id,
                        result.status,
                        reason,
                        started,
                        now,
                        cursor.next_poll_at,
                    )
                )
            if result.status != "UNKNOWN" and reason is None and verified and verified[0].direct:
                # 只保留刚刚通过目标与凭证检查的观测证明。下次失败或凭证变化时不沿用。
                record = verified[1]
                cursor.cursor_data["direct_credential"] = {
                    "id": str(record.id),
                    "checked_at": record.checked_at.isoformat() if record.checked_at else None,
                }
        if result.status == "LIVE" and result.provider_room_id:
            self.confirmed[a.id] = (revision, result.provider_room_id)
        elif not session_data.get("session_id") or (
            self.confirmed.get(a.id) and self.confirmed[a.id][0] != revision
        ):
            self.confirmed.pop(a.id, None)

        if result.status == "LIVE" and session_data.get("session_id"):
            return UUID(str(session_data["session_id"]))
        return None

    async def tick(self) -> float:
        # 并发槽全部占用时，本轮无法投递。保留在途复查间隔，空出槽位后再读最新配置。
        if self.background is not None and len(self.poll_tasks) >= POLL_CONCURRENCY:
            return 1.0
        now = datetime.now(UTC)
        async with self.db.session() as db:
            rows = (
                await db.execute(
                    select(Account, MonitorCursor)
                    .join(Creator, Creator.id == Account.creator_id)
                    .outerjoin(
                        MonitorCursor,
                        (MonitorCursor.account_id == Account.id) & (MonitorCursor.kind == "live"),
                    )
                    .where(
                        Account.platform == self.platform,
                        Creator.active,
                        Creator.archived_at.is_(None),
                        Account.live_enabled,
                    )
                    .order_by(Account.id)
                )
            ).all()
            if not rows:
                return 5
            if await db.scalar(platform_cooldown(self.platform, now)):
                return 5

            def session_paused(a: Account, c: MonitorCursor) -> bool:
                same_binding = c.cursor_data.get("revision") == a.room_binding_revision
                return same_binding and c.cursor_data.get("diagnostic") in (
                    "SESSION_UNKNOWN",
                    "SESSION_VERIFY",
                    "SESSION_PERMISSION_DENIED",
                    "AUTH_BLOCKED",
                )

            # 仅用于恢复授权暂停。实际探测仍逐请求核验租约与账号。
            checked = None
            if any(c and session_paused(a, c) for a, c in rows):
                checked = await db.scalar(
                    select(PlatformCredential.checked_at).where(
                        PlatformCredential.platform == self.platform,
                        PlatformCredential.state == "VALID",
                        PlatformCredential.revoked_at.is_(None),
                    )
                )

            def recovered(a: Account, c: MonitorCursor) -> bool:
                verified = checked is not None and session_paused(a, c)
                direct_retry = bool(
                    self.sessions.live_transport_enabled(self.platform) is True
                    and c.cursor_data.get("revision") == a.room_binding_revision
                    and c.cursor_data.get("diagnostic") == "SESSION_UNKNOWN"
                )
                # 兼容旧版连续读取失败留下的暂停，不触碰权限或验证暂停。
                retry_read = (
                    c.cursor_data.get("revision") == a.room_binding_revision
                    and c.cursor_data.get("reason") == "PAUSED"
                    and c.cursor_data.get("diagnostic") == "READ_FAILED"
                    and c.next_poll_at is None
                )
                return verified or direct_retry or retry_read

            if any(
                c
                and c.cursor_data.get("reason") == "VERIFY"
                and c.cursor_data.get("revision") == a.room_binding_revision
                and not recovered(a, c)
                for a, c in rows
            ):
                return 5
        due = []
        next_due: datetime | None = None
        in_flight = False
        for a, c in rows:
            if a.id in self.poll_tasks or (
                a.id in self.poll_locks and self.poll_locks[a.id].locked()
            ):
                in_flight = True
                continue
            if c and c.cursor_data.get("revision") == a.room_binding_revision:
                if recovered(a, c):
                    due.append((now, a))
                    continue
                if c.next_poll_at is None or c.next_poll_at > now:
                    if c.next_poll_at is not None and (
                        next_due is None or c.next_poll_at < next_due
                    ):
                        next_due = c.next_poll_at
                    continue
                due.append((c.next_poll_at, a))
            else:
                due.append((now, a))
        if not due:
            if in_flight:
                return 1.0
            if next_due is None:
                return self.period
            remaining = (next_due - datetime.now(UTC)).total_seconds()
            return min(self.period, max(MIN_IDLE_WAIT, remaining))
        if self.background is not None:
            slots = POLL_CONCURRENCY - len(self.poll_tasks)
            for _, account in sorted(due, key=lambda item: item[0])[: max(0, slots)]:
                self.poll_tasks[account.id] = self.background.create_task(
                    self._scheduled_poll(account)
                )
            return 1
        target = min(due, key=lambda item: item[0])[1]
        await self.poll(target)
        return max(1, self.period / len(rows) - (datetime.now(UTC) - now).total_seconds())

    async def _scheduled_poll(self, account: Account) -> None:
        try:
            with measure_activity(f"probe.{self.platform}"):
                await self.poll(account)
        except Changed:
            pass
        except Exception as exc:
            logging.getLogger(__name__).warning(
                "直播检测暂停 %s %s", self.platform, type(exc).__name__
            )
        finally:
            self.poll_tasks.pop(account.id, None)

    async def run(self) -> None:
        while True:
            try:
                wait = await self.tick()
            except Changed:
                wait = 1
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "直播检测暂停 %s %s", self.platform, type(exc).__name__
                )
                wait = self.period
            await asyncio.sleep(wait)
