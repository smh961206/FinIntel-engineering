"""Collector 内的平台会话。租约不携带可重放的登录态。"""

import asyncio
import hashlib
import logging
import time
from collections.abc import Awaitable, Callable
from contextlib import suppress
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from typing import Protocol
from uuid import UUID

from sqlalchemy import text

from finintel.auth.nickname import VerifiedNickname
from finintel.auth.platform_credentials import ActiveCredential, Platform, PlatformCredentialStore
from finintel.auth.poll_errors import (
    Limited,
    PollTemporary,
    VerificationStopped,
    verification_detail,
)
from finintel.auth.read_timeouts import read_timeout
from finintel.db.session import Database
from finintel.secret_store.crypto import CredentialDecryptionError

RECORDING_GRACE_SECONDS = 120
DOUYIN_IDENTITY_TIMEOUT = 140
BILIBILI_IDENTITY_TIMEOUT = 20
BILIBILI_IDENTITY_ATTEMPTS = 2

# 排队和人工操作可能跨过授权变更。只传播复核函数，不传播明文凭据。
douyin_guard: ContextVar[Callable[[], Awaitable[None]] | None] = ContextVar(
    "douyin_guard", default=None
)


class Verdict(StrEnum):
    VALID = "VALID"
    EXPIRED = "EXPIRED"
    UNKNOWN = "UNKNOWN"
    PERMISSION_DENIED = "PERMISSION_DENIED"


class IdentityAdapter(Protocol):
    async def verify(
        self, platform: Platform, storage_state: bytes
    ) -> Verdict | VerifiedNickname: ...


class Unauthorized(Exception):
    """首方 401。业务接口拒绝访问后仍须由身份接口确认登录状态。"""


class SessionBlocked(RuntimeError):
    """只携带安全状态码，禁止透传平台错误与凭据。"""

    def __init__(
        self,
        code: str,
        *,
        platform: Platform | None = None,
        diagnostic: str | None = None,
        retry_after: float | None = None,
        identity: bool = False,
    ):
        super().__init__(code)
        self.platform = platform
        self.diagnostic = diagnostic
        self.retry_after = retry_after
        self.identity = identity

    @property
    def requires_scan(self) -> bool:
        return str(self) in {"MISSING", "UNREADABLE", "EXPIRED", "REVOKED"}


@dataclass(frozen=True, slots=True)
class SessionLease:
    platform: Platform
    credential_id: UUID
    digest: bytes = field(repr=False)
    issued: float
    deadline: float
    grace: bool = False
    direct: bool = False

    def matches(self, record: ActiveCredential, now: float) -> bool:
        state_valid = record.state == "VALID" or (
            (self.grace or self.direct) and record.state == "UNKNOWN"
        )
        return (
            self.issued <= now < self.deadline
            and self.platform == record.platform
            and self.credential_id == record.id
            and state_valid
            and self.digest == hashlib.sha256(record.ciphertext).digest()
        )


@dataclass(frozen=True, slots=True)
class IdentityRetry:
    digest: bytes = field(repr=False)
    attempts: int
    deadline: float
    code: str
    diagnostic: str | None


async def installation_id(database: Database) -> str:
    """安装标识随数据库备份，轮换密钥和容器重建均不改变它。"""
    async with database.session() as session, session.begin():
        await session.execute(
            text("""
            INSERT INTO finintel.settings(key, value)
            VALUES ('installation.id', jsonb_build_object('uuid',gen_random_uuid()))
            ON CONFLICT (key) DO NOTHING
        """)
        )
        value = await session.scalar(
            text("""
            SELECT value ->> 'uuid' FROM finintel.settings WHERE key='installation.id'
        """)
        )
        return str(UUID(str(value)))


