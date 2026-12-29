"""AT-057、058，独立 PG17 中共享授权管理器和两类请求，只使用合成只读响应。"""

import asyncio
import os
import subprocess
import sys
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy import select

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionBlocked, SessionLease
from finintel.auth.poll_errors import Limited
from finintel.collection.accounts import archive_account
from finintel.collection.live_poll import Changed, LivePoll, Reader
from finintel.collection.monitor_dispatch import MonitorDispatch, MonitorLimits
from finintel.collection.monitor_limits import cooldown_until
from finintel.collection.publication_poll import PublicationPoll, PublicationSource
from finintel.collection.rooms import Observation
from finintel.db.models import Creator, MonitorCursor, PlatformAccount
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.bili_trial import BiliTrial
from monitor_fixture import build

pytestmark = [pytest.mark.integration]
LIMITS = MonitorLimits(2, 50, 60, 0, 5)


def database() -> Database:
    port = os.environ["PGPORT"]
    assert port.isdecimal()
    assert int(port) != 5432
    dsn = f"postgresql+psycopg://finintel_app@127.0.0.1:{port}/finintel"
    assert os.environ["M004_APP_ASYNC_DSN"] == dsn
    return Database(DatabaseSettings(dsn, pool_size=1, max_overflow=0))


@asynccontextmanager
async def fixture(
    *sites: Platform,
) -> AsyncIterator[tuple[Database, list[PlatformAccount], datetime]]:
    db = database()
    try:
        owners = [Creator(id=uuid4(), name="联合调度合成账号") for _ in sites]
        accounts = [
            PlatformAccount(
                id=uuid4(),
                creator_id=owner.id,
                platform=site,
                external_uid=str(uuid4().int),
                live_enabled=True,
                publication_enabled=True,
            )
            for owner, site in zip(owners, sites, strict=True)
        ]
        async with db.session_factory.begin() as tx:
            # 仅推进模拟时钟，不清除其他用例的游标。
            previous = [
                deadline
                for row in await tx.scalars(select(MonitorCursor))
                if (deadline := cooldown_until(row))
            ]
            base = max(datetime.now(UTC), *previous) if previous else datetime.now(UTC)
            tx.add_all(owners)
            await tx.flush()
            tx.add_all(accounts)
        yield db, accounts, base + timedelta(minutes=1)
    finally:
        await db.dispose()


def publication(site: Platform) -> PublicationSource:
    return "douyin_post" if site == "douyin" else "bili_video"


async def live_read(
    db: Database,
    lane: MonitorDispatch,
    lease: SessionLease,
    target: PlatformAccount,
    read: Callable[[bytes], Awaitable[str]],
) -> str:
    poll = LivePoll(db, lane.sessions, Mock(spec=Reader), lane.platform)

    async def limited(delay: float | None) -> None:
        await poll.save(target, Observation(), "LIMITED", delay)

    return await lane.request(
        target.id, "live", lease, read, guard=lambda: poll.current(target), save_limit=limited
    )


async def fresh_process(site: Platform, account_id: UUID, base: datetime) -> None:
    db = database()
    try:
        lane, lease = await build(LIMITS, platform=site)
        pages = PublicationPoll(db, lane)
        async with db.session() as tx:
            target = await tx.get(PlatformAccount, account_id)
            assert target
        read = AsyncMock(return_value="ok")
        with (
            patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock,
            patch("finintel.collection.publication_poll.datetime", clock),
        ):
            clock.now.return_value = base + timedelta(seconds=89)
            with pytest.raises(Changed):
                await pages.read_page(target, publication(site), lease, read)
            with pytest.raises(Changed):
                await live_read(db, lane, lease, target, read)
            read.assert_not_awaited()
            clock.now.return_value = base + timedelta(seconds=90)
            assert await live_read(db, lane, lease, target, read) == "ok"
            assert await pages.read_page(target, publication(site), lease, read) == "ok"
            assert read.await_count == 2
    finally:
        await db.dispose()


