"""M2-01 作品单页读取边界。只接收平台适配器，未启动后台轮询或历史采集。"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Literal
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_sessions import SessionBlocked, SessionLease
from finintel.collection.live_poll import Changed, backoff, poll_deadline
from finintel.collection.monitor_dispatch import MonitorDispatch
from finintel.collection.monitor_limits import (
    cooldown_until,
    keep_archived_limit,
    platform_cooldown,
)
from finintel.db.models import Creator, MonitorCursor, PlatformAccount
from finintel.db.session import Database

type PublicationSource = Literal["bili_video", "bili_opus", "douyin_post"]


class PublicationPoll:
    """同平台各账号、作品来源共用调度与退避。读取结果不代表已提交检查点。"""

    def __init__(self, db: Database, dispatch: MonitorDispatch) -> None:
        self.db = db
        self.dispatch = dispatch
        self._consecutive_limits = 0

    async def _limited(self, creator_id: UUID, account_id: UUID, delay: float | None) -> None:
        # 回应可能晚于停用、解绑或另一请求。只延长平台冷却，保留成功页和其他等待原因。
        self._consecutive_limits += 1
        wait = delay if delay is not None and delay > 0 else backoff(self._consecutive_limits)
        deadline = poll_deadline(datetime.now(UTC), wait)
        async with self.db.session_factory.begin() as db:
            owner = await db.get(Creator, creator_id, with_for_update=True)
            row = await db.get(PlatformAccount, account_id, with_for_update=True)
            if (
                not owner
                or not row
                or row.creator_id != creator_id
                or row.platform != self.dispatch.platform
            ):
                raise Changed
            cursor = await db.scalar(
                select(MonitorCursor)
                .where(MonitorCursor.account_id == account_id, MonitorCursor.kind == "publication")
                .with_for_update()
            )
            if not cursor:
                cursor = MonitorCursor(
                    account_id=account_id, kind="publication", state="UNKNOWN", cursor_data={}
                )
                db.add(cursor)
            previous = cooldown_until(cursor)
            deadline = max(previous or deadline, deadline)
            if row.archived_at:
                keep_archived_limit(cursor, deadline)
            elif cursor.cursor_data.get("reason") == "LIMITED":
                cursor.next_poll_at = deadline
            else:
                cursor.cursor_data = {**cursor.cursor_data, "limited_until": deadline.isoformat()}

    async def read_page[T](
        self,
        account: PlatformAccount,
        source: PublicationSource,
        lease: SessionLease,
        read: Callable[[bytes], Awaitable[T]],
        *,
        history: bool = False,
    ) -> T:
        """一页只进一次授权会话。上层在写入事务中仍须复核来源版本和游标。"""
        platform = self.dispatch.platform
        if (
            account.platform != platform
            or account.archived_at
            or not account.publication_enabled
            or source not in ("bili_video", "bili_opus", "douyin_post")
        ):
            raise Changed
        account_id, creator_id = account.id, account.creator_id
        # 限频与授权等待可同时存在。冷却到点只能重新检查资格，不能清掉本人验证。
        paused = (
            select(MonitorCursor.id)
            .where(
                MonitorCursor.account_id == account_id,
                MonitorCursor.kind == "publication",
                MonitorCursor.cursor_data["reason"].astext.in_(
                    ("VERIFY", "AUTH", "PAUSED", "BINDING")
                ),
            )
            .exists()
        )
        target = (
            select(PlatformAccount.id)
            .join(Creator)
            .where(
                Creator.id == creator_id,
                Creator.active,
                Creator.archived_at.is_(None),
                PlatformAccount.id == account_id,
                PlatformAccount.platform == platform,
                PlatformAccount.external_uid == account.external_uid,
                PlatformAccount.platform_user_id == account.platform_user_id,
                PlatformAccount.room_binding_revision == account.room_binding_revision,
                PlatformAccount.archived_at.is_(None),
                PlatformAccount.publication_enabled,
                ~paused,
            )
        )

        async def current() -> None:
            async with self.db.session() as db:
                if not await db.scalar(
                    target.where(~platform_cooldown(platform, datetime.now(UTC)).exists())
                ):
                    raise Changed

        async def limited(delay: float | None) -> None:
            await self._limited(creator_id, account_id, delay)

        await current()
        before = self._consecutive_limits
        result = await self.dispatch.request(
            account_id, source, lease, read, guard=current, save_limit=limited, history=history
        )
        # 另一来源的迟到限频不使已收到的有效页失效。授权或绑定变化则舍弃响应。
        async with self.db.session() as db:
            if not await db.scalar(target):
                raise Changed
        sessions = self.dispatch.sessions
        record = await sessions.store.active(platform)
        if not record or not sessions.current(lease, record):
            raise SessionBlocked("STALE", platform=platform)
        if before == self._consecutive_limits:
            self._consecutive_limits = 0
        return result
