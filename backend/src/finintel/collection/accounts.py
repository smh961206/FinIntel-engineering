"""授权后绑定博主账号。所有外部请求在数据库事务外完成。"""

from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol, runtime_checkable
from uuid import UUID

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked
from finintel.auth.profile_links import profile_id as profile_id
from finintel.auth.profile_links import profile_target
from finintel.collection.binding import (
    AddProfile,
    Bind,
    LookupProfile,
    PreviewBinding,
    Refresh,
    Replacement,
    StaleBinding,
    public_nickname,
)
from finintel.collection.creator_events import bump_creator as bump_creator
from finintel.collection.creator_events import notify_creator as notify_creator
from finintel.collection.creator_models import CreatorProfilePreview, ReplacementPreview
from finintel.collection.live_control import release_monitor
from finintel.collection.monitor_limits import cooldown_until, keep_archived_limit
from finintel.collection.rooms import (
    Observation,
    bilibili_room,
    decimal_id,
    douyin_reflow,
    douyin_status,
)
from finintel.db.models import (
    AuditLog,
    Creator,
    LiveSession,
    MonitorCursor,
    PlatformAccount,
    RecordingRun,
)
from finintel.db.session import Database


@dataclass(frozen=True, slots=True)
class ProfileIdentity:
    uid: str
    profile: dict[str, str]
    bilibili_candidate: str | None = None


@runtime_checkable
class ShareResolver(Protocol):
    async def resolve_profile(self, platform: Platform, url: str) -> str: ...


class ProfileAdapter(Protocol):
    async def profile_identity(
        self, platform: Platform, external_uid: str, state: bytes
    ) -> ProfileIdentity: ...
    async def bilibili_room(self, room_id: str, state: bytes) -> dict[str, object]: ...
    async def douyin_status(self, uid: str, state: bytes) -> dict[str, object]: ...
    async def douyin_reflow(
        self, room_id: str, sec_uid: str, state: bytes
    ) -> dict[str, object]: ...


def can_edit_room(account: PlatformAccount) -> bool:
    return account.room_binding_state not in {"VERIFIED", "RESOLVING"} and (
        account.room_id_source == "MANUAL" or not (account.room_id or account.web_rid)
    )


async def archive_account(db: AsyncSession, row: PlatformAccount) -> None:
    row.archived_at = datetime.now(UTC)
    row.live_enabled = False
    row.publication_enabled = False
    row.room_binding_revision += 1
    # 解绑清除当前观测，但同平台其他账号仍受未到期的限频约束（ADR-059）。
    cursors = await db.scalars(
        select(MonitorCursor).where(MonitorCursor.account_id == row.id).with_for_update()
    )
    for cursor in cursors:
        deadline = cooldown_until(cursor)
        if deadline and deadline > row.archived_at:
            keep_archived_limit(cursor, deadline)
        else:
            await db.delete(cursor)
    db.add(
        AuditLog(
            actor="local",
            operation="account.unlinked",
            object_id=row.id,
            changes={"creator_id": str(row.creator_id), "revision": row.room_binding_revision},
        )
    )


async def replacement_source(
    db: AsyncSession,
    creator_id: UUID,
    platform: Platform,
    external: str | None,
    target: Replacement,
    *,
    lock: bool,
) -> PlatformAccount:
    row = await db.get(PlatformAccount, target.account_id, with_for_update=lock)
    if not row or row.creator_id != creator_id or row.platform != platform or row.archived_at:
        raise StaleBinding("原绑定已失效")
    if row.room_binding_revision != target.revision:
        raise StaleBinding("账号版本冲突")
    if row.external_uid == external:
        raise ValueError("新主页与原账号相同")
    if target.confirmation:
        sessions = (
            await db.scalars(
                select(LiveSession.id).where(
                    LiveSession.account_id == row.id,
                    LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
                )
            )
        ).all()
        if list(sessions) != [target.confirmation.session_id]:
            raise StaleBinding("场次已变化")
    await release_monitor(db, creator_id, row.id, preview=not lock)
    return row