@pytest.mark.parametrize("source", ["live", "publication"])
@pytest.mark.parametrize("site", ["bilibili", "douyin"])
def test_joint_cooldown(tmp_path: Path, site: Platform, source: str) -> None:
    async def run() -> None:
        other: Platform = "douyin" if site == "bilibili" else "bilibili"
        async with fixture(site, site, other) as (db, accounts, base):
            sender, waiting, independent = accounts
            lane, lease = await build(LIMITS, platform=site)
            free, other_lease = await build(LIMITS, platform=other)
            pages = PublicationPoll(db, lane)
            trial = BiliTrial(
                uuid4(),
                db,
                lane.sessions,
                AsyncMock(),
                tmp_path,
                tmp_path / "unused",
                direct=True,
                platform=site,
                provider_room_id="2",
            )
            seen: list[str] = []
            ready, resume = asyncio.Event(), asyncio.Event()

            async def short(state: bytes) -> str:
                assert state == b"fixture"
                seen.append("slow")
                ready.set()
                await resume.wait()
                raise Limited("5")

            async def long(state: bytes) -> str:
                assert state == b"fixture"
                # 连接池只允许一个连接，等待网络响应期间仍能另开事务。
                async with db.session() as tx:
                    assert await tx.get(PlatformAccount, sender.id)
                seen.append(source)
                raise Limited("90")

            async def success(_: bytes) -> str:
                seen.append("success")
                return "ok"

            async def page(row: PlatformAccount, read: Callable[[bytes], Awaitable[str]]) -> str:
                return await pages.read_page(row, publication(site), lease, read)

            async def live(row: PlatformAccount, read: Callable[[bytes], Awaitable[str]]) -> str:
                return await live_read(db, lane, lease, row, read)

            first, second = (live, page) if source == "live" else (page, live)
            # 第一页已成功的前置快照不代表正式作品入库或下载任务已交付。
            checked = base - timedelta(seconds=1)
            async with db.session_factory.begin() as tx:
                for target in (sender, waiting):
                    tx.add(
                        MonitorCursor(
                            account_id=target.id,
                            kind="publication",
                            state="READY",
                            last_success_at=checked,
                            cursor_data={"checkpoint": "page-1"},
                        )
                    )
            with (
                patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock,
                patch("finintel.collection.publication_poll.datetime", clock),
                patch("finintel.recording.bili_trial.datetime", clock),
            ):
                clock.now.return_value = base
                assert not await trial._cooling_down()
                slow = asyncio.create_task(second(waiting, short))
                await ready.wait()
                with pytest.raises(Limited):
                    await first(sender, long)
                assert await trial._cooling_down()
                clock.now.return_value = base + timedelta(seconds=1)
                resume.set()
                with pytest.raises(Limited):
                    await slow
                for value in (False, True):
                    async with db.session_factory.begin() as tx:
                        row = await tx.get(PlatformAccount, sender.id)
                        assert row
                        row.publication_enabled = row.live_enabled = value
                clock.now.return_value = base + timedelta(seconds=89)
                for action in (live, page):
                    with pytest.raises(Changed):
                        await action(waiting, success)
                assert seen == ["slow", source]
                assert await trial._cooling_down()
                assert await live_read(db, free, other_lease, independent, success) == "ok"
                assert (
                    await PublicationPoll(db, free).read_page(
                        independent, publication(other), other_lease, success
                    )
                    == "ok"
                )
                assert seen == ["slow", source, "success", "success"]
                async with db.session() as tx:
                    rows = (
                        await tx.scalars(
                            select(MonitorCursor).where(
                                MonitorCursor.account_id.in_([sender.id, waiting.id]),
                                MonitorCursor.kind == "publication",
                            )
                        )
                    ).all()
                    assert len(rows) == 2
                    for cursor in rows:
                        assert cursor.last_success_at == checked
                        assert cursor.cursor_data["checkpoint"] == "page-1"
                # 独立解释器同时重建连接、租约和两个队列入口，不继承内存中的限流器。
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        sys.executable,
                        "-B",
                        "-c",
                        "import monitor_dispatch_pg as m; "
                        "site, account, base = m.sys.argv[1:]; "
                        "m.asyncio.run(m.fresh_process(site, m.UUID(account), "
                        "m.datetime.fromisoformat(base)))",
                        site,
                        str(waiting.id),
                        base.isoformat(),
                    ],
                    check=True,
                    timeout=25,
                )
                clock.now.return_value = base + timedelta(seconds=90)
                assert not await trial._cooling_down()
                assert await page(waiting, success) == "ok"
                assert await live(waiting, success) == "ok"
                assert seen.count("success") == 4

    asyncio.run(run())


