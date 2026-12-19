"""会话只读投影，供查询与 SSE 重建快照共用。"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from typing import Annotated, Any, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime, BaseModel, BeforeValidator, Field
from sqlalchemy import Select, Text, and_, case, cast, func, select, true, tuple_
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.binding import public_nickname
from finintel.collection.live_sessions import NOT_RECORDED
from finintel.db.models import (
    Creator,
    LiveSession,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    RecordingLease,
    RecordingRun,
    ResourceRevision,
    Task,
)
from finintel.db.session import Database
from finintel.history import live_delete_blocker, visible
from finintel.live_documents import mount_documents
from finintel.recording.live_hls import published_tail


class LiveMonitor(BaseModel):
    account_id: UUID
    creator_id: UUID
    name: str
    platform_nickname: Annotated[str | None, BeforeValidator(public_nickname)] = None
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
                    platform_nickname=(account.profile or {}).get("nickname"),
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
    platform_nickname: Annotated[str | None, BeforeValidator(public_nickname)] = None
    title: str | None = None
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
    recording_stop_reason: (
        Literal[
            "NETWORK",
            "TIMEOUT",
            "STREAM_ENDED",
            "STATUS_STALE",
            "AUTH_UNKNOWN",
            "AUTH_BLOCKED",
            "OFFLINE",
            "TARGET_CHANGED",
            "MANUAL",
            "PERMISSION_DENIED",
            "PRECHECK",
            "STORAGE",
            "FAILURE",
        ]
        | None
    ) = None
    reconnect_attempt: int = Field(default=0, ge=0, le=3)
    recording_estimate_ms: int | None = Field(default=None, ge=0)
    lag_ms: int | None = None
    revision: int = Field(ge=0)
    detected_at: AwareDatetime


class SessionDetail(SessionView):
    delete_blocker: str | None


class SessionPage(BaseModel):
    items: list[SessionView]
    next_cursor: str | None


def session_query() -> Select[*tuple[Any, ...]]:
    latest = (
        select(
            RecordingRun.state,
            RecordingRun.process_info["stop_reason"].astext.label("stop_reason"),
            RecordingRun.process_info["manual_stop"].astext.label("manual_stop"),
            RecordingRun.process_info["reconnect_attempt"].astext.label("attempt"),
            RecordingRun.started_at,
            RecordingRun.ended_at,
            RecordingRun.process_info["start_ms"].astext.label("origin"),
            RecordingRun.process_info["last_end_ms"].astext.label("checkpoint"),
            RecordingRun.process_info["continuous"].label("continuous"),
            RecordingRun.process_info["hls_tail"].label("hls_tail"),
            RecordingLease.heartbeat_at,
            RecordingLease.expires_at,
            select(MediaSegment.id)
            .where(MediaSegment.run_id == RecordingRun.id, MediaSegment.track == "video")
            .correlate(RecordingRun)
            .exists()
            .label("registered"),
        )
        .outerjoin(
            RecordingLease,
            and_(
                RecordingLease.session_id == RecordingRun.session_id,
                RecordingLease.fence == RecordingRun.fence,
                RecordingLease.owner_id == cast(RecordingRun.id, Text),
            ),
        )
        .where(RecordingRun.session_id == LiveSession.id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
        .correlate(LiveSession)
        .lateral()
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
            PlatformAccount.profile["nickname"].label("platform_nickname"),
            LiveSession.platform_title.label("title"),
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
            func.coalesce(latest.c.state, NOT_RECORDED).label("recording_state"),
            case(
                (latest.c.manual_stop == "true", "MANUAL"),
                (latest.c.state == "PERMISSION_REVIEW", "PERMISSION_DENIED"),
                (
                    latest.c.stop_reason.in_(
                        (
                            "NETWORK",
                            "TIMEOUT",
                            "STREAM_ENDED",
                            "STATUS_STALE",
                            "AUTH_UNKNOWN",
                            "AUTH_BLOCKED",
                            "OFFLINE",
                            "TARGET_CHANGED",
                            "MANUAL",
                            "PERMISSION_DENIED",
                            "PRECHECK",
                            "STORAGE",
                            "FAILURE",
                        )
                    ),
                    latest.c.stop_reason,
                ),
            ).label("recording_stop_reason"),
            case((latest.c.attempt.in_(("1", "2", "3")), latest.c.attempt), else_="0").label(
                "reconnect_attempt"
            ),
            latest.c.started_at.label("run_started"),
            latest.c.ended_at.label("run_ended"),
            latest.c.origin,
            latest.c.checkpoint,
            latest.c.continuous,
            latest.c.hls_tail,
            latest.c.registered,
            latest.c.heartbeat_at,
            latest.c.expires_at,
            func.statement_timestamp().label("sampled"),
            LiveSession.started_at,
            LiveSession.ended_at,
            func.coalesce(duration, 0).label("recorded_ms"),
            func.coalesce(ResourceRevision.revision, 0).label("revision"),
            LiveSession.detected_at,
        )
        .where(visible("live", LiveSession.id))
        .select_from(LiveSession)
        .outerjoin(latest, true())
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


def detail_query(session_id: UUID) -> Select[*tuple[Any, ...]]:
    # 只在详情按内容索引读取任务状态，避免列表和快照逐场扫描所有分片。
    states = (
        select(func.array_agg(Task.state.distinct()))
        .where(
            Task.content_id == LiveSession.content_id,
            Task.kind.in_(("live_segment.asr", "live_segment.correct", "timeline.delta")),
        )
        .correlate(LiveSession)
        .scalar_subquery()
    )
    return (
        session_query()
        .add_columns(states.label("document_states"))
        .where(LiveSession.id == session_id)
    )


def document_state(states: list[str]) -> str:
    """汇总已登记的任务。某段失败不代表整份文稿失败。"""
    observed = set(states) - {"CANCELLED"}
    if "RUNNING" in observed:
        return "RUNNING"
    if observed & {
        "PENDING",
        "QUEUED",
        "WAITING_DEPENDENCY",
        "WAITING_BUDGET",
        "WAITING_AUTH",
        "RETRY_WAITING",
    }:
        return "PENDING"
    if "PARTIAL_SUCCESS" in observed or {"SUCCESS", "FAILED"} <= observed:
        return "PARTIAL_SUCCESS"
    if observed == {"FAILED"}:
        return "FAILED"
    if observed == {"SUCCESS"}:
        return "SUCCESS"
    return "UNKNOWN"


async def sessions(db: AsyncSession, query: Select[*tuple[Any, ...]]) -> list[SessionView]:
    result = []
    for row in (await db.execute(query)).mappings():
        view = SessionView.model_validate(row)
        if row.get("document_states"):
            view.ai_state = document_state(row["document_states"])
        if (
            view.recording_state in ("RECORDING", "STOPPING")
            and row["run_ended"] is None
            and not row["registered"]
        ):
            apply_progress(
                view,
                origin=row["origin"],
                checkpoint=row["checkpoint"],
                started=row["run_started"],
                heartbeat=row["heartbeat_at"],
                expires=row["expires_at"],
                sampled=row["sampled"],
                continuous=row["continuous"] is True,
                tail=row["hls_tail"],
            )
        result.append(view)
    return result


def apply_progress(
    view: SessionView,
    *,
    origin: str | None,
    checkpoint: str | None,
    started: datetime,
    heartbeat: datetime | None,
    expires: datetime | None,
    sampled: datetime,
    continuous: bool = False,
    tail: object = None,
) -> None:
    """滚动清单的端点是场次偏移。只加本次进流部分，不能把断流或上次录制算进去。"""
    if not origin or not origin.isdecimal() or len(origin) > 18:
        return
    confirmed = 0
    if checkpoint is not None:
        if not checkpoint.isdecimal() or len(checkpoint) > 18 or int(checkpoint) < int(origin):
            return
        confirmed = int(checkpoint) - int(origin)
    view.recorded_ms += confirmed
    if (
        view.recording_state != "RECORDING"
        or view.session_state != "ACTIVE"
        or view.platform_state != "LIVE"
        or not heartbeat
        or not expires
        or expires <= sampled
        or sampled - heartbeat > timedelta(seconds=12)
    ):
        return
    if continuous:
        # 连续录制采用逐片发布的真实媒体边界，不把取流预检耗时计入估算。
        # 批量确认值仍以不可变清单为准，尾片仅为播放器和计时提供进度。
        end = int(origin) + confirmed
        parts = published_tail(tail, end, int(origin))
        if parts is None:
            return
        if parts:
            end = parts[-1][1]
        if end > int(origin):
            view.recording_estimate_ms = view.recorded_ms + min(
                35_000, end - int(origin) - confirmed
            )
        return
    # 兼容旧试录。心跳并不证明媒体仍在增长。
    elapsed = int((sampled - started).total_seconds() * 1000)
    if 0 <= elapsed < confirmed + 35_000:
        view.recording_estimate_ms = view.recorded_ms + max(0, elapsed - confirmed)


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
    async def get_live(session_id: UUID) -> SessionDetail:
        async with database.session() as db:
            rows = await sessions(db, detail_query(session_id))
            if not rows:
                raise HTTPException(404, "未找到直播会话")
            view = rows[0]
            blocker = await live_delete_blocker(db, view.id, view.content_id, view.session_state)
            return SessionDetail(**view.model_dump(), delete_blocker=blocker)

    mount_documents(router, database)
    return router
