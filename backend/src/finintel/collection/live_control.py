"""ADR-066：博主行锁串行化管理、开录和停录。媒体只由原录制进程封存。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.after_live import discard
from finintel.collection.creator_models import RecordingStop
from finintel.collection.live_sessions import notify_session
from finintel.db.models import AuditLog, Creator, LiveSession, RecordingRun

OPEN = ("ACTIVE", "SUSPECT_END", "FINALIZING")


async def release_monitor(
    db: AsyncSession, creator_id: UUID, account_id: UUID | None = None, *, preview: bool = False
) -> None:
    """仅在管理事务内中断跟踪，预检不能产生副作用。"""
    query = select(LiveSession).where(
        LiveSession.creator_id == creator_id, LiveSession.state.in_(OPEN)
    )
    if account_id is not None:
        query = query.where(LiveSession.account_id == account_id)
    live = await db.scalar(query if preview else query.with_for_update())
    if live is None:
        if not preview:
            await discard(db, creator_id, account_id)
        return
    if await db.scalar(
        select(RecordingRun.id).where(
            RecordingRun.session_id == live.id, RecordingRun.ended_at.is_(None)
        )
    ):
        raise ValueError("本场正在录制或封存，请刷新并确认停录后重试")
    if preview:
        return
    await discard(db, creator_id)
    now = datetime.now(UTC)
    live.state = "INTERRUPTED"
    live.platform_state = "UNKNOWN"
    live.ended_at = now
    db.add(AuditLog(actor="local", operation="live.monitor_interrupted", object_id=live.id))
    await notify_session(db, live, now, control=True)


async def request_stop(db: AsyncSession, session_id: UUID) -> RecordingStop:
    owner = await db.scalar(select(LiveSession.creator_id).where(LiveSession.id == session_id))
    if not owner or not await db.get(Creator, owner, with_for_update=True):
        raise LookupError("直播会话不存在")
    live = await db.get(LiveSession, session_id, with_for_update=True)
    assert live
    run = await db.scalar(
        select(RecordingRun)
        .where(RecordingRun.session_id == session_id)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
        .with_for_update()
    )
    if not run:
        raise ValueError("本场没有录制运行")
    if run.ended_at and run.state not in ("STOPPED", "RECONNECT_WAIT"):
        return RecordingStop(state="FAILED")
    if live.state in OPEN and not run.process_info.get("manual_stop"):
        run.process_info = {**run.process_info, "manual_stop": True}
        if not run.ended_at:
            run.state = "STOPPING"
        db.add(
            AuditLog(
                actor="local",
                operation="recording.stop_requested",
                object_id=live.id,
                changes={"run_id": str(run.id)},
            )
        )
        await db.flush()
        await notify_session(db, live, datetime.now(UTC), control=True)
    if not run.ended_at and not run.process_info.get("manual_stop"):
        raise ValueError("当前场次状态异常，请检查录制运行")
    return RecordingStop(state="STOPPED" if run.ended_at else "STOPPING")