def test_authorization_binding_and_switches() -> None:
    async def run() -> None:
        async with fixture("bilibili") as (db, accounts, base):
            (target,) = accounts
            lane, lease = await build(MonitorLimits(1, 10, 60, 0, 5))
            pages = PublicationPoll(db, lane)
            changed = AsyncMock(return_value="unexpected")
            with (
                patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock,
                patch("finintel.collection.publication_poll.datetime", clock),
            ):
                clock.now.return_value = base
                started = asyncio.Event()
                release = asyncio.Event()

                async def hold(_: bytes) -> str:
                    started.set()
                    await release.wait()
                    return "live"

                first = asyncio.create_task(live_read(db, lane, lease, target, hold))
                await started.wait()
                queued = asyncio.Event()
                request = lane.request

                async def enqueue(*args: Any, **kwargs: Any) -> object:
                    queued.set()
                    return await request(*args, **kwargs)

                with patch.object(lane, "request", side_effect=enqueue):
                    pending = asyncio.create_task(
                        pages.read_page(target, "bili_video", lease, changed)
                    )
                    await queued.wait()
                    async with db.session_factory.begin() as tx:
                        row = await tx.get(PlatformAccount, target.id)
                        assert row
                        row.publication_enabled = False
                    release.set()
                    assert await first == "live"
                    with pytest.raises(Changed):
                        await pending
                changed.assert_not_awaited()
                async with db.session_factory.begin() as tx:
                    row = await tx.get(PlatformAccount, target.id)
                    assert row
                    row.publication_enabled = True
                    row.live_enabled = False

                async def revoke(_: bytes) -> str:
                    lane.sessions.invalidate(lease)
                    return "stale"

                with pytest.raises(SessionBlocked, match="STALE"):
                    await pages.read_page(target, "bili_opus", lease, revoke)
                lease = await lane.sessions.acquire("bilibili")

                async def rebound(_: bytes) -> str:
                    async with db.session_factory.begin() as tx:
                        row = await tx.get(PlatformAccount, target.id)
                        assert row
                        row.room_binding_revision += 1
                    return "stale"

                with pytest.raises(Changed):
                    await pages.read_page(target, "bili_video", lease, rebound)
                with pytest.raises(Changed):
                    await pages.read_page(target, "bili_opus", lease, changed)
                changed.assert_not_awaited()

    asyncio.run(run())


def test_late_limit_after_unlink() -> None:
    async def run() -> None:
        async with fixture("douyin", "douyin") as (db, accounts, base):
            target, remaining = accounts
            lane, lease = await build(LIMITS, platform="douyin")
            pages = PublicationPoll(db, lane)

            async def unlink(_: bytes) -> str:
                async with db.session_factory.begin() as tx:
                    row = await tx.get(PlatformAccount, target.id)
                    assert row
                    await archive_account(tx, row)
                raise Limited("90")

            with (
                patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock,
                patch("finintel.collection.publication_poll.datetime", clock),
                patch("finintel.collection.accounts.datetime", clock),
            ):
                clock.now.return_value = base
                with pytest.raises(Limited):
                    await pages.read_page(target, "douyin_post", lease, unlink)
                async with db.session() as tx:
                    cursor = (
                        await tx.scalars(
                            select(MonitorCursor).where(
                                MonitorCursor.account_id == target.id,
                            )
                        )
                    ).one()
                    assert cursor.kind == "publication"
                    assert cursor.state == "ARCHIVED"
                    assert cursor.cursor_data == {
                        "limited_until": (base + timedelta(seconds=90)).isoformat()
                    }
                    assert cursor.next_poll_at is None
                unread = AsyncMock()
                with pytest.raises(Changed):
                    await live_read(db, lane, lease, remaining, unread)
                with pytest.raises(Changed):
                    await pages.read_page(remaining, "douyin_post", lease, unread)
                clock.now.return_value = base + timedelta(seconds=90)
                with pytest.raises(Changed):
                    await pages.read_page(target, "douyin_post", lease, unread)
                unread.assert_not_awaited()
                await pages.read_page(remaining, "douyin_post", lease, unread)
                unread.assert_awaited_once()

    asyncio.run(run())


def test_no_header_retains_later_wait() -> None:
    async def run() -> None:
        async with fixture("bilibili") as (db, accounts, base):
            (target,) = accounts
            lane, lease = await build(LIMITS)
            pages = PublicationPoll(db, lane)
            # 同账号两来源已在途。视频先返明确限频，迟到的无期限错误不得缩短已有等待。
            async with db.session_factory.begin() as tx:
                tx.add(
                    MonitorCursor(
                        account_id=target.id,
                        kind="publication",
                        state="UNKNOWN",
                        cursor_data={"checkpoint": "page-1"},
                    )
                )
            started, release = asyncio.Event(), asyncio.Event()

            async def short(_: bytes) -> str:
                started.set()
                await release.wait()
                raise Limited()

            async def after_verification_started(_: bytes) -> str:
                async with db.session_factory.begin() as tx:
                    cursor = (
                        await tx.scalars(
                            select(MonitorCursor).where(
                                MonitorCursor.account_id == target.id,
                            )
                        )
                    ).one()
                    cursor.cursor_data = {**cursor.cursor_data, "reason": "VERIFY"}
                raise Limited("90")

            with (
                patch("finintel.collection.publication_poll.datetime", wraps=datetime) as clock,
                patch("finintel.collection.live_poll.random.uniform", return_value=1.0) as jitter,
            ):
                clock.now.return_value = base
                pending = asyncio.create_task(pages.read_page(target, "bili_opus", lease, short))
                await started.wait()
                with pytest.raises(Limited):
                    await pages.read_page(target, "bili_video", lease, after_verification_started)
                clock.now.return_value = base + timedelta(seconds=1)
                release.set()
                with pytest.raises(Limited):
                    await pending
                jitter.assert_called_once()
                async with db.session() as tx:
                    row = (
                        await tx.scalars(
                            select(MonitorCursor).where(
                                MonitorCursor.account_id == target.id,
                            )
                        )
                    ).one()
                    assert row.cursor_data == {
                        "reason": "VERIFY",
                        "checkpoint": "page-1",
                        "limited_until": (base + timedelta(seconds=90)).isoformat(),
                    }
                    assert row.next_poll_at is None
                clock.now.return_value = base + timedelta(seconds=90)
                blocked = AsyncMock()
                with pytest.raises(Changed):
                    await pages.read_page(target, "bili_video", lease, blocked)
                blocked.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("stage", ["prefetch", "reconnect", "hls_paused", "prefetch_429"])