async def check_target(
    db: AsyncSession, cmd: PreviewBinding, external: str, uid: str, *, lock: bool = False
) -> UUID:
    # 走预检时不能调用 release_monitor，连已有下播安排也不能取消。
    creator = await db.get(Creator, cmd.creator_id, with_for_update=lock)
    old = await db.get(PlatformAccount, cmd.account_id, with_for_update=lock)
    live = await db.get(LiveSession, cmd.body.session_id, with_for_update=lock)
    if (
        not creator
        or creator.archived_at
        or not creator.active
        or not old
        or old.archived_at
        or old.creator_id != cmd.creator_id
        or old.platform != cmd.body.platform
        or old.room_binding_revision != cmd.revision
        or not live
        or live.account_id != old.id
        or live.creator_id != creator.id
        or live.state != "ACTIVE"
        or live.ended_at
        or live.platform_state != "LIVE"
    ):
        raise StaleBinding("原账号或场次状态已变化")
    conflict = await db.scalar(
        select(PlatformAccount.id).where(
            PlatformAccount.archived_at.is_(None),
            PlatformAccount.platform == old.platform,
            (PlatformAccount.external_uid == external) | (PlatformAccount.platform_user_id == uid),
        )
    )
    if conflict:
        raise ValueError("新身份已绑定")
    query = select(RecordingRun).where(
        RecordingRun.session_id == live.id, RecordingRun.ended_at.is_(None)
    )
    run = await db.scalar(query.with_for_update() if lock else query)
    if not run or run.process_info.get("manual_stop") or run.state == "STOPPING":
        raise StaleBinding("本场已发生变化")
    return run.id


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

    async def _identity(
        self, platform: Platform, url: str, external: str | None
    ) -> tuple[str, ProfileIdentity]:
        lease = await self._sessions.acquire(platform)
        if external is None:
            adapter = self._adapter
            if not isinstance(adapter, ShareResolver):
                raise ValueError("当前适配器不支持分享短链")
            target = await self._sessions.request(
                platform, lease, lambda _: adapter.resolve_profile(platform, url)
            )
            external = profile_id(platform, target)
        identity = await self._sessions.request(
            platform, lease, lambda state: self._adapter.profile_identity(platform, external, state)
        )
        uid = identity.uid
        if not decimal_id(uid) or (platform == "bilibili" and uid != external):
            raise ValueError("无法确认平台账号身份")
        return external, identity

    async def lookup_profile(self, cmd: LookupProfile) -> CreatorProfilePreview:
        body = cmd.body
        external, identity = await self._identity(
            body.platform, body.profile_url, profile_target(body.platform, body.profile_url)
        )
        async with self._db.session() as db:
            owner = await db.scalar(
                select(Creator)
                .join(PlatformAccount, PlatformAccount.creator_id == Creator.id)
                .where(
                    PlatformAccount.archived_at.is_(None),
                    PlatformAccount.platform == body.platform,
                    (PlatformAccount.external_uid == external)
                    | (PlatformAccount.platform_user_id == identity.uid),
                    Creator.archived_at.is_(None),
                )
            )
            return CreatorProfilePreview(
                external_id=external,
                uid=identity.uid,
                nickname=public_nickname(identity.profile.get("nickname")),
                owner_id=owner.id if owner else None,
                owner_name=owner.name if owner else None,
            )

    async def preview(self, cmd: PreviewBinding) -> ReplacementPreview:
        body = cmd.body
        external, identity = await self._identity(
            body.platform, body.profile_url, profile_target(body.platform, body.profile_url)
        )
        async with self._db.session() as db:
            run = await check_target(db, cmd, external, identity.uid)
        return ReplacementPreview(
            session_id=body.session_id,
            run_id=run,
            external_id=external,
            uid=identity.uid,
            nickname=public_nickname(identity.profile.get("nickname")),
        )

    async def attach(
        self,
        creator_id: UUID,
        platform: Platform,
        url: str,
        *,
        live: bool,
        publications: bool,
        command: Bind | AddProfile | None = None,
    ) -> UUID:
        external = profile_target(platform, url)
        replacement = command.replacement if isinstance(command, Bind) else None
        adding = command.body if isinstance(command, AddProfile) else None
        if not adding:
            async with self._db.session() as db:
                creator = await db.get(Creator, creator_id)
                if not creator or not creator.active or creator.archived_at:
                    raise LookupError("博主不存在或已停用")
                if replacement:
                    await replacement_source(
                        db, creator_id, platform, external, replacement, lock=False
                    )
        external, identity = await self._identity(platform, url, external)
        uid = identity.uid
        async with self._db.session() as db, db.begin():
            if adding:
                if adding.external_id != external or adding.uid != uid:
                    raise StaleBinding("主页身份已变化，请重新核对")
                db.add(Creator(id=creator_id, name=adding.name))
                await db.flush()
                db.add(AuditLog(actor="local", operation="creator.created", object_id=creator_id))
            else:
                creator = await db.get(Creator, creator_id, with_for_update=True)
                if not creator or not creator.active or creator.archived_at:
                    raise LookupError("博主不存在或已停用")
            if replacement:
                old = await replacement_source(
                    db, creator_id, platform, external, replacement, lock=True
                )
                if platform == "douyin" and old.platform_user_id == uid:
                    raise ValueError("新主页与原账号相同")
                if confirmed := replacement.confirmation:
                    # release_monitor 的写入仍在本事务中，核验失败会一起回滚。
                    run = await db.get(RecordingRun, confirmed.run_id)
                    if (
                        external != confirmed.external_id
                        or uid != confirmed.uid
                        or not run
                        or run.session_id != confirmed.session_id
                        or run.state != "STOPPED"
                        or not run.ended_at
                        or not run.process_info.get("manual_stop")
                    ):
                        raise StaleBinding("预核验身份或封存结果不一致")
                await archive_account(db, old)
                await db.flush()
                live = publications = False
            # 抖音不同主页标识可能对应同一数字身份。与普通绑定、换绑共用检查。
            if platform == "douyin" and await db.scalar(
                select(PlatformAccount.id).where(
                    PlatformAccount.platform == platform,
                    PlatformAccount.archived_at.is_(None),
                    PlatformAccount.platform_user_id == uid,
                )
            ):
                raise StaleBinding("该账号已绑定，请重新核对归属")
            account = PlatformAccount(
                creator_id=creator_id,
                platform=platform,
                external_uid=external,
                profile=identity.profile,
                platform_user_id=uid if platform == "douyin" else None,
                live_enabled=live,
                publication_enabled=publications,
            )
            db.add(account)
            await db.flush()
            db.add(
                AuditLog(
                    actor="local",
                    operation="account.created",
                    object_id=account.id,
                    changes={"replaces": str(replacement.account_id)} if replacement else {},
                )
            )
            if command:
                command.record(db, account)
            await bump_creator(db, creator_id)
            account_id = account.id
        # 账号先单独提交。房间缺失或状态异常不回滚身份。
        await self._refresh(account_id, 0, None, identity)
        return account_id

    async def refresh(
        self, account_id: UUID, revision: int, command: Refresh | None = None
    ) -> Observation:
        return await self._refresh(account_id, revision, command, None)

    async def _refresh(
        self,
        account_id: UUID,
        revision: int,
        command: Refresh | None,
        initial: ProfileIdentity | None,
    ) -> Observation:
        async with self._db.session() as db:
            account = await db.scalar(
                select(PlatformAccount)
                .join(Creator)
                .where(
                    PlatformAccount.id == account_id,
                    PlatformAccount.archived_at.is_(None),
                    Creator.active,
                    Creator.archived_at.is_(None),
                )
            )
            if not account:
                raise LookupError("账号不存在或已停用")
            if account.room_binding_revision != revision:
                raise StaleBinding("账号版本冲突")
            if command and not can_edit_room(account):
                raise ValueError("直播间已自动绑定或正在解析")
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
                candidate = account.room_id
                if candidate is None:
                    # 首次绑定已核验空间；没有直播入口也无需再读一次。
                    if initial is None:
                        identity = await self._sessions.request(
                            platform,
                            lease,
                            lambda state: self._adapter.profile_identity(
                                "bilibili", external, state
                            ),
                        )
                    else:
                        identity = initial
                    if identity.uid != external:
                        raise OSError("空间身份未确认")
                    candidate = identity.bilibili_candidate
                room_id = decimal_id(candidate)
                if room_id:
                    data = await self._sessions.request(
                        platform, lease, lambda state: self._adapter.bilibili_room(room_id, state)
                    )
                    expected = None if account.room_id_source == "MANUAL" else account.room_id
                    result = bilibili_room(data, external, expected_room_id=expected)
                else:
                    result = Observation(error="ROOM_UNKNOWN")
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
                    PlatformAccount.archived_at.is_(None),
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
            elif row.room_id_source == "MANUAL":
                # 无归属确认的结果不能覆盖用户填写的长期标识。
                row.room_binding_state = "UNRESOLVED"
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


