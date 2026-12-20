"""ADR-063：在监听事务内管理已核验、未录制或已完成试录的场次。"""

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.after_live import apply_after_live
from finintel.collection.bili_next import NextBili
from finintel.collection.rooms import Observation
from finintel.db.base import JsonObject
from finintel.db.models import (
    AuditLog,
    Content,
    Creator,
    LiveSession,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    RecordingRun,
    ResourceRevision,
)
from finintel.recording.session import Session
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic

NOT_RECORDED = "NOT_RECORDED"


async def fill_title(
    db: AsyncSession, live: LiveSession, owner: Creator, title: str | None
) -> None:
    if not title or live.platform_title is not None:
        return
    live.platform_title = title
    # 只替换本任务生成的旧占位标题，保留已有内容标题的其他编辑。
    await db.execute(
        update(Content)
        .where(Content.id == live.content_id, Content.title == f"{owner.name}的直播")
        .values(title=title)
    )


async def notify_session(
    db: AsyncSession, live: LiveSession, at: datetime, *, control: bool = False
) -> None:
    key = str(live.id)
    version = await db.get(ResourceRevision, ("live_session", key))
    if version is None:
        db.add(ResourceRevision(resource_type="live_session", resource_key=key, revision=1))
    else:
        version.revision += 1
        version.updated_at = at
    if control:
        topic = EventTopic.LIVE_RECORDING_UPDATED
    elif live.state == "CLOSED":
        topic = EventTopic.LIVE_ENDED
    elif version is None:
        topic = EventTopic.LIVE_STARTED
    else:
        # 已打开场次的平台状态变化（ACTIVE → SUSPECT_END/UNKNOWN）也必须
        # 推动详情刷新。此前只在资源版本加一而不发布事件，页面持有旧的
        # platform=LIVE/session=ACTIVE，却已收到运行 STOPPED，造成下播确认
        # 期间误显“直播中但未录制”。事件只承载既定投影，不修改原始事实。
        topic = EventTopic.LIVE_RECORDING_UPDATED
    recording_state = (
        await db.scalar(
            select(RecordingRun.state)
            .where(RecordingRun.session_id == live.id)
            .order_by(RecordingRun.run_no.desc())
        )
        or NOT_RECORDED
    )
    duration = (
        await db.scalar(
            select(func.sum(MediaSegment.end_ms - MediaSegment.start_ms))
            .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
            .where(RecordingRun.session_id == live.id, MediaSegment.track == "video")
        )
        if recording_state != NOT_RECORDED
        else 0
    )
    await DomainEventWriter().append(
        db,
        topic=topic,
        object_id=live.id,
        payload={
            "session_id": live.id,
            "recording_state": recording_state,
            "session_state": live.state,
            "recorded_ms": duration or 0,
        },
    )


async def reject_old_session(db: AsyncSession, account: PlatformAccount, key: str) -> bool:
    """仅允许恢复最后一次由用户中断的同一抖音场次。调用方持有博主锁。"""
    prior = await db.scalar(
        select(LiveSession).where(
            LiveSession.account_id == account.id, LiveSession.external_session_key == key
        )
    )
    if not prior or prior.state not in ("CLOSED", "INTERRUPTED"):
        return False
    if prior.state == "CLOSED":
        return True
    newer = await db.scalar(
        select(LiveSession.id).where(
            LiveSession.creator_id == account.creator_id,
            LiveSession.id != prior.id,
            (LiveSession.detected_at >= prior.detected_at)
            | LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
        )
    )
    return bool(
        newer
        or not await db.scalar(
            select(AuditLog.id).where(
                AuditLog.operation == "live.monitor_interrupted", AuditLog.object_id == prior.id
            )
        )
    )


