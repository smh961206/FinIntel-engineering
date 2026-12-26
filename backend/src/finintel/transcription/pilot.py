"""下一场直播的一次性识别范围。由不可变场次创建时间确定，重启仍选同一场。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.config.models import ASRNextLive, CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import Creator, LiveSession, PlatformAccount, RecordingRun
from finintel.live_policy import authorized_session
from finintel.recording.retirement import session_processing_blocked


async def _first_live(db: AsyncSession, scope: ASRNextLive) -> LiveSession | None:
    # 先锁定最早符合授权的场次。即使该场已结束或归档，绝不改选下一场。
    first = (
        select(LiveSession.id)
        .where(
            LiveSession.creator_id == scope.creator_id,
            LiveSession.account_id == scope.account_id,
            LiveSession.room_id == scope.room_id,
            LiveSession.created_at >= scope.armed_after,
        )
        .order_by(LiveSession.created_at, LiveSession.id)
        .limit(1)
        .correlate(None)
        .scalar_subquery()
    )
    return await db.scalar(
        select(LiveSession).where(LiveSession.id == first, ~session_processing_blocked())
    )


async def resolve_next_live(db: AsyncSession, scope: ASRNextLive) -> UUID | None:
    selected = await _first_live(db, scope)
    if selected is None:
        return None
    room = PlatformAccount.room_id if scope.platform == "bilibili" else PlatformAccount.web_rid
    verified = await db.scalar(
        select(PlatformAccount.id)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .where(
            Creator.id == scope.creator_id,
            Creator.name == scope.creator_name,
            PlatformAccount.id == scope.account_id,
            PlatformAccount.archived_at.is_(None),
            PlatformAccount.platform == scope.platform,
            PlatformAccount.room_binding_state == "VERIFIED",
            room == scope.room_id,
        )
    )
    return selected.id if verified is not None else None


async def resolve_correction_live(db: AsyncSession, scope: ASRNextLive) -> UUID | None:
    """经另外明确授权的已结束录制可校对，解绑不恢复 ASR 付费授权。"""
    active = await resolve_next_live(db, scope)
    if active is not None:
        return active
    selected = await _first_live(db, scope)
    if (
        selected is None
        or selected.state not in {"CLOSED", "INTERRUPTED"}
        or selected.ended_at is None
    ):
        return None
    room = PlatformAccount.room_id if scope.platform == "bilibili" else PlatformAccount.web_rid
    original = await db.scalar(
        select(PlatformAccount.id)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .where(
            Creator.id == scope.creator_id,
            Creator.name == scope.creator_name,
            PlatformAccount.id == scope.account_id,
            PlatformAccount.platform == scope.platform,
            PlatformAccount.archived_at.is_not(None),
            PlatformAccount.room_binding_state == "VERIFIED",
            room == scope.room_id,
        )
    )
    unfinished = await db.scalar(
        select(RecordingRun.id)
        .where(RecordingRun.session_id == selected.id, RecordingRun.ended_at.is_(None))
        .limit(1)
    )
    return selected.id if original is not None and unfinished is None else None


async def bind_text_pilot[P: (CorrectionPilot, ReadingLayoutPilot)](
    db: AsyncSession, pilot: P, scope: ASRNextLive | None, content_id: UUID | None = None
) -> P | None:
    """自动跟随只接受当前有效绑定，历史场次例外仅适用于显式 UUID。"""
    if pilot.session_id == "account":
        if content_id is None or scope is not None:
            raise ValueError("长期处理必须核对场次归属")
        selected = await authorized_session(
            db, content_id, "correction" if isinstance(pilot, CorrectionPilot) else "reading"
        )
        return pilot.model_copy(update={"session_id": selected}) if selected else None
    if pilot.session_id == "next_live":
        if scope is None:
            raise ValueError("缺少下一场 ASR 授权")
        selected = await resolve_next_live(db, scope)
        return pilot.model_copy(update={"session_id": selected}) if selected else None
    if scope is not None and await resolve_correction_live(db, scope) != pilot.session_id:
        return None
    return pilot
