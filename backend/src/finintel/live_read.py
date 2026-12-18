"""会话只读投影，供查询与 SSE 重建快照共用。"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import Select, Text, and_, case, cast, func, select, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.live_sessions import NOT_RECORDED
from finintel.db.models import (
    Creator,
    LiveSession,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    RecordingRun,
    ResourceRevision,
)
from finintel.db.session import Database
from finintel.live_documents import mount_documents


class LiveMonitor(BaseModel):
    account_id: UUID
    creator_id: UUID
    name: str
    platform: Literal["bilibili", "douyin"]
    state: Literal["LIVE", "OFFLINE", "UNKNOWN"]
    reason: (
        Literal["PENDING", "STALE", "AUTH", "BINDING", "LIMITED", "VERIFY", "ERROR", "PAUSED"]
        | None
    )
    checked_at: AwareDatetime | None
    last_success_at: AwareDatetime | None
    next_poll_at: AwareDatetime | None


class LiveMonitorPage(BaseModel):
    items: list[LiveMonitor]


async def monitor_page(db: AsyncSession) -> LiveMonitorPage:
    rows = await db.execute(
        select(PlatformAccount, Creator.name, MonitorCursor)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .outerjoin(
            MonitorCursor,
            and_(MonitorCursor.account_id == PlatformAccount.id, MonitorCursor.kind == "live"),
        )
        .where(Creator.active, Creator.archived_at.is_(None), PlatformAccount.live_enabled)
        .order_by(Creator.name, PlatformAccount.id)
    )
    items = []
    now = datetime.now(UTC)
    for account, name, saved in rows:
        cursor: MonitorCursor | None = saved
        if cursor and cursor.cursor_data.get("revision") != account.room_binding_revision:
            cursor = None
        data = cursor.cursor_data if cursor else {}
        reason = data.get("reason") if cursor else "PENDING"
        if (
            cursor
            and not reason
            and (not cursor.last_success_at or cursor.last_success_at < now - timedelta(seconds=75))
        ):
            reason = "STALE"
        items.append(
            LiveMonitor.model_validate(
                dict(
                    account_id=account.id,
                    creator_id=account.creator_id,
                    name=name,
                    platform=account.platform,
                    state=cursor.state if cursor and not reason else "UNKNOWN",
                    reason=reason,
                    checked_at=data.get("checked"),
                    last_success_at=cursor.last_success_at if cursor else None,
                    next_poll_at=cursor.next_poll_at if cursor else None,
                )
            )
        )
    return LiveMonitorPage(items=items)


class SessionView(BaseModel):
    id: UUID
    creator_id: UUID
    creator_name: str
    avatar_account_id: UUID | None
    content_id: UUID
    platform: Literal["bilibili", "douyin"]
    platform_state: Literal["LIVE", "OFFLINE", "UNKNOWN"]
    session_state: str
    recording_state: str
    ai_state: str = "UNKNOWN"
    started_at: AwareDatetime | None
    ended_at: AwareDatetime | None
    recorded_ms: int = Field(ge=0)
    lag_ms: int | None = None
    revision: int = Field(ge=0)
    detected_at: AwareDatetime


class SessionPage(BaseModel):
    items: list[SessionView]
    next_cursor: str | None


def session_query() -> Select[*tuple[Any, ...]]:
    latest = (
        select(RecordingRun.state)
        .where(RecordingRun.session_id == LiveSession.id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
        .scalar_subquery()
    )
    # 仅统计已登记的视频段，排除并行音轨和断流等待时间。
    duration = (
        select(func.sum(MediaSegment.end_ms - MediaSegment.start_ms))
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .where(RecordingRun.session_id == LiveSession.id, MediaSegment.track == "video")
        .scalar_subquery()
    )
    return (
        select(
            LiveSession.id,
            LiveSession.creator_id,
            Creator.name.label("creator_name"),
            # 历史场次只认原绑定，关闭监控本身不解除绑定。
            case(
                (
                    and_(
                        Creator.active,
                        Creator.archived_at.is_(None),
                        PlatformAccount.archived_at.is_(None),
                    ),
                    LiveSession.account_id,
                )
            ).label("avatar_account_id"),
            LiveSession.content_id,
            PlatformAccount.platform,
            LiveSession.platform_state,
            LiveSession.state.label("session_state"),
            func.coalesce(latest, NOT_RECORDED).label("recording_state"),
            LiveSession.started_at,
            LiveSession.ended_at,
            func.coalesce(duration, 0).label("recorded_ms"),
            func.coalesce(ResourceRevision.revision, 0).label("revision"),
            LiveSession.detected_at,
        )
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .join(Creator, Creator.id == LiveSession.creator_id)
        .outerjoin(
            ResourceRevision,
            and_(
                ResourceRevision.resource_type == "live_session",
                ResourceRevision.resource_key == cast(LiveSession.id, Text),
            ),
        )
        .order_by(LiveSession.detected_at.desc(), LiveSession.id.desc())
    )


async def sessions(db: AsyncSession, query: Select[*tuple[Any, ...]]) -> list[SessionView]:
    return [SessionView.model_validate(row) for row in (await db.execute(query)).mappings()]


def build_live_router(
    database: Database, require_session: Callable[..., Awaitable[Any]]
) -> APIRouter:
    router = APIRouter(tags=["live"], dependencies=[Depends(require_session)])

    @router.get("/live-monitors", operation_id="listLiveMonitors")
    async def list_monitors() -> LiveMonitorPage:
        async with database.session() as db:
            return await monitor_page(db)

    @router.get("/live-sessions", operation_id="listLive")
    async def list_live(
        creator_id: UUID | None = None,
        since: Annotated[AwareDatetime | None, Query(alias="from")] = None,
        to: AwareDatetime | None = None,
        limit: Annotated[int, Query(ge=1, le=100)] = 50,
        cursor: UUID | None = None,
    ) -> SessionPage:
        query = session_query()
        if since and to and since >= to:
            raise HTTPException(422, "时间范围无效")
        if creator_id:
            query = query.where(LiveSession.creator_id == creator_id)
        if since:
            query = query.where(LiveSession.detected_at >= since)
        if to:
            query = query.where(LiveSession.detected_at < to)
        async with database.session() as db:
            if cursor:
                detected = await db.scalar(
                    select(LiveSession.detected_at).where(LiveSession.id == cursor)
                )
                if detected is None:
                    raise HTTPException(422, "直播分页游标失效")
                query = query.where(
                    tuple_(LiveSession.detected_at, LiveSession.id) < (detected, cursor)
                )
            rows = await sessions(db, query.limit(limit + 1))
        return SessionPage(
            items=rows[:limit], next_cursor=str(rows[limit - 1].id) if len(rows) > limit else None
        )

    @router.get("/live-sessions/{session_id}", operation_id="getLive")
    async def get_live(session_id: UUID) -> SessionView:
        async with database.session() as db:
            rows = await sessions(db, session_query().where(LiveSession.id == session_id))
        if not rows:
            raise HTTPException(404, "未找到直播会话")
        return rows[0]

    mount_documents(router, database)
    return router
