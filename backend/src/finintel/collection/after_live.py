"""ADR-067。所有写操作持有博主行锁，与直播结束和人工修改串行。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, Text, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.creator_events import bump_creator
from finintel.collection.creator_models import AfterLive
from finintel.db.models import (
    AuditLog,
    Creator,
    LiveSession,
    MonitorCursor,
    PlatformAccount,
    Setting,
)


def key(owner: UUID) -> str:
    return f"creator.after_live.{owner}"


async def pending(db: AsyncSession, owner: UUID) -> Setting | None:
    return await db.scalar(select(Setting).where(Setting.key == key(owner)))


def monitor_offline() -> ColumnElement[bool]:
    """与监控页一致，只认当前绑定最近一次有效的未开播观测。关联外层 LiveSession。"""
    return (
        select(MonitorCursor.id)
        .join(PlatformAccount, PlatformAccount.id == MonitorCursor.account_id)
        .where(
            PlatformAccount.id == LiveSession.account_id,
            MonitorCursor.kind == "live",
            MonitorCursor.state == "OFFLINE",
            MonitorCursor.cursor_data["revision"].astext
            == PlatformAccount.room_binding_revision.cast(Text),
            MonitorCursor.cursor_data["reason"].astext.is_(None),
            MonitorCursor.last_success_at >= datetime.now(UTC) - timedelta(seconds=75),
        )
        .correlate(LiveSession)
        .exists()
    )


def closing_monitor() -> ColumnElement[bool]:
    """当前场次已经进入自然下播确认或封存。"""
    return or_(LiveSession.state.in_(("SUSPECT_END", "FINALIZING")), monitor_offline())


async def tracked(
    db: AsyncSession, owner: UUID, session_id: UUID | None = None
) -> LiveSession | None:
    query = (
        select(LiveSession)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .outerjoin(
            MonitorCursor,
            (MonitorCursor.account_id == PlatformAccount.id) & (MonitorCursor.kind == "live"),
        )
        .where(
            LiveSession.creator_id == owner,
            LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
            LiveSession.ended_at.is_(None),
            PlatformAccount.live_enabled,
            PlatformAccount.archived_at.is_(None),
            or_(
                closing_monitor(),
                MonitorCursor.cursor_data["session_id"].astext == LiveSession.id.cast(Text),
            ),
        )
    )
    if session_id is not None:
        query = query.where(LiveSession.id == session_id)
    return await db.scalar(query.order_by(LiveSession.detected_at, LiveSession.id).limit(1))


async def target_account(db: AsyncSession, owner: UUID, target: UUID) -> PlatformAccount | None:
    return await db.scalar(
        select(PlatformAccount)
        .where(
            PlatformAccount.id == target,
            PlatformAccount.creator_id == owner,
            PlatformAccount.archived_at.is_(None),
            PlatformAccount.live_enabled.is_(False),
        )
        .with_for_update()
    )


async def discard(db: AsyncSession, owner: UUID, account_id: UUID | None = None) -> None:
    """立即操作优先。调用方负责递增博主版本。"""
    row = await pending(db, owner)
    source = None
    if row and account_id:
        source = await db.scalar(
            select(LiveSession.account_id).where(
                LiveSession.id == UUID(str(row.value["session_id"]))
            )
        )
    if row and (
        not account_id or source == account_id or row.value.get("target_id") == str(account_id)
    ):
        target_unavailable = account_id is not None and row.value.get("target_id") == str(
            account_id
        )
        db.add(
            AuditLog(
                created_at=datetime.now(UTC),
                actor="local",
                operation="after_live.expired" if target_unavailable else "after_live.cancelled",
                object_id=owner,
                changes={**row.value, "reason": "target_unavailable"}
                if target_unavailable
                else row.value,
            )
        )
        await db.delete(row)


async def configure(db: AsyncSession, owner: Creator, command: AfterLive) -> None:
    row = await pending(db, owner.id)
    if command.action == "cancel":
        if not row or row.value["session_id"] != str(command.session_id):
            raise ValueError("待执行操作已变化，请刷新")
        await discard(db, owner.id)
    else:
        live = await tracked(db, owner.id, command.session_id)
        if not owner.active or not live or live.id != command.session_id:
            raise ValueError("当前直播场次已变化，请刷新")
        if row:
            raise ValueError("已有待执行操作，请先撤销")
        if command.target_id and not await target_account(db, owner.id, command.target_id):
            raise ValueError("请选择该博主的其他有效平台账号")
        value = command.model_dump(mode="json")
        db.add(Setting(key=key(owner.id), value=value))
        db.add(
            AuditLog(
                created_at=datetime.now(UTC),
                actor="local",
                operation="after_live.scheduled",
                object_id=owner.id,
                changes=value,
            )
        )
    await bump_creator(db, owner.id)


async def apply_after_live(
    db: AsyncSession, owner: Creator, source: PlatformAccount, live: LiveSession
) -> bool:
    """仅由监听事务在确认结束后调用。返回是否应停止原平台的后续建场。"""
    if live.state != "CLOSED" or live.account_id != source.id or live.creator_id != owner.id:
        return False
    row = await pending(db, owner.id)
    if not row:
        return False
    action = AfterLive.model_validate(row.value)
    if action.action == "deactivate":
        # 停用整位博主须等所有平台的活动场次自然结束，不能截断另一平台。
        if await db.scalar(
            select(LiveSession.id)
            .where(
                LiveSession.creator_id == owner.id,
                LiveSession.id != live.id,
                LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
            )
            .limit(1)
        ):
            return False
    elif action.session_id != live.id:
        return False
    target = await target_account(db, owner.id, action.target_id) if action.target_id else None
    valid = (
        (action.session_id == live.id or action.action == "deactivate")
        and owner.active
        and source.live_enabled
        and action.action != "cancel"
        and (action.action != "switch" or target is not None)
    )
    if valid:
        if action.action == "deactivate":
            owner.active = False
            await db.execute(
                update(PlatformAccount)
                .where(
                    PlatformAccount.creator_id == owner.id,
                    PlatformAccount.live_enabled,
                )
                .values(room_binding_revision=PlatformAccount.room_binding_revision + 1)
            )
        else:
            source.room_binding_revision += 1
            source.live_enabled = False
            if target:
                target.live_enabled = True
                target.room_binding_revision += 1
    db.add(
        AuditLog(
            created_at=datetime.now(UTC),
            actor="collector",
            operation="after_live.applied" if valid else "after_live.expired",
            object_id=owner.id,
            changes=row.value
            if valid
            else {
                **row.value,
                "reason": "target_unavailable"
                if action.target_id and not target
                else "state_changed",
            },
        )
    )
    await db.delete(row)
    await bump_creator(db, owner.id)
    return valid
