"""仅为已确认下播的原账号预留紧接着的一场，不提前创建会话。"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import LiveSession, PlatformAccount


@dataclass(frozen=True)
class NextBili:
    after: UUID
    scope: UUID
    revision: int

    def __post_init__(self) -> None:
        if self.scope == self.after or self.scope.version != 4 or self.revision < 0:
            raise ValueError("无效的下一场预留")

    async def eligible(self, db: AsyncSession, account: PlatformAccount) -> bool:
        """与新会话写入共用博主及账号锁。任何已产生的后继场次都消耗预留。"""
        if (
            account.platform != "bilibili"
            or not account.live_enabled
            or account.archived_at
            or not account.room_id
            or account.room_binding_state != "VERIFIED"
            or account.room_binding_revision != self.revision
        ):
            return False
        prior = await db.get(LiveSession, self.after)
        if (
            not prior
            or prior.account_id != account.id
            or prior.creator_id != account.creator_id
            or prior.room_id != account.room_id
            or prior.state != "CLOSED"
            or prior.platform_state != "OFFLINE"
            or not prior.ended_at
        ):
            return False
        successor = await db.scalar(
            select(LiveSession.id)
            .where(
                LiveSession.account_id == account.id,
                LiveSession.id != prior.id,
                LiveSession.detected_at >= prior.detected_at,
            )
            .limit(1)
        )
        return successor is None and await db.get(LiveSession, self.scope) is None