async def change_live(db: AsyncSession, creator_id: UUID, account_id: UUID | None) -> None:
    """持有博主行锁时执行，账号归属校验先于旧平台停用。"""
    row = None
    if account_id is not None:
        row = await db.scalar(
            select(PlatformAccount)
            .where(
                PlatformAccount.id == account_id,
                PlatformAccount.creator_id == creator_id,
                PlatformAccount.archived_at.is_(None),
            )
            .with_for_update()
        )
        if not row:
            raise LookupError("账号不属于当前博主")
    if row is None:
        await release_monitor(db, creator_id, preserve_closing=True)
    else:
        others = (
            await db.scalars(
                select(PlatformAccount)
                .where(
                    PlatformAccount.creator_id == creator_id,
                    PlatformAccount.live_enabled,
                    PlatformAccount.id != row.id,
                )
                .with_for_update()
            )
        ).all()
        for other in others:
            await release_monitor(db, creator_id, other.id, preserve_closing=True)
        if row.live_enabled and not others:
            return
    filters = [PlatformAccount.creator_id == creator_id, PlatformAccount.live_enabled]
    if row is not None:
        filters.append(PlatformAccount.id != row.id)
    await db.execute(
        update(PlatformAccount)
        .where(*filters)
        .values(live_enabled=False, room_binding_revision=PlatformAccount.room_binding_revision + 1)
    )
    if row is not None and not row.live_enabled:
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


async def set_account_live(db: AsyncSession, row: PlatformAccount, enabled: bool) -> None:
    """持有博主和账号锁，独立修改一个平台的直播监控。"""
    if row.live_enabled == enabled:
        return
    if not enabled:
        await release_monitor(db, row.creator_id, row.id, preserve_closing=True)
    row.live_enabled = enabled
    row.room_binding_revision += 1
    await bump_creator(db, row.creator_id)
    db.add(
        AuditLog(
            actor="local",
            operation="account.live_monitor",
            object_id=row.id,
            changes={"creator_id": str(row.creator_id), "live_enabled": enabled},
        )
    )
