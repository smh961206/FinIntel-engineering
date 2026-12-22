"""列表、详情和 SSE 快照共用同一条投影查询。"""

from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from sqlalchemy import Select, Text, and_, cast, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.after_live import closing_monitor, monitor_offline
from finintel.collection.binding import account_view
from finintel.collection.creator_models import AccountView, AfterLiveEvent, CreatorView
from finintel.collection.live_control import OPEN
from finintel.collection.rooms import Live
from finintel.db.base import JsonObject
from finintel.db.models import (
    AuditLog,
    Creator,
    LiveSession,
    MonitorCursor,
    PlatformAccount,
    RecordingRun,
    ResourceRevision,
    Setting,
)


def creator_query() -> Select[UUID, str, bool, datetime, str, int, JsonObject, UUID]:
    return (
        select(
            Creator.id,
            Creator.name,
            Creator.active,
            Creator.created_at,
            select(func.min(PlatformAccount.platform))
            .where(PlatformAccount.creator_id == Creator.id, PlatformAccount.live_enabled)
            .correlate(Creator)
            .scalar_subquery()
            .label("live_platform"),
            func.coalesce(ResourceRevision.revision, 0).label("revision"),
            Setting.value.label("after_live"),
            select(LiveSession.id)
            .where(
                LiveSession.creator_id == Creator.id, LiveSession.state.in_(OPEN), closing_monitor()
            )
            .order_by(LiveSession.detected_at, LiveSession.id)
            .limit(1)
            .correlate(Creator)
            .scalar_subquery()
            .label("closing_session_id"),
        )
        .outerjoin(
            ResourceRevision,
            and_(
                ResourceRevision.resource_type == "creator",
                ResourceRevision.resource_key == cast(Creator.id, Text),
            ),
        )
        .outerjoin(Setting, Setting.key == "creator.after_live." + cast(Creator.id, Text))
        .where(Creator.archived_at.is_(None))
    )


async def account_views(db: AsyncSession, rows: Sequence[PlatformAccount]) -> list[AccountView]:
    """本页批量取最近检查。更改监控设置也会增加版本，但不改变检查结果。"""
    checked = {row.id: row.room_binding_revision for row in rows if row.room_checked_at}
    statuses: dict[UUID, Live] = {}
    if checked:
        revision = AuditLog.changes["revision"]
        query = (
            select(AuditLog.object_id, revision, AuditLog.changes["status"])
            .where(
                AuditLog.operation == "account.room_checked", AuditLog.object_id.in_(checked.keys())
            )
            .ext(distinct_on(AuditLog.object_id))
            .order_by(AuditLog.object_id, revision.desc())
        )
        for key, version, status in await db.execute(query):
            # 两次查询间若出现更新，不把未来的检查结果配到旧地址和时间上。
            if key and type(version) is int and 0 < version <= checked[key]:
                if status == "LIVE":
                    statuses[key] = "LIVE"
                elif status == "OFFLINE":
                    statuses[key] = "OFFLINE"
    pairs = await db.execute(
        select(LiveSession.account_id, LiveSession.id)
        .join(RecordingRun, RecordingRun.session_id == LiveSession.id)
        .where(
            LiveSession.account_id.in_([row.id for row in rows]),
            RecordingRun.ended_at.is_(None),
            LiveSession.state.in_(OPEN),
            ~monitor_offline(),
        )
    )
    active = {key: session_id for key, session_id in pairs}
    tracked = await db.execute(
        select(LiveSession.account_id, LiveSession.id, closing_monitor())
        .outerjoin(
            MonitorCursor,
            and_(MonitorCursor.account_id == LiveSession.account_id, MonitorCursor.kind == "live"),
        )
        .where(
            LiveSession.account_id.in_([row.id for row in rows]),
            LiveSession.state.in_(OPEN),
            LiveSession.ended_at.is_(None),
            closing_monitor()
            | (MonitorCursor.cursor_data["session_id"].astext == cast(LiveSession.id, Text)),
        )
    )
    sessions = {account_id: (session_id, closing) for account_id, session_id, closing in tracked}
    views = [account_view(row, statuses.get(row.id, "UNKNOWN")) for row in rows]
    for view in views:
        view.recording_session_id = active.get(view.id)
        if view.live_enabled and view.id in sessions:
            session_id, closing = sessions[view.id]
            view.active_session_id = session_id
            view.closing_session_id = session_id if closing else None
    return views


AFTER_LIVE_EVENTS = (
    "after_live.scheduled",
    "after_live.cancelled",
    "after_live.applied",
    "after_live.expired",
)


async def load_history(
    db: AsyncSession, creators: Mapping[UUID, CreatorView], *, detail: bool = False
) -> None:
    """仅投影下播操作的白名单字段。列表按博主批量取最新一条。"""
    if not creators:
        return
    query = (
        select(AuditLog)
        .where(
            AuditLog.object_id.in_(creators.keys()),
            AuditLog.operation.in_(AFTER_LIVE_EVENTS),
        )
        .order_by(AuditLog.object_id, AuditLog.created_at.desc(), AuditLog.id.desc())
    )
    query = query.limit(20) if detail else query.ext(distinct_on(AuditLog.object_id))
    entries = list(await db.scalars(query))
    session_ids = {UUID(str(entry.changes["session_id"])) for entry in entries}
    platforms: dict[UUID, str] = {}
    if session_ids:
        rows = await db.execute(
            select(LiveSession.id, PlatformAccount.platform)
            .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
            .where(LiveSession.id.in_(session_ids))
        )
        platforms = {session_id: platform for session_id, platform in rows.all()}
    for entry in entries:
        assert entry.object_id
        status = entry.operation.split(".")[1]
        session_id = UUID(str(entry.changes["session_id"]))
        creators[entry.object_id].after_live_history.append(
            AfterLiveEvent.model_validate(
                {
                    "id": entry.id,
                    "at": entry.created_at,
                    "status": status,
                    "session_id": session_id,
                    "action": entry.changes["action"],
                    "target_id": entry.changes.get("target_id"),
                    "platform": platforms.get(session_id),
                    "reason": entry.changes.get("reason", "state_changed")
                    if status == "expired"
                    else None,
                }
            )
        )
