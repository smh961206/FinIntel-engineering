"""B站单次状态采样，外部请求前后使用独立的绑定快照。"""

from dataclasses import replace
from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_sessions import PlatformSessions
from finintel.collection.rooms import Observation
from finintel.db.models import Creator, PlatformAccount
from finintel.db.session import Database

from .bili import BiliAdapter, BiliBinding, BiliPoll, poll_bili


async def observe_bili_account(
    database: Database,
    sessions: PlatformSessions,
    adapter: BiliAdapter,
    account_id: UUID,
    at: datetime,
) -> BiliPoll:
    """仅返回当前绑定的观测，不持久化状态，不授权取流或开录。"""
    target = (
        select(PlatformAccount)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .where(
            Creator.active.is_(True),
            Creator.archived_at.is_(None),
            PlatformAccount.id == account_id,
            PlatformAccount.platform == "bilibili",
            PlatformAccount.live_enabled.is_(True),
            PlatformAccount.room_binding_state == "VERIFIED",
        )
    )
    async with database.session() as db:
        account = await db.scalar(target)
    if account is None:
        return BiliPoll(at, Observation(error="BINDING_UNAVAILABLE"))

    result = await poll_bili(sessions, adapter, account, at)
    if result.observation.status == "UNKNOWN":
        return result
    async with database.session() as db:
        current = await db.scalar(
            target.with_only_columns(PlatformAccount.id).where(
                PlatformAccount.creator_id == account.creator_id,
                PlatformAccount.external_uid == account.external_uid,
                PlatformAccount.room_id == account.room_id,
                PlatformAccount.room_binding_revision == account.room_binding_revision,
            )
        )
    if current is None or not account.room_id:
        return BiliPoll(at, Observation(error="BINDING_STALE"))
    return replace(
        result,
        binding=BiliBinding(
            account.id,
            account.creator_id,
            account.external_uid,
            account.room_id,
            account.room_binding_revision,
        ),
        candidates=result.candidates.at_time(datetime.now(UTC)),
    )
