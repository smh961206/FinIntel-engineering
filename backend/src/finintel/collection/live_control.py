"""ADR-066：博主行锁串行化管理、开录和停录。媒体只由原录制进程封存。"""

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.after_live import discard, monitor_offline
from finintel.collection.creator_models import RecordingStop
from finintel.collection.live_sessions import notify_session
from finintel.db.models import AuditLog, Creator, LiveSession, RecordingRun

OPEN = ("ACTIVE", "SUSPECT_END", "FINALIZING")


async def release_monitor(
    db: AsyncSession,
    creator_id: UUID,
    account_id: UUID | None = None,
    *,
    preview: bool = False,
    preserve_closing: bool = False,
) -> None:
    """仅在管理事务内中断跟踪，预检不能产生副作用。"""
    query = select(LiveSession, monitor_offline()).where(
        LiveSession.creator_id == creator_id, LiveSession.state.in_(OPEN)
    )
    if account_id is not None:
        query = query.where(LiveSession.account_id == account_id)
    results = (
        await db.execute(
            query.order_by(LiveSession.id)
            if preview
            else query.order_by(LiveSession.id).with_for_update()
        )
    ).all()
    releasable = []
    for live, offline in results:
        if preserve_closing and (offline or live.state in ("SUSPECT_END", "FINALIZING")):
            raise ValueError("本场正在等待下播确认或封存，请选择本场结束后执行")
        runs = select(RecordingRun).where(
            RecordingRun.session_id == live.id, RecordingRun.ended_at.is_(None)
        )
        run = await db.scalar(runs if preview else runs.with_for_update())
        if run and not offline:
            raise ValueError("本场正在录制或封存，请刷新并确认停录后重试")
        releasable.append((live, run))
    if preview:
        return
    await discard(db, creator_id, account_id)
    now = datetime.now(UTC)
    for live, run in releasable:
        if run and not run.process_info.get("manual_stop"):
            mark_stop(db, run)
            await db.flush()
        live.state = "INTERRUPTED"
        live.platform_state = "UNKNOWN"
        live.ended_at = now
        db.add(AuditLog(actor="local", operation="live.monitor_interrupted", object_id=live.id))
        await notify_session(db, live, now, control=True)


def mark_stop(db: AsyncSession, run: RecordingRun) -> None:
    run.process_info = {**run.process_info, "manual_stop": True}
    if not run.ended_at:
        run.state = "STOPPING"
    db.add(
        AuditLog(
            actor="local",
            operation="recording.stop_requested",
            object_id=run.session_id,
            changes={"run_id": str(run.id)},
        )
    )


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
    if (
        run.ended_at
        and run.state not in ("STOPPED", "RECONNECT_WAIT")
        and not (
            run.process_info.get("auto_identity")
            and (
                run.process_info.get("media_failure") == "NETWORK"
                or run.process_info.get("recovered_video_end_ms")
            )
        )
    ):
        return RecordingStop(state="FAILED")
    if live.state in OPEN and not run.process_info.get("manual_stop"):
        mark_stop(db, run)
        await db.flush()
        await notify_session(db, live, datetime.now(UTC), control=True)
    if not run.ended_at and not run.process_info.get("manual_stop"):
        raise ValueError("当前场次状态异常，请检查录制运行")
    return RecordingStop(state="STOPPED" if run.ended_at else "STOPPING")
