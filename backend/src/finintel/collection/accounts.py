"""授权后绑定博主账号。所有外部请求在数据库事务外完成。"""

import re
from datetime import UTC, datetime
from typing import Protocol
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked
from finintel.collection.binding import Bind, Refresh, StaleBinding
from finintel.collection.rooms import (
    Observation,
    bilibili_room,
    decimal_id,
    douyin_reflow,
    douyin_status,
)
from finintel.db.models import AuditLog, Creator, LiveSession, PlatformAccount, ResourceRevision
from finintel.db.session import Database
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic


class ProfileAdapter(Protocol):
    async def user_id(self, platform: Platform, external_uid: str, state: bytes) -> str: ...
    async def bilibili_room(self, mid: str, state: bytes) -> dict[str, object]: ...
    async def douyin_status(self, uid: str, state: bytes) -> dict[str, object]: ...
    async def douyin_reflow(
        self, room_id: str, sec_uid: str, state: bytes
    ) -> dict[str, object]: ...


def profile_id(platform: Platform, url: str) -> str:
    patterns = {
        "bilibili": r"https://space\.bilibili\.com/([1-9][0-9]*)/?",
        "douyin": r"https://www\.douyin\.com/user/([A-Za-z0-9_-]+)/?",
    }
    match = re.fullmatch(patterns[platform], url)
    if not match:
        raise ValueError("请使用对应平台的博主主页地址")
    return match[1]


class AccountStore:
    def __init__(self, db: Database, sessions: PlatformSessions, adapter: ProfileAdapter):
        self._db = db
        self._sessions = sessions
        self._adapter = adapter

    async def create(self, name: str) -> UUID:
        if not 1 <= len(name.strip()) <= 120:
            raise ValueError("博主名须为 1 到 120 个字符")
        async with self._db.session() as db, db.begin():
            creator = Creator(name=name.strip())
            db.add(creator)
            await db.flush()
            db.add(AuditLog(actor="local", operation="creator.created", object_id=creator.id))
            await notify_creator(db, creator.id)
            return creator.id

    async def attach(
        self,
        creator_id: UUID,
        platform: Platform,
        url: str,
        *,
        live: bool,
        publications: bool,
        command: Bind | None = None,
    ) -> UUID:
        external = profile_id(platform, url)
        async with self._db.session() as db:
            creator = await db.get(Creator, creator_id)
            if not creator or not creator.active or creator.archived_at:
                raise LookupError("博主不存在或已停用")
        lease = await self._sessions.acquire(platform)
        uid = await self._sessions.request(
            platform, lease, lambda state: self._adapter.user_id(platform, external, state)
        )
        if not decimal_id(uid) or (platform == "bilibili" and uid != external):
            raise ValueError("无法确认平台账号身份")
        async with self._db.session() as db, db.begin():
            creator = await db.get(Creator, creator_id, with_for_update=True)
            if not creator or not creator.active or creator.archived_at:
                raise LookupError("博主不存在或已停用")
            if live:
                await check_sealed(db, creator_id)
            account = PlatformAccount(
                creator_id=creator_id,
                platform=platform,
                external_uid=external,
                platform_user_id=uid if platform == "douyin" else None,
                live_enabled=live,
                publication_enabled=publications,
            )
            db.add(account)
            await db.flush()
            db.add(AuditLog(actor="local", operation="account.created", object_id=account.id))
            if command:
                command.record(db, account)
            await bump_creator(db, creator_id)
            account_id = account.id
        # 账号先单独提交。房间缺失或状态异常不回滚身份。
        await self.refresh(account_id, 0)
        return account_id

    async def refresh(
        self, account_id: UUID, revision: int, command: Refresh | None = None
    ) -> Observation:
        async with self._db.session() as db:
            account = await db.scalar(
                select(PlatformAccount)
                .join(Creator)
                .where(
                    PlatformAccount.id == account_id, Creator.active, Creator.archived_at.is_(None)
                )
            )
            if not account:
                raise LookupError("账号不存在或已停用")
            if account.room_binding_revision != revision:
                raise StaleBinding("账号版本冲突")
        platform: Platform
        if account.platform == "douyin":
            platform = "douyin"
        elif account.platform == "bilibili":
            platform = "bilibili"
        else:
            raise ValueError("不支持的平台")
        external = account.external_uid
        try:
            lease = await self._sessions.acquire(platform)
            if platform == "bilibili":
                data = await self._sessions.request(
                    platform, lease, lambda state: self._adapter.bilibili_room(external, state)
                )
                result = bilibili_room(data, external)
            elif account.platform_user_id:
                uid = account.platform_user_id
                data = await self._sessions.request(
                    platform, lease, lambda state: self._adapter.douyin_status(uid, state)
                )
                result = douyin_status(data, uid)
                if result.provider_room_id:
                    room = result.provider_room_id
                    data = await self._sessions.request(
                        platform,
                        lease,
                        lambda state: self._adapter.douyin_reflow(room, external, state),
                    )
                    result = douyin_reflow(data, external, room)
            else:
                result = Observation(error="UID_MISSING")
        except OSError:
            result = Observation(error="NETWORK_UNKNOWN")
        except SessionBlocked:
            result = Observation(error="WAITING_AUTH")

        async with self._db.session() as db, db.begin():
            row = await db.scalar(
                select(PlatformAccount)
                .join(Creator)
                .where(
                    PlatformAccount.id == account_id,
                    PlatformAccount.creator_id == account.creator_id,
                    PlatformAccount.external_uid == external,
                    PlatformAccount.platform == platform,
                    PlatformAccount.platform_user_id == account.platform_user_id,
                    PlatformAccount.room_binding_revision == revision,
                    Creator.active,
                    Creator.archived_at.is_(None),
                )
                .with_for_update()
            )
            if not row:
                raise StaleBinding("账号版本冲突")
            if result.binding:
                if platform == "bilibili":
                    row.room_id = result.binding
                    row.room_id_source = "BILIBILI_PROFILE_API"
                else:
                    row.web_rid = result.binding
                    row.room_id_source = "DOUYIN_PROFILE"
                row.room_binding_state = "VERIFIED"
            elif result.error == "TARGET_MISMATCH":
                row.room_binding_state = "INVALID"
            elif not row.room_id and not row.web_rid:
                row.room_binding_state = "UNKNOWN" if result.error else "UNRESOLVED"
            row.room_error_code = result.error
            row.room_checked_at = datetime.now(UTC)
            row.room_binding_revision += 1
            db.add(
                AuditLog(
                    actor="collector",
                    operation="account.room_checked",
                    object_id=row.id,
                    changes={
                        "revision": row.room_binding_revision,
                        "state": row.room_binding_state,
                        "status": result.status,
                        "error": result.error,
                    },
                )
            )
            if command:
                command.record(db, row, status=result.status)
            await notify_creator(db, row.creator_id)
        return result

    async def select_live(self, creator_id: UUID, account_id: UUID | None) -> None:
        async with self._db.session() as db, db.begin():
            if not await db.get(Creator, creator_id, with_for_update=True):
                raise LookupError("博主不存在")
            await change_live(db, creator_id, account_id)


