"""M2-01 作品单页读取与增量续接。只接收平台适配器，未启动后台轮询或历史采集。"""

import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from functools import partial
from typing import Literal
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_sessions import SessionBlocked, SessionLease
from finintel.collection.live_poll import Changed, backoff, poll_deadline
from finintel.collection.monitor_dispatch import MonitorDeferred, MonitorDispatch
from finintel.collection.monitor_limits import (
    cooldown_until,
    keep_archived_limit,
    platform_cooldown,
)
from finintel.db.models import Creator, MonitorCursor, PlatformAccount
from finintel.db.session import Database

type PublicationSource = Literal["bili_video", "bili_opus", "douyin_post"]


@dataclass(frozen=True, slots=True)
class PublicationPosition:
    """增量列表的本次请求位置，与单个 BV 的分 P 检查点分开。"""

    account_id: UUID
    source: PublicationSource
    owner_uid: str
    binding_revision: int
    cursor: str | None = field(repr=False)

    def matches(self, account: PlatformAccount, source: PublicationSource) -> bool:
        return (
            self.account_id == account.id
            and self.source == source
            and self.owner_uid == account.external_uid
            and self.binding_revision == account.room_binding_revision
        )


@dataclass(frozen=True, slots=True)
class PublicationPage[T]:
    """适配器已核验作者、来源及终页信号的整页。游标为不透明的非空字符串。"""

    position: PublicationPosition
    items: tuple[T, ...] = field(repr=False)
    next_cursor: str | None = field(repr=False)

    @property
    def following(self) -> PublicationPosition | None:
        if self.next_cursor is None:
            return None
        return replace(self.position, cursor=self.next_cursor)


class PublicationPoll:
    """同平台各账号、作品来源共用调度与退避。读取结果不代表已提交检查点。"""

    def __init__(self, db: Database, dispatch: MonitorDispatch) -> None:
        self.db = db
        self.dispatch = dispatch
        self._consecutive_limits = 0
        self._scanning: set[tuple[UUID, PublicationSource]] = set()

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

    async def scan_incremental[T](
        self,
        account: PlatformAccount,
        source: PublicationSource,
        lease: SessionLease,
        *,
        resume: PublicationPosition | None,
        max_pages: int,
        fetch: Callable[[PublicationPosition, bytes], Awaitable[PublicationPage[T]]],
        commit: Callable[[PublicationPage[T]], Awaitable[bool]],
    ) -> PublicationPosition | None:
        """逐页交付。达到本批上限返回续读位置，确认终页返回 None。

        commit 在同一事务中复核绑定和预期位置、登记发现与任务并保存 following，
        提交成功才返回 True。异常或取消后须重读已提交位置，不能猜测写入结果。
        """
        if type(max_pages) is not int or max_pages < 1:
            raise ValueError("分页上限须为正整数")
        position = PublicationPosition(
            account.id, source, account.external_uid, account.room_binding_revision, None
        )
        if resume is not None:
            if not resume.matches(account, source):
                raise Changed
            if not isinstance(resume.cursor, str) or not resume.cursor.strip():
                raise ValueError("续读位置无效")
            position = resume

        # 单页请求结束后调度器会让出名额。保存期间也不能再启动同源增量。
        key = (account.id, source)
        if key in self._scanning:
            raise MonitorDeferred("该来源正在增量扫描")
        self._scanning.add(key)
        try:
            seen = {position.cursor}
            for index in range(max_pages):
                if index:
                    await asyncio.sleep(0)
                if not position.matches(account, source):
                    raise Changed
                page = await self.read_page(account, source, lease, partial(fetch, position))
                if page.position != position or not position.matches(account, source):
                    raise Changed
                cursor = page.next_cursor
                if cursor is not None and (
                    not isinstance(cursor, str) or not cursor.strip() or cursor in seen
                ):
                    raise ValueError("分页位置无效或重复")
                if not page.items and (cursor is not None or source == "bili_opus"):
                    raise ValueError("作品空页不能推进")
                if await commit(page) is not True:
                    raise MonitorDeferred("本页提交未确认")
                following = page.following
                if following is None:
                    return None
                position = following
                seen.add(cursor)
            return position
        finally:
            self._scanning.remove(key)
