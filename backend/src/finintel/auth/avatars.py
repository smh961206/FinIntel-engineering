"""仅从已绑定公开主页获取头像，缓存键包含不可变的平台身份。"""

import asyncio
import time
from collections import OrderedDict
from typing import Protocol
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked
from finintel.db.models import Creator, PlatformAccount
from finintel.db.session import Database


class AvatarAdapter(Protocol):
    async def avatar_source(
        self, platform: Platform, external: str, uid: str | None, state: bytes
    ) -> str: ...
    async def avatar_png(self, platform: Platform, url: str) -> bytes: ...


class Avatars:
    def __init__(self, db: Database, sessions: PlatformSessions, adapter: AvatarAdapter):
        self.db = db
        self.sessions = sessions
        self.adapter = adapter
        self.slots = asyncio.Semaphore(2)
        self.cache: OrderedDict[tuple[UUID, Platform, str, str | None], tuple[float, bytes]] = (
            OrderedDict()
        )

    async def get(self, account_id: UUID) -> bytes:
        async with self.db.session() as db:
            row = (
                await db.execute(
                    select(
                        PlatformAccount.platform,
                        PlatformAccount.external_uid,
                        PlatformAccount.platform_user_id,
                    )
                    .join(Creator, PlatformAccount.creator_id == Creator.id)
                    .where(
                        PlatformAccount.id == account_id,
                        Creator.active.is_(True),
                        Creator.archived_at.is_(None),
                    )
                )
            ).one_or_none()
        if not row or row.platform not in ("bilibili", "douyin"):
            raise LookupError
        platform: Platform = "bilibili" if row.platform == "bilibili" else "douyin"
        external, uid = row.external_uid, row.platform_user_id
        key = (account_id, platform, external, uid)
        async with self.slots:
            record = await self.sessions.store.active(platform)
            if not record or record.state != "VALID":
                raise SessionBlocked("MISSING", platform=platform)
            cached = self.cache.get(key)
            if cached and cached[0] > time.monotonic():
                return cached[1]
            lease = await self.sessions.acquire(platform)
            url = await self.sessions.request(
                platform,
                lease,
                lambda state: self.adapter.avatar_source(platform, external, uid, state),
            )
            image = await self.sessions.request(
                platform, lease, lambda _: self.adapter.avatar_png(platform, url)
            )
            record = await self.sessions.store.active(platform)
            if not record or not self.sessions.current(lease, record):
                raise SessionBlocked("STALE", platform=platform)
            self.cache[key] = (time.monotonic() + 3600, image)
            self.cache.move_to_end(key)
            if len(self.cache) > 256:
                self.cache.popitem(last=False)
            return image
