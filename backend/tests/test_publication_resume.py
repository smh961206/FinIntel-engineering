"""FR-03.1、AT-057/060 子场景。模拟页面和保存回执，使用实际单页调度及会话。"""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.auth.platform_sessions import SessionBlocked, SessionLease
from finintel.collection.live_poll import Changed
from finintel.collection.monitor_dispatch import MonitorDeferred, MonitorLimits
from finintel.collection.publication_poll import (
    PublicationPage,
    PublicationPoll,
    PublicationPosition,
    PublicationSource,
)
from finintel.db.models import PlatformAccount
from finintel.db.session import Database
from monitor_fixture import build


async def setup_poll(
    source: PublicationSource,
) -> tuple[PublicationPoll, PlatformAccount, SessionLease]:
    dispatch, lease = await build(
        MonitorLimits(1, 20, 60, 0, 5),
        platform="douyin" if source == "douyin_post" else "bilibili",
        clock=lambda: 0.0,
    )
    db = MagicMock(spec=Database)
    db.session.return_value.__aenter__.return_value.scalar = AsyncMock(return_value=True)
    account = PlatformAccount(
        id=uuid4(),
        creator_id=uuid4(),
        platform=dispatch.platform,
        external_uid="123",
        room_binding_revision=1,
        publication_enabled=True,
    )
    return PublicationPoll(db, dispatch), account, lease


@pytest.mark.parametrize("source", ["douyin_post", "bili_video", "bili_opus"])
def test_page_budget_and_resume_after_interrupted_read(source: PublicationSource) -> None:
    async def run() -> None:
        poll, account, lease = await setup_poll(source)
        saved: list[PublicationPage[str]] = []
        reads: list[str | None] = []

        async def fetch(pos: PublicationPosition, state: bytes) -> PublicationPage[str]:
            assert state == b"fixture"
            reads.append(pos.cursor)
            if reads == [None, "a"]:
                raise TimeoutError
            return PublicationPage(pos, ("item",), {None: "a", "a": "b", "b": None}[pos.cursor])

        async def save(page: PublicationPage[str]) -> bool:
            saved.append(page)
            return True

        async def scan(start: PublicationPosition | None, limit: int) -> PublicationPosition | None:
            return await poll.scan_incremental(
                account, source, lease, resume=start, max_pages=limit, fetch=fetch, commit=save
            )

        with pytest.raises(TimeoutError):
            await scan(None, 3)
        assert reads == [None, "a"]
        assert len(saved) == 1
        cursor = await scan(saved[0].following, 1)
        assert cursor is not None
        assert cursor.cursor == "b"
        assert reads == [None, "a", "a"]
        assert await scan(cursor, 2) is None
        assert [p.position.cursor for p in saved] == [None, "a", "b"]
        assert saved[-1].following is None

    asyncio.run(run())


def test_yield_to_stream_and_block_same_source_during_commit() -> None:
    async def run() -> None:
        poll, account, lease = await setup_poll("bili_opus")
        saving, release = asyncio.Event(), asyncio.Event()
        order: list[str] = []

        async def fetch(pos: PublicationPosition, _: bytes) -> PublicationPage[str]:
            order.append(pos.cursor or "first")
            return PublicationPage(pos, ("item",), "second" if pos.cursor is None else None)

        async def commit(page: PublicationPage[str]) -> bool:
            if page.next_cursor:
                saving.set()
                await release.wait()
            return True

        async def scan() -> PublicationPosition | None:
            return await poll.scan_incremental(
                account, "bili_opus", lease, resume=None, max_pages=2, fetch=fetch, commit=commit
            )

        async def stream(_: bytes) -> None:
            order.append("stream")

        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            task = group.create_task(scan())
            await saving.wait()
            with pytest.raises(MonitorDeferred):
                await scan()
            await poll.dispatch.request(
                account.id, "stream", lease, stream, guard=AsyncMock(), save_limit=AsyncMock()
            )
            assert order == ["first", "stream"]
            release.set()
        assert task.result() is None
        assert order == ["first", "stream", "second"]

    asyncio.run(run())