@pytest.mark.parametrize("site", ["bilibili", "douyin"])
def test_joint_media(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, site: Platform, stage: str
) -> None:
    """流和片段走原内存回归，作品分页、直播预取的 429 实际落库，另一侧读同一行。"""
    from test_media_cooldown import exercise_media

    async def run() -> None:
        async with fixture(site, site) as (db, accounts, base):
            recording, author = accounts
            lane, lease = await build(LIMITS, platform=site)
            pages = PublicationPoll(db, lane)
            live = LivePoll(db, lane.sessions, Mock(spec=Reader), site)
            check = BiliTrial(
                uuid4(),
                db,
                lane.sessions,
                AsyncMock(),
                tmp_path,
                tmp_path / "unused",
                direct=True,
                platform=site,
                provider_room_id="2",
            )
            async with db.session_factory.begin() as tx:
                tx.add(
                    MonitorCursor(
                        account_id=author.id,
                        kind="publication",
                        state="READY",
                        last_success_at=base,
                        cursor_data={"checkpoint": "page-1"},
                    )
                )
            sent: list[str] = []
            deadline = base + timedelta(seconds=90)

            class Bridge:
                now = base

                async def page_limit(self) -> None:
                    sent.append("page")
                    read = AsyncMock(side_effect=Limited("90"))
                    with patch(
                        "finintel.collection.publication_poll.datetime", wraps=datetime
                    ) as clock:
                        clock.now.return_value = self.now
                        with pytest.raises(Limited):
                            await pages.read_page(author, publication(site), lease, read)
                    read.assert_awaited_once()
                    self.now = deadline - timedelta(seconds=1)
                    assert await self.cooling_down()

                async def live_limit(self, delay: float | None) -> None:
                    assert delay == 90
                    sent.append("stream")
                    with patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock:
                        clock.now.return_value = self.now
                        await live.capture_limited(recording, delay)
                    self.now = deadline - timedelta(seconds=1)
                    read = AsyncMock()
                    with patch(
                        "finintel.collection.publication_poll.datetime", wraps=datetime
                    ) as clock:
                        clock.now.return_value = self.now
                        with pytest.raises(Changed):
                            await pages.read_page(author, publication(site), lease, read)
                    read.assert_not_awaited()

                async def cooling_down(self) -> bool:
                    with patch("finintel.recording.bili_trial.datetime", wraps=datetime) as clock:
                        clock.now.return_value = self.now
                        return await check._cooling_down()

                def reach_deadline(self) -> None:
                    assert self.now == deadline - timedelta(seconds=1)
                    self.now = deadline

            bridge = Bridge()
            await exercise_media(tmp_path, monkeypatch, site, stage, bridge)
            assert sent == (["stream"] if stage == "prefetch_429" else ["page"])
            if stage == "reconnect":
                assert bridge.now == deadline
            else:
                assert await bridge.cooling_down()
                bridge.reach_deadline()
            assert not await bridge.cooling_down()
            async with db.session() as tx:
                row = (
                    await tx.scalars(
                        select(MonitorCursor).where(
                            MonitorCursor.account_id == author.id,
                        )
                    )
                ).one()
                assert row.cursor_data["checkpoint"] == "page-1"
                assert row.last_success_at == base
            with patch("finintel.collection.publication_poll.datetime", wraps=datetime) as clock:
                clock.now.return_value = deadline
                fetch = AsyncMock(return_value="page-2")
                assert await pages.read_page(author, publication(site), lease, fetch) == "page-2"
                fetch.assert_awaited_once()

    asyncio.run(asyncio.wait_for(run(), 8))