async def observe_session(
    db: AsyncSession,
    owner: Creator,
    account: PlatformAccount,
    cursor: MonitorCursor,
    result: Observation,
    now: datetime,
    *,
    reservation: NextBili | None = None,
) -> JsonObject:
    """调用方已锁定博主、账号和游标。仅复用同账号的未结束会话。"""
    prior = cursor.cursor_data
    live = await db.scalar(
        select(LiveSession)
        .where(
            LiveSession.creator_id == owner.id,
            LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
        )
        .with_for_update()
    )
    room = account.room_id if account.platform == "bilibili" else account.web_rid
    single = result.provider_room_id
    if live:
        if (
            result.status == "LIVE"
            and result.title
            and live.platform_title is None
            and live.account_id == account.id
            and prior.get("session_id") == str(live.id)
            and live.state == "ACTIVE"
            and live.ended_at is None
            and live.external_session_key == single
            and live.room_id == room
        ):
            await fill_title(db, live, owner, result.title)
            await notify_session(db, live, now, control=True)
        if (
            live.account_id == account.id
            and prior.get("session_id") == str(live.id)
            and await db.scalar(
                select(RecordingRun.id).where(
                    RecordingRun.session_id == live.id,
                    RecordingRun.ended_at.is_(None),
                    RecordingRun.process_info["continued_from"].astext.is_not(None)
                    | RecordingRun.process_info.contains({"continuous": True, "synthetic": False}),
                )
            )
        ):
            # 录制协程先排空仍在送达的媒体。连续官方离线证据仍按采样时间累计，
            # 未知或恢复 LIVE 清零；封存后会话可以沿用已达到的确认窗口。
            since = None
            if result.status == "OFFLINE":
                old = prior.get("offline_since")
                if (
                    cursor.state == "OFFLINE"
                    and prior.get("revision") == account.room_binding_revision
                    and cursor.last_success_at
                    and now - cursor.last_success_at <= timedelta(seconds=75)
                    and isinstance(old, str)
                ):
                    since = old
                else:
                    since = now.isoformat()
            if since is not None:
                return {"session_id": str(live.id), "offline_since": since}
            return {"session_id": str(live.id)}
        if (
            live.account_id != account.id
            or prior.get("session_id") != str(live.id)
            or live.state == "FINALIZING"
            or live.ended_at is not None
            or await db.scalar(
                select(RecordingRun.id).where(
                    RecordingRun.session_id == live.id,
                    (
                        RecordingRun.ended_at.is_(None)
                        | ~RecordingRun.process_info.contains({"synthetic": False})
                    ),
                )
            )
        ):
            # 不替其他流程封存会话或结束已有录制。
            return {}
        previous = datetime.fromisoformat(prior["checked"])
        since = prior.get("offline_since")
        if prior.get("revision") != account.room_binding_revision or now - previous > timedelta(
            seconds=75
        ):
            since = None
        state = Session(
            live.id,
            previous,
            state="SUSPECT_END" if live.state == "SUSPECT_END" else "ACTIVE",
            offline_since=datetime.fromisoformat(since) if since else None,
        )
        changed = result.status == "LIVE" and (
            live.external_session_key != single if single else live.room_id != room
        )
        if changed:
            # 新抖音场次已经核验，旧场只记录本地结束确认时间。
            live.state = "CLOSED"
            live.platform_state = "UNKNOWN"
            live.ended_at = now
            await notify_session(db, live, now)
            if await apply_after_live(db, owner, account, live):
                return {}
        else:
            observed = state.observe(result.status, now, matched_session=live.id)
            if (live.platform_state, live.state) != (observed.status, observed.state):
                live.platform_state = observed.status
                live.state = observed.state
                if observed.state == "FINALIZING":
                    live.state = "CLOSED"
                    live.ended_at = now
                await notify_session(db, live, now)
            if live.state == "CLOSED":
                await apply_after_live(db, owner, account, live)
                return {}
            return {
                "session_id": str(live.id),
                "offline_since": observed.offline_since.isoformat()
                if observed.offline_since
                else None,
            }

    if result.status != "LIVE" or not room or account.room_binding_state != "VERIFIED":
        return {}
    if single:
        # 写入前已在同一博主锁下通过 reject_old_session，不能新建相同平台场次。
        previous_live = await db.scalar(
            select(LiveSession)
            .where(
                LiveSession.account_id == account.id,
                LiveSession.external_session_key == single,
                LiveSession.state == "INTERRUPTED",
            )
            .with_for_update()
        )
        if previous_live:
            previous_live.state = "ACTIVE"
            previous_live.platform_state = "LIVE"
            previous_live.ended_at = None
            previous_live.room_id = room
            await fill_title(db, previous_live, owner, result.title)
            db.add(
                AuditLog(
                    actor="collector", operation="live.monitor_resumed", object_id=previous_live.id
                )
            )
            await notify_session(db, previous_live, now, control=True)
            return {"session_id": str(previous_live.id)}
    content = Content(
        id=uuid4(),
        creator_id=owner.id,
        kind="live",
        state="active",
        title=result.title or f"{owner.name}的直播",
    )
    db.add(content)
    await db.flush()
    live = LiveSession(
        id=reservation.scope
        if reservation and await reservation.eligible(db, account)
        else uuid4(),
        creator_id=owner.id,
        content_id=content.id,
        account_id=account.id,
        room_id=room,
        external_session_key=single,
        platform_title=result.title,
        platform_state="LIVE",
        state="ACTIVE",
        detected_at=now,
        clock_origin_at=now,
    )
    db.add(live)
    await notify_session(db, live, now)
    return {"session_id": str(live.id)}