@pytest.mark.parametrize("error", [None, RuntimeError, asyncio.CancelledError])
def test_unconfirmed_commit_stops_and_releases_source(error: type[BaseException] | None) -> None:
    async def run() -> None:
        poll, account, lease = await setup_poll("bili_video")
        attempts: list[str | None] = []

        async def fetch(pos: PublicationPosition, _: bytes) -> PublicationPage[str]:
            attempts.append(pos.cursor)
            return PublicationPage(pos, ("video",), "next")

        async def scan(save: AsyncMock, limit: int) -> PublicationPosition | None:
            return await poll.scan_incremental(
                account, "bili_video", lease, resume=None, max_pages=limit, fetch=fetch, commit=save
            )

        with pytest.raises(error or MonitorDeferred):
            await scan(AsyncMock(return_value=False, side_effect=error), 2)
        assert await scan(AsyncMock(return_value=True), 1) is not None
        assert attempts == [None, None]

    asyncio.run(run())


@pytest.mark.parametrize("tokens", [["a", "a"], ["a", "b", "a"], ["  "]])
def test_invalid_cursor_never_reaches_commit(tokens: list[str]) -> None:
    async def run() -> None:
        poll, account, lease = await setup_poll("bili_opus")
        remaining = iter(tokens)
        save = AsyncMock(return_value=True)

        async def fetch(pos: PublicationPosition, _: bytes) -> PublicationPage[str]:
            return PublicationPage(pos, ("item",), next(remaining))

        with pytest.raises(ValueError, match="分页位置"):
            await poll.scan_incremental(
                account, "bili_opus", lease, resume=None, max_pages=4, fetch=fetch, commit=save
            )
        assert save.await_count == len(tokens) - 1

    asyncio.run(run())


def test_bili_sources_independent_and_stale_pages_rejected() -> None:
    async def run() -> None:
        poll, account, lease = await setup_poll("bili_video")
        pos = PublicationPosition(account.id, "bili_video", "123", 1, "2")
        save = AsyncMock(return_value=True)

        async def opus(resume: PublicationPosition | None, read: AsyncMock) -> None:
            await poll.scan_incremental(
                account, "bili_opus", lease, resume=resume, max_pages=1, fetch=read, commit=save
            )

        video = PublicationPage(pos, ("video",), None)
        read = AsyncMock(return_value=video)
        await poll.scan_incremental(
            account, "bili_video", lease, resume=pos, max_pages=1, fetch=read, commit=save
        )
        other = replace(pos, source="bili_opus")
        for stale in (pos, replace(other, account_id=uuid4()), replace(other, binding_revision=2)):
            with pytest.raises(Changed):
                await opus(stale, read)
        read.assert_awaited_once()
        with pytest.raises(Changed):
            await opus(other, read)
        empty: PublicationPage[str] = PublicationPage(other, (), None)
        with pytest.raises(ValueError, match="空页"):
            await opus(other, AsyncMock(return_value=empty))
        save.assert_awaited_once_with(video)

    asyncio.run(run())


def test_recheck_lease_before_following_page() -> None:
    async def run() -> None:
        poll, account, lease = await setup_poll("douyin_post")

        async def revoke(_: PublicationPage[str]) -> bool:
            poll.dispatch.sessions.invalidate(lease)
            return True

        pos = PublicationPosition(account.id, "douyin_post", "123", 1, None)
        fetch = AsyncMock(return_value=PublicationPage(pos, ("post",), "more"))
        with pytest.raises(SessionBlocked):
            await poll.scan_incremental(
                account, "douyin_post", lease, resume=None, max_pages=2, fetch=fetch, commit=revoke
            )
        fetch.assert_awaited_once()

    asyncio.run(run())