class PlatformSessions:
    def __init__(
        self,
        store: PlatformCredentialStore,
        adapter: IdentityAdapter,
        *,
        clock: Callable[[], float] = time.monotonic,
        ttl: int = 60,
        douyin_direct: bool = False,
        bilibili_direct: bool = False,
    ) -> None:
        if not 0 < ttl <= 300:
            raise ValueError("平台租约时间超出范围")
        self.store = store
        self._adapter = adapter
        self._clock = clock
        self._ttl = ttl
        self._locks: dict[Platform, asyncio.Lock] = {
            "bilibili": asyncio.Lock(),
            "douyin": asyncio.Lock(),
        }
        self._direct_locks: dict[Platform, asyncio.Lock] = {
            "bilibili": asyncio.Lock(),
            "douyin": asyncio.Lock(),
        }
        self._leases: dict[Platform, SessionLease] = {}
        self._direct_leases: dict[Platform, SessionLease] = {}
        self._direct_issued: dict[Platform, list[SessionLease]] = {}
        self._grace: dict[Platform, SessionLease] = {}
        self._retries: dict[Platform, IdentityRetry] = {}
        self._checking: set[Platform] = set()
        self._douyin_direct = douyin_direct
        self._bilibili_direct = bilibili_direct

    def live_transport_enabled(self, platform: Platform) -> bool:
        return self._douyin_direct if platform == "douyin" else self._bilibili_direct

    def remaining(self, lease: SessionLease) -> float:
        return max(0, lease.deadline - self._clock())

    def _recording_grace(
        self, platform: Platform, prior: SessionLease | None, now: float
    ) -> SessionLease | None:
        """仅为已有在录流保留有界宽限，不写库、不签发新的普通租约。"""
        if prior is None or prior.grace:
            return None
        grace = self._grace.get(platform)
        if (
            grace
            and grace.credential_id == prior.credential_id
            and grace.digest == prior.digest
            and now < grace.deadline
        ):
            return grace
        if now - prior.deadline > RECORDING_GRACE_SECONDS:
            self._grace.pop(platform, None)
            return None
        grace = SessionLease(
            platform,
            prior.credential_id,
            prior.digest,
            prior.issued,
            now + RECORDING_GRACE_SECONDS,
            grace=True,
        )
        self._grace[platform] = grace
        logging.getLogger(__name__).warning(
            "在录授权暂缓 platform=%s grace_ms=%d", platform, RECORDING_GRACE_SECONDS * 1000
        )
        return grace

    async def verify(
        self, platform: Platform, state: bytes, *, preserve_poll_failures: bool = False
    ) -> tuple[Verdict, VerifiedNickname | None]:
        # 抖音在会话内部复用两次只读预算；B 站是直接导航官方身份接口，在一次复核内同样
        # 最多再试一次。明确的失效、限频和本人验证分支不会进入这里重试。
        attempts = BILIBILI_IDENTITY_ATTEMPTS if platform == "bilibili" else 1
        timeout = DOUYIN_IDENTITY_TIMEOUT if platform == "douyin" else BILIBILI_IDENTITY_TIMEOUT
        logger = logging.getLogger(__name__)
        for attempt in range(attempts):
            retry = attempt + 1 < attempts
            try:
                async with read_timeout(timeout):
                    result = await self._adapter.verify(platform, state)
            except Unauthorized:
                return Verdict.EXPIRED, None
            except (Limited, PollTemporary, VerificationStopped) as exc:
                if retry and isinstance(exc, PollTemporary):
                    logger.warning(
                        "identity_retry platform=%s attempt=%d reason=%s",
                        platform,
                        attempt + 1,
                        exc.reason.lower(),
                    )
                    continue
                if preserve_poll_failures:
                    raise
                return Verdict.UNKNOWN, None
            except TimeoutError:
                # 本地租约超时不能与平台明确响应混为一谈；只记录固定阶段，不输出异常原文。
                logger.warning(
                    "identity_verify platform=%s outcome=unknown detail=timeout", platform
                )
                if retry:
                    logger.warning(
                        "identity_retry platform=%s attempt=%d reason=timeout",
                        platform,
                        attempt + 1,
                    )
                    continue
                return Verdict.UNKNOWN, None
            except OSError:
                if retry:
                    logger.warning(
                        "identity_retry platform=%s attempt=%d reason=transport",
                        platform,
                        attempt + 1,
                    )
                    continue
                return Verdict.UNKNOWN, None
            if isinstance(result, VerifiedNickname):
                return Verdict.VALID, result
            verdict = result if isinstance(result, Verdict) else Verdict.UNKNOWN
            if verdict is Verdict.VALID:
                return verdict, None
            if platform == "bilibili" and verdict is Verdict.UNKNOWN and retry:
                logger.warning(
                    "identity_retry platform=%s attempt=%d reason=unknown", platform, attempt + 1
                )
                continue
            logger.warning(
                "identity_verify_result platform=%s result=%s", platform, verdict.value.lower()
            )
            return verdict, None
        raise AssertionError("身份复核尝试次数无效")

    async def recheck_all(self) -> None:
        async def check(platform: Platform) -> None:
            if self.live_transport_enabled(platform):
                # 直播传输租约独立签发，身份复核按正常期限后台调度。
                await self.recheck_due(platform)
                return
            try:
                # 监控首轮可能已经完成身份核验，复用它签发的有效租约。
                await self.acquire(platform)
            except SessionBlocked:
                # 未授权只阻塞对应平台，不能使另一平台或本地服务不可用。
                return

        await asyncio.gather(check("bilibili"), check("douyin"))

    async def recheck_due(self, platform: Platform) -> None:
        record = await self.store.active(platform)
        if record and (
            record.state == "UNKNOWN"
            or (
                record.state == "VALID"
                and (
                    record.checked_at is None
                    or datetime.now(UTC) - record.checked_at >= timedelta(minutes=30)
                )
            )
        ):
            with suppress(SessionBlocked):
                await self.acquire(platform)

    def checking(self, platform: Platform) -> bool:
        return platform in self._checking

    def retry_info(self, record: ActiveCredential) -> tuple[str, datetime] | None:
        retry = self._retries.get(record.platform)
        if (
            retry
            and record.state == "UNKNOWN"
            and retry.digest == hashlib.sha256(record.ciphertext).digest()
        ):
            now = datetime.now(UTC)
            remaining = min(
                max(0, retry.deadline - self._clock()),
                (datetime.max.replace(tzinfo=UTC) - now).total_seconds() - 1,
            )
            deadline = now + timedelta(seconds=remaining)
            return retry.diagnostic or retry.code, deadline
        return None

    def _retry(self, record: ActiveCredential, error: SessionBlocked) -> None:
        digest = hashlib.sha256(record.ciphertext).digest()
        previous = self._retries.get(record.platform)
        attempts = previous.attempts + 1 if previous and previous.digest == digest else 1
        wait = min(900, 60 * 2 ** min(attempts - 1, 4))
        if str(error) == "VERIFY":
            wait = 900
        self._retries[record.platform] = IdentityRetry(
            digest,
            attempts,
            self._clock() + max(wait, error.retry_after or 0),
            str(error),
            error.diagnostic,
        )

    def _live_transport_block(self, record: ActiveCredential) -> SessionBlocked | None:
        retry = self._retries.get(record.platform)
        if (
            retry is None
            or record.state != "UNKNOWN"
            or retry.digest != hashlib.sha256(record.ciphertext).digest()
        ):
            return None
        remaining = max(0.0, retry.deadline - self._clock())
        if retry.code in ("VERIFY", "PERMISSION_DENIED") or (
            retry.code == "LIMITED" and remaining > 0
        ):
            # 直连租约签发后也可能遇到后台身份复核的阻断。保留来源，区别于房间拒绝。
            return SessionBlocked(
                retry.code, platform=record.platform, retry_after=remaining, identity=True
            )
        return None

    def invalidate(self, lease: SessionLease, *, credential_invalid: bool = False) -> None:
        leases = self._direct_leases if lease.direct else self._leases
        cached = leases.get(lease.platform)
        if cached is lease or (
            credential_invalid
            and cached is not None
            and cached.credential_id == lease.credential_id
            and cached.digest == lease.digest
        ):
            leases.pop(lease.platform)
        if lease.direct:
            self._direct_issued[lease.platform] = [
                issued
                for issued in self._direct_issued.get(lease.platform, [])
                if issued is not lease
                and not (
                    credential_invalid
                    and issued.credential_id == lease.credential_id
                    and issued.digest == lease.digest
                )
            ]
        grace = self._grace.get(lease.platform)
        if grace and (
            grace is lease
            or (grace.credential_id == lease.credential_id and grace.digest == lease.digest)
        ):
            self._grace.pop(lease.platform, None)

    async def acquire(
        self,
        platform: Platform,
        *,
        force: bool = False,
        min_remaining: float = 0,
        manual_retry: bool = False,
    ) -> SessionLease:
        # 手动操作只可提前结束点击时已经存在的冷却。若等待锁期间另一轮
        # 完成了读取、复核或落库，则不能消费它新产生的冷却再访问一次平台。
        clicked_retry = self._retries.get(platform) if manual_retry else None
        async with self._locks[platform]:
            record = await self.store.active(platform)
            cached = self._leases.get(platform)
            now = self._clock()
            if (
                record
                and cached
                and not force
                and cached.matches(record, now)
                and cached.deadline - now >= min(min_remaining, self._ttl)
            ):
                return cached
            self._leases.pop(platform, None)
            if record is None:
                raise SessionBlocked("MISSING", platform=platform)
            if record.state in {"REVOKED", "EXPIRED"}:
                raise SessionBlocked(record.state, platform=platform)
            retry = self._retries.get(platform)
            if (
                retry
                and record.state == "UNKNOWN"
                and retry.digest == hashlib.sha256(record.ciphertext).digest()
            ):
                remaining = retry.deadline - self._clock()
                # 自动调度、监控和有效期刷新继续共享失败冷却。只有用户主动重检
                # 可以提前结束一般未知或等待本人验证的冷却；限频与权限拒绝不能绕过。
                manual_bypass = retry is clicked_retry and retry.code in {"UNKNOWN", "VERIFY"}
                if remaining > 0 and not manual_bypass:
                    raise SessionBlocked(
                        retry.code,
                        platform=platform,
                        diagnostic=retry.diagnostic,
                        retry_after=remaining,
                        identity=True,
                    )
            else:
                self._retries.pop(platform, None)
            try:
                state = self.store.decrypt(record)
            except CredentialDecryptionError:
                if not await self.store.record_check(record, "UNREADABLE"):
                    raise SessionBlocked("STALE", platform=platform) from None
                raise SessionBlocked("UNREADABLE", platform=platform) from None
            try:
                self._checking.add(platform)
                try:
                    verdict, nickname = await self.verify(
                        platform, state, preserve_poll_failures=True
                    )
                finally:
                    self._checking.discard(platform)
            except (Limited, PollTemporary, VerificationStopped) as exc:
                if not await self.store.record_check(record, "UNKNOWN"):
                    raise SessionBlocked("STALE", platform=platform) from None
                if isinstance(exc, Limited):
                    error = SessionBlocked("LIMITED", platform=platform, retry_after=exc.delay)
                elif isinstance(exc, VerificationStopped):
                    logging.getLogger(__name__).warning(
                        "identity_verify platform=%s outcome=verify detail=%s",
                        platform,
                        verification_detail(exc),
                    )
                    error = SessionBlocked("VERIFY", platform=platform, identity=True)
                else:
                    error = SessionBlocked("UNKNOWN", platform=platform, diagnostic=exc.reason)
                self._retry(record, error)
                raise error from None
            if not await self.store.record_check(
                record,
                "VALID"
                if verdict is Verdict.VALID
                else "EXPIRED"
                if verdict is Verdict.EXPIRED
                else "UNKNOWN",
                nickname=nickname,
            ):
                raise SessionBlocked("STALE", platform=platform)
            if verdict is not Verdict.VALID:
                error = SessionBlocked(verdict.value, platform=platform, identity=True)
                if verdict is not Verdict.EXPIRED:
                    self._retry(record, error)
                raise error
            self._retries.pop(platform, None)
            self._grace.pop(platform, None)
            now = self._clock()
            lease = SessionLease(
                platform,
                record.id,
                hashlib.sha256(record.ciphertext).digest(),
                now,
                now + self._ttl,
            )
            self._leases[platform] = lease
            return lease

    async def manual_recheck(self, platform: Platform) -> None:
        """用户主动重检；可提前执行一般未知或本人验证后的复核，不绕过平台限频。"""
        with suppress(SessionBlocked):
            await self.acquire(platform, manual_retry=True)

    async def acquire_direct(
        self, platform: Platform = "douyin", *, min_remaining: float = 0
    ) -> SessionLease:
        """为两平台固定官方直播只读端点签发短期传输租约。

        本地 VALID 可直接使用；先前因临时 no_response 记下的 UNKNOWN 保留原值，
        仍允许直连传输自行验证当前访问。明确 EXPIRED、REVOKED 或密文不可读立即阻断。
        该租约不能交给普通浏览器业务，也不写回虚假的 VALID 身份状态。
        """
        if not self.live_transport_enabled(platform):
            raise SessionBlocked("MISSING", platform=platform)
        async with self._direct_locks[platform]:
            record = await self.store.active(platform)
            if record and (blocked := self._live_transport_block(record)):
                raise blocked
            cached = self._direct_leases.get(platform)
            now = self._clock()
            # 并发轮询或在录续签可提前领取新租约。已签发的同凭证直连请求在
            # 原截止时间内仍有效，凭证变更、吊销及显式失效立即排除。
            issued = [
                lease
                for lease in self._direct_issued.get(platform, [])
                if record is not None and lease.matches(record, now)
            ]
            self._direct_issued[platform] = issued
            if (
                record
                and cached
                and cached.matches(record, now)
                and cached.deadline - now >= min(min_remaining, self._ttl)
            ):
                return cached
            self._direct_leases.pop(platform, None)
            if record is None:
                raise SessionBlocked("MISSING", platform=platform)
            if record.state in {"EXPIRED", "REVOKED"}:
                raise SessionBlocked(record.state, platform=platform)
            if record.state not in {"VALID", "UNKNOWN"}:
                raise SessionBlocked("STALE", platform=platform)
            try:
                self.store.decrypt(record)
            except CredentialDecryptionError:
                if not await self.store.record_check(record, "UNREADABLE"):
                    raise SessionBlocked("STALE", platform=platform) from None
                raise SessionBlocked("UNREADABLE", platform=platform) from None
            now = self._clock()
            lease = SessionLease(
                platform,
                record.id,
                hashlib.sha256(record.ciphertext).digest(),
                now,
                now + self._ttl,
                direct=True,
            )
            self._direct_leases[platform] = lease
            issued.append(lease)
            return lease

    def current(self, lease: SessionLease, record: ActiveCredential) -> bool:
        if lease.direct and self._live_transport_block(record):
            return False
        now = self._clock()
        grace = self._grace.get(lease.platform)
        issued = (
            any(candidate is lease for candidate in self._direct_issued.get(lease.platform, []))
            if lease.direct
            else self._leases.get(lease.platform) is lease
        )
        return bool((issued or grace is lease) and lease.matches(record, now))

    async def maintain_recording(self, platform: Platform, lease: SessionLease) -> SessionLease:
        """在录媒体每约 2 秒调用；临时未知只延续已有流的有界宽限。"""
        if lease.direct:
            return await self.acquire_direct(platform)
        try:
            return await self.acquire(platform)
        except SessionBlocked as exc:
            if str(exc) != "UNKNOWN":
                self._grace.pop(platform, None)
                raise
            record = await self.store.active(platform)
            now = self._clock()
            grace = self._grace.get(platform)
            if grace is None and record and record.state == "UNKNOWN":
                grace = self._recording_grace(platform, lease, now)
            if (
                record
                and grace
                and grace.credential_id == lease.credential_id
                and grace.digest == lease.digest
                and grace.matches(record, now)
            ):
                return grace
            self._grace.pop(platform, None)
            raise

    async def request[T](
        self,
        platform: Platform,
        lease: SessionLease,
        operation: Callable[[bytes], Awaitable[T]],
        *,
        guard: Callable[[], Awaitable[None]] | None = None,
    ) -> T:
        """每次外发前核验当前凭证，数据库事务结束后才交给平台适配器。"""
        record = await self.store.active(platform)
        if lease.direct and record and (blocked := self._live_transport_block(record)):
            raise blocked
        issued = (
            any(candidate is lease for candidate in self._direct_issued.get(platform, []))
            if lease.direct
            else self._leases.get(platform) is lease
        )
        if not issued or record is None or not lease.matches(record, self._clock()):
            raise SessionBlocked("STALE", platform=platform)
        try:
            state = self.store.decrypt(record)
        except CredentialDecryptionError:
            self.invalidate(lease, credential_invalid=True)
            raise SessionBlocked("UNREADABLE", platform=platform) from None

        async def recheck() -> None:
            if guard:
                await guard()
            current = await self.store.active(platform)
            if current is None or not self.current(lease, current):
                raise SessionBlocked("STALE", platform=platform)

        token = douyin_guard.set(recheck) if platform == "douyin" else None
        try:
            if guard:
                # 目标复核本身可能等待数据库。在此期间租约可能失效或凭证已轮换。
                # 首次读取和浏览器内排队后的读取执行相同的复核。
                await recheck()
            return await operation(state)
        except Unauthorized:
            # 身份复核使用独立上下文，不能继承即将失效的业务租约和目标守卫。
            if token is not None:
                douyin_guard.reset(token)
                token = None
            if lease.direct:
                self.invalidate(lease, credential_invalid=True)
                if not await self.store.record_check(record, "EXPIRED"):
                    raise SessionBlocked("STALE", platform=platform) from None
                raise SessionBlocked("EXPIRED", platform=platform) from None
            await recheck()
            self.invalidate(lease)
            await self.acquire(platform)
            # 身份仍有效也不重放被拒绝的操作。
            raise SessionBlocked("PERMISSION_DENIED", platform=platform) from None
        except SessionBlocked as exc:
            if str(exc) == "EXPIRED" and exc.platform == platform:
                async with self._locks[platform]:
                    if not self.current(lease, record):
                        raise SessionBlocked("STALE", platform=platform) from None
                    self.invalidate(lease, credential_invalid=True)
                    if not await self.store.record_check(record, "EXPIRED"):
                        raise SessionBlocked("STALE", platform=platform) from None
            else:
                self.invalidate(lease)
            raise
        finally:
            if token is not None:
                douyin_guard.reset(token)
