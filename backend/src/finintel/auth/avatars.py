"""仅从已绑定公开主页获取头像，缓存键包含不可变的平台身份。"""

import asyncio
import hashlib
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked, SessionLease
from finintel.auth.poll_errors import Limited, VerificationStopped
from finintel.collection.accounts import notify_creator
from finintel.db.models import Creator, PlatformAccount
from finintel.db.session import Database

type AvatarKey = tuple[UUID, Platform, str, str | None]
AVATAR_RETRY_SECONDS = 30
AVATAR_CACHE_LIMIT = 256


@dataclass(frozen=True, slots=True)
class _AvatarFailure:
    credential_id: UUID
    digest: bytes = field(repr=False)
    deadline: float
    missing: bool


class AvatarAdapter(Protocol):
    async def avatar_source(
        self, platform: Platform, external: str, uid: str | None, state: bytes
    ) -> tuple[str, dict[str, str]]: ...
    async def avatar_png(self, platform: Platform, url: str) -> bytes: ...


class Avatars:
    def __init__(self, db: Database, sessions: PlatformSessions, adapter: AvatarAdapter):
        self.db = db
        self.sessions = sessions
        self.adapter = adapter
        self.locks = [asyncio.Lock() for _ in range(32)]
        self.slots = asyncio.Semaphore(2)
        self.cache: OrderedDict[AvatarKey, tuple[float, bytes]] = OrderedDict()
        self.failures: OrderedDict[AvatarKey, _AvatarFailure] = OrderedDict()

    async def get(self, account_id: UUID, *, refresh: bool = False) -> bytes:
        # 同一账号的手动刷新与懒加载串行，避免旧头像覆盖新资料。
        async with self.locks[account_id.int % len(self.locks)]:
            return await self._read(account_id, refresh)

    async def _request[T](
        self,
        key: AvatarKey,
        lease: SessionLease,
        refresh: bool,
        operation: Callable[[bytes], Awaitable[T]],
    ) -> T:
        try:
            return await self.sessions.request(lease.platform, lease, operation)
        except (Limited, VerificationStopped, PermissionError):
            raise
        except (OSError, LookupError) as exc:
            if not refresh:
                # 仅记住本次租约与 404/503 分类，绝不保存异常、资料或图片地址。
                self.failures[key] = _AvatarFailure(
                    lease.credential_id,
                    lease.digest,
                    time.monotonic() + AVATAR_RETRY_SECONDS,
                    isinstance(exc, LookupError),
                )
                self.failures.move_to_end(key)
                if len(self.failures) > AVATAR_CACHE_LIMIT:
                    self.failures.popitem(last=False)
            raise

    async def _read(self, account_id: UUID, refresh: bool) -> bytes:
        async with self.db.session() as db:
            row = (
                await db.execute(
                    select(
                        PlatformAccount.platform,
                        PlatformAccount.external_uid,
                        PlatformAccount.platform_user_id,
                        PlatformAccount.profile.label("previous"),
                    )
                    .join(Creator, PlatformAccount.creator_id == Creator.id)
                    .where(
                        PlatformAccount.id == account_id,
                        PlatformAccount.archived_at.is_(None),
                        Creator.active.is_(True),
                        Creator.archived_at.is_(None),
                    )
                )
            ).one_or_none()
        if not row or row.platform not in ("bilibili", "douyin"):
            raise LookupError
        platform: Platform = "bilibili" if row.platform == "bilibili" else "douyin"
        external, uid = row.external_uid, row.platform_user_id
        key: AvatarKey = (account_id, platform, external, uid)
        async with self.slots:
            record = await self.sessions.store.active(platform)
            if not record or record.state != "VALID":
                raise SessionBlocked("MISSING", platform=platform)
            cached = self.cache.get(key)
            if not refresh and cached and cached[0] > time.monotonic():
                return cached[1]
            # 排队的自动读取仍须核验绑定和当前授权，但冷却期间不再打开资料页。
            failure = self.failures.get(key)
            if (
                not refresh
                and failure
                and failure.deadline > time.monotonic()
                and failure.credential_id == record.id
                and failure.digest == hashlib.sha256(record.ciphertext).digest()
            ):
                if failure.missing:
                    raise LookupError
                raise OSError("头像暂不可用")
            lease = await self.sessions.acquire(platform)
            url, fields = await self._request(
                key,
                lease,
                refresh,
                lambda state: self.adapter.avatar_source(platform, external, uid, state),
            )
            if any(row.previous.get(k) != v for k, v in fields.items()):
                async with self.db.session() as db, db.begin():
                    current = await db.scalar(
                        select(PlatformAccount)
                        .join(Creator)
                        .where(
                            PlatformAccount.id == account_id,
                            PlatformAccount.archived_at.is_(None),
                            Creator.active,
                            Creator.archived_at.is_(None),
                        )
                        .with_for_update(of=PlatformAccount)
                    )
                    if (
                        current
                        and current.platform == platform
                        and current.external_uid == external
                        and current.platform_user_id == uid
                        and current.profile == row.previous
                    ):
                        current.profile = {**current.profile, **fields}
                        await notify_creator(db, current.creator_id)
            image = await self._request(
                key, lease, refresh, lambda _: self.adapter.avatar_png(platform, url)
            )
            record = await self.sessions.store.active(platform)
            if not record or not self.sessions.current(lease, record):
                raise SessionBlocked("STALE", platform=platform)
            self.failures.pop(key, None)
            self.cache[key] = (time.monotonic() + 3600, image)
            self.cache.move_to_end(key)
            if len(self.cache) > AVATAR_CACHE_LIMIT:
                self.cache.popitem(last=False)
            return image