async def notify_creator(db: AsyncSession, creator_id: UUID) -> None:
    await DomainEventWriter().append(
        db,
        topic=EventTopic.CREATOR_UPDATED,
        object_id=creator_id,
        payload={"resource_id": creator_id},
    )


async def bump_creator(db: AsyncSession, creator_id: UUID) -> None:
    # 调用者已经持有博主行锁，旧档案没有版本行时视为版本 0。
    version = await db.get(ResourceRevision, ("creator", str(creator_id)))
    if version is None:
        db.add(ResourceRevision(resource_type="creator", resource_key=str(creator_id), revision=1))
    else:
        version.revision += 1
        version.updated_at = datetime.now(UTC)
    await db.flush()
    await notify_creator(db, creator_id)


async def check_sealed(db: AsyncSession, creator_id: UUID) -> None:
    if await db.scalar(
        select(LiveSession.id).where(
            LiveSession.creator_id == creator_id,
            LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
        )
    ):
        raise ValueError("请先完成当前直播封存")


async def change_live(db: AsyncSession, creator_id: UUID, account_id: UUID | None) -> None:
    """持有博主行锁时执行，账号归属校验先于旧平台停用。"""
    await check_sealed(db, creator_id)
    row = None
    if account_id is not None:
        row = await db.scalar(
            select(PlatformAccount)
            .where(PlatformAccount.id == account_id, PlatformAccount.creator_id == creator_id)
            .with_for_update()
        )
        if not row:
            raise LookupError("账号不属于当前博主")
        if row.live_enabled:
            return
    await db.execute(
        update(PlatformAccount)
        .where(PlatformAccount.creator_id == creator_id, PlatformAccount.live_enabled)
        .values(
            live_enabled=False,
            room_binding_revision=PlatformAccount.room_binding_revision + 1,
        )
    )
    if row is not None:
        row.live_enabled = True
        row.room_binding_revision += 1
    await bump_creator(db, creator_id)
    db.add(
        AuditLog(
            actor="local",
            operation="creator.live_platform",
            object_id=creator_id,
            changes={"account_id": str(account_id) if account_id else None},
        )
    )
