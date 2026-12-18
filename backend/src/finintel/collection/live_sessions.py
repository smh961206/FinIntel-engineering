"""ADR-063：在监听事务内管理已核验、未录制或已完成试录的场次。"""

from datetime import datetime, timedelta
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.rooms import Observation
from finintel.db.base import JsonObject
from finintel.db.models import (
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


async def _transition(db: AsyncSession, live: LiveSession, at: datetime) -> None:
    key = str(live.id)
    version = await db.get(ResourceRevision, ("live_session", key))
    if version is None:
        db.add(ResourceRevision(resource_type="live_session", resource_key=key, revision=1))
    else:
        version.revision += 1
        version.updated_at = at
    if live.state == "CLOSED":
        topic = EventTopic.LIVE_ENDED
    elif version is None:
        topic = EventTopic.LIVE_STARTED
    else:
        await db.flush()
        return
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


async def observe_session(
    db: AsyncSession,
    owner: Creator,
    account: PlatformAccount,
    cursor: MonitorCursor,
    result: Observation,
    now: datetime,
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
            live.account_id == account.id
            and prior.get("session_id") == str(live.id)
            and await db.scalar(
                select(RecordingRun.id).where(
                    RecordingRun.session_id == live.id,
                    RecordingRun.ended_at.is_(None),
                    RecordingRun.process_info["continued_from"].astext.is_not(None),
                )
            )
        ):
            # 保留游标归属，录制协程观察到下播后先封存，下一轮再处理会话。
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
            await _transition(db, live, now)
        else:
            observed = state.observe(result.status, now, matched_session=live.id)
            if (live.platform_state, live.state) != (observed.status, observed.state):
                live.platform_state = observed.status
                live.state = observed.state
                if observed.state == "FINALIZING":
                    live.state = "CLOSED"
                    live.ended_at = now
                await _transition(db, live, now)
            if live.state == "CLOSED":
                return {}
            return {
                "session_id": str(live.id),
                "offline_since": observed.offline_since.isoformat()
                if observed.offline_since
                else None,
            }

    if result.status != "LIVE" or not room or account.room_binding_state != "VERIFIED":
        return {}
    content = Content(
        id=uuid4(), creator_id=owner.id, kind="live", state="active", title=f"{owner.name}的直播"
    )
    db.add(content)
    await db.flush()
    live = LiveSession(
        id=uuid4(),
        creator_id=owner.id,
        content_id=content.id,
        account_id=account.id,
        room_id=room,
        external_session_key=single,
        platform_state="LIVE",
        state="ACTIVE",
        detected_at=now,
        clock_origin_at=now,
    )
    db.add(live)
    await _transition(db, live, now)
    return {"session_id": str(live.id)}
