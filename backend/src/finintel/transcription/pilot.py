"""下一场直播的一次性识别范围。由不可变场次创建时间确定，重启仍选同一场。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.config.models import ASRNextLive
from finintel.db.models import Creator, LiveSession, PlatformAccount


async def resolve_next_live(db: AsyncSession, scope: ASRNextLive) -> UUID | None:
    # 先锁定最早符合授权的场次。即使该场已结束或归档，绝不改选下一场。
    selected = await db.scalar(
        select(LiveSession.id)
        .where(
            LiveSession.creator_id == scope.creator_id,
            LiveSession.account_id == scope.account_id,
            LiveSession.room_id == scope.room_id,
            LiveSession.created_at >= scope.armed_after,
        )
        .order_by(LiveSession.created_at, LiveSession.id)
        .limit(1)
    )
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
    return selected if verified is not None else None
