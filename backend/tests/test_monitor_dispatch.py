"""AT-057、058，真实授权管理器、合成凭证、事件和模拟时钟。"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import replace
from unittest.mock import AsyncMock, patch
from uuid import UUID, uuid4

import pytest

from finintel.auth.platform_sessions import (
    SessionBlocked,
    SessionLease,
)
from finintel.auth.poll_errors import Limited
from finintel.collection.monitor_dispatch import (
    MonitorDeferred,
    MonitorLimits,
    Source,
)
from monitor_fixture import build


async def enabled() -> None:
    return


async def no_limit(delay: float | None) -> None:
    raise AssertionError("本用例不应写冷却")


async def ok(state: bytes) -> str:
    assert state == b"fixture"
    return "ok"


def test_page_yields_and_rounds_merge() -> None:
    async def run() -> None:
        queue, lease = await build(MonitorLimits(1, 20, 60, 0, 5))
        account, other = uuid4(), uuid4()
        sent: list[str] = []
        started, release = asyncio.Event(), asyncio.Event()

        async def page(row: UUID, source: Source, name: str, *, history: bool = False) -> str:
            async def read(state: bytes) -> str:
                assert state == b"fixture"
                sent.append(name)
                if name == "first":
                    started.set()
                    await release.wait()
                return name

            return await queue.request(
                row, source, lease, read, guard=enabled, save_limit=no_limit, history=history
            )

        first = asyncio.create_task(page(account, "live", "first"))
        await started.wait()
        with pytest.raises(MonitorDeferred):
            await page(account, "live", "duplicate")
        waiting = [
            asyncio.create_task(page(other, "bili_video", "history-page-2", history=True)),
            asyncio.create_task(page(account, "bili_video", "video")),
            asyncio.create_task(page(account, "bili_opus", "opus")),
            asyncio.create_task(page(other, "live", "live")),
            asyncio.create_task(page(account, "stream", "reconnect")),
        ]
        await asyncio.sleep(0)
        with pytest.raises(MonitorDeferred):
            await page(account, "bili_video", "missed-round")
        release.set()
        await asyncio.gather(first, *waiting)
        assert sent == ["first", "reconnect", "live", "video", "opus", "history-page-2"]
        assert await page(account, "bili_video", "page-2") == "page-2"

    asyncio.run(run())


def test_aging_lets_publications_progress_but_never_preempts_reconnect() -> None:
    async def run() -> None:
        now = 0.0
        queue, lease = await build(MonitorLimits(1, 20, 60, 0, 5), clock=lambda: now)
        sent: list[str] = []
        release = asyncio.Event()

        async def read(source: Source, label: str, *, history: bool = False) -> None:
            async def action(_: bytes) -> None:
                sent.append(label)
                await release.wait()

            await queue.request(
                uuid4(), source, lease, action, guard=enabled, save_limit=no_limit, history=history
            )

        tasks = [asyncio.create_task(read("live", "initial"))]
        await asyncio.sleep(0)
        tasks.append(asyncio.create_task(read("bili_video", "old", history=True)))
        await asyncio.sleep(0)
        now = 5
        tasks.append(asyncio.create_task(read("bili_opus", "increment")))
        await asyncio.sleep(0)
        now = 10
        tasks.append(asyncio.create_task(read("stream", "stream")))
        tasks.extend(asyncio.create_task(read("live", str(i))) for i in range(6))
        await asyncio.sleep(0)
        release.set()
        await asyncio.gather(*tasks)
        assert sent == ["initial", "stream", "old", "increment", *map(str, range(6))]

    asyncio.run(run())


def test_concurrency_rolling_window_and_other_platform() -> None:
    async def run() -> None:
        now = 0.0
        limits = MonitorLimits(2, 3, 10, 0, 30)
        queue, lease = await build(limits, clock=lambda: now)
        other, another = await build(limits, platform="douyin", clock=lambda: now)
        sent: list[float] = []
        gates = [asyncio.Event() for _ in range(5)]
        entered = [asyncio.Event() for _ in range(5)]

        async def submit(source: Source) -> None:
            async def read(_: bytes) -> None:
                i = len(sent)
                sent.append(now)
                entered[i].set()
                await gates[i].wait()

            await queue.request(uuid4(), source, lease, read, guard=enabled, save_limit=no_limit)

        tasks = [asyncio.create_task(submit("live")), asyncio.create_task(submit("bili_opus"))]
        await entered[1].wait()
        tasks.append(asyncio.create_task(submit("stream")))
        await asyncio.sleep(0)
        assert sent == [0, 0]
        gates[1].set()
        now = 2
        await entered[2].wait()
        now = 9.99
        gates[0].set()
        gates[2].set()
        await asyncio.gather(*tasks)
        fourth = asyncio.create_task(submit("bili_video"))
        await asyncio.sleep(0)
        assert (
            await other.request(
                uuid4(), "douyin_post", another, ok, guard=enabled, save_limit=no_limit
            )
            == "ok"
        )
        assert sent == [0, 0, 2]
        now = 10
        fifth = asyncio.create_task(submit("live"))
        await entered[4].wait()
        assert sent == [0, 0, 2, 10, 10]
        gates[3].set()
        gates[4].set()
        await asyncio.gather(fourth, fifth)

    async def bounded() -> None:
        async with asyncio.timeout(3):
            await run()

    asyncio.run(bounded())


def test_timer_wakes_at_spacing_and_cancellation_does_not_spend_permit() -> None:
    async def run() -> None:
        queue, lease = await build(MonitorLimits(2, 2, 0.08, 0.02, 5))
        row = uuid4()
        times: list[float] = []

        async def read(_: bytes) -> None:
            times.append(time.monotonic())

        async def request(source: Source) -> None:
            await queue.request(row, source, lease, read, guard=enabled, save_limit=no_limit)

        async with asyncio.timeout(3):
            await request("live")
            cancelled = asyncio.create_task(request("bili_video"))
            await asyncio.sleep(0)
            cancelled.cancel()
            with pytest.raises(asyncio.CancelledError):
                await cancelled
            await asyncio.gather(request("bili_video"), request("stream"))
        assert len(times) == 3
        assert times[1] - times[0] >= 0.019
        assert times[2] - times[1] >= 0.019
        assert times[2] - times[0] >= 0.079

    asyncio.run(run())


def test_guard_failure_or_cancel_releases_key_without_spending_request() -> None:
    async def run() -> None:
        queue, lease = await build(MonitorLimits(1, 1, 60, 1, 5))
        account = uuid4()
        entered = asyncio.Event()

        async def hold() -> None:
            entered.set()
            await asyncio.Event().wait()

        async def request(guard: Callable[[], Awaitable[None]]) -> str:
            return await queue.request(
                account, "bili_video", lease, ok, guard=guard, save_limit=no_limit
            )

        check = asyncio.create_task(request(hold))
        await entered.wait()
        check.cancel()
        with pytest.raises(asyncio.CancelledError):
            await check
        with pytest.raises(MonitorDeferred):
            await request(AsyncMock(side_effect=MonitorDeferred("目标已停用")))
        async with asyncio.timeout(1):
            assert await request(enabled) == "ok"

    asyncio.run(run())


def test_queue_revalidates_authorization_and_rejects_wrong_source() -> None:
    async def run() -> None:
        now = 0.0
        queue, lease = await build(MonitorLimits(1, 5, 60, 0, 5), clock=lambda: now)
        row = uuid4()
        sent = AsyncMock(return_value=True)

        async def submit(ticket: SessionLease, source: Source = "bili_opus") -> None:
            await queue.request(row, source, ticket, sent, guard=enabled, save_limit=no_limit)

        for invalid in (
            replace(lease, direct=True),
            replace(lease, grace=True),
            replace(lease, platform="douyin"),
        ):
            with pytest.raises(SessionBlocked, match="STALE"):
                await submit(invalid)
        with pytest.raises(ValueError, match="平台"):
            await submit(lease, "douyin_post")
        with pytest.raises(ValueError, match="历史"):
            await queue.request(
                row, "live", lease, sent, guard=enabled, save_limit=no_limit, history=True
            )
        release = asyncio.Event()

        async def hold(_: bytes) -> None:
            await release.wait()

        active = asyncio.create_task(
            queue.request(row, "live", lease, hold, guard=enabled, save_limit=no_limit)
        )
        await asyncio.sleep(0)
        pending = asyncio.create_task(submit(lease))
        await asyncio.sleep(0)
        now = lease.deadline
        release.set()
        await active
        with pytest.raises(SessionBlocked, match="STALE"):
            await pending
        sent.assert_not_awaited()
        await submit(await queue.sessions.acquire("bilibili"))
        sent.assert_awaited_once_with(b"fixture")

    asyncio.run(run())


@pytest.mark.parametrize("identity", [False, True])
def test_late_guard_never_escapes_shared_cooldown(identity: bool) -> None:
    async def run() -> None:
        queue, lease = await build(MonitorLimits(2, 4, 60, 0, 5))
        checked = asyncio.Event()
        saving, saved, finish = asyncio.Event(), asyncio.Event(), asyncio.Event()
        waits: list[float | None] = []
        unread = AsyncMock()

        async def read(_: bytes) -> None:
            await checked.wait()
            if identity:
                raise SessionBlocked("LIMITED", retry_after=90, platform="bilibili")
            raise Limited("90")

        async def stale() -> None:
            checked.set()
            await saved.wait()

        async def persist(wait: float | None) -> None:
            waits.append(wait)
            saving.set()
            await finish.wait()

        first = asyncio.create_task(
            queue.request(uuid4(), "bili_video", lease, read, guard=enabled, save_limit=persist)
        )
        await asyncio.sleep(0)
        second = asyncio.create_task(
            queue.request(uuid4(), "live", lease, unread, guard=stale, save_limit=no_limit)
        )
        await saving.wait()
        with pytest.raises(MonitorDeferred, match="保存未确认"):
            await queue.request(
                uuid4(), "stream", lease, unread, guard=enabled, save_limit=no_limit
            )
        finish.set()
        with pytest.raises(SessionBlocked if identity else Limited):
            await first
        saved.set()
        with pytest.raises(MonitorDeferred, match="状态已变更"):
            await second
        assert waits == [90.0]
        unread.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize("cancel", [False, True])
def test_uncertain_limit_write_stops_new_requests_and_releases_waiters(cancel: bool) -> None:
    async def run() -> None:
        queue, lease = await build(MonitorLimits(1, 5, 60, 0, 5))
        start, writing = asyncio.Event(), asyncio.Event()
        unread = AsyncMock()

        async def refuse(_: bytes) -> None:
            await start.wait()
            raise Limited()

        async def fail(wait: float | None) -> None:
            assert wait is None
            writing.set()
            if cancel:
                await asyncio.Event().wait()
            raise OSError("模拟事务失败")

        first = asyncio.create_task(
            queue.request(uuid4(), "live", lease, refuse, guard=enabled, save_limit=fail)
        )
        await asyncio.sleep(0)

        async def follow() -> None:
            await queue.request(
                uuid4(), "bili_opus", lease, unread, guard=enabled, save_limit=no_limit
            )

        pending = asyncio.create_task(follow())
        await asyncio.sleep(0)
        start.set()
        await writing.wait()
        if cancel:
            first.cancel()
        with pytest.raises(asyncio.CancelledError if cancel else OSError):
            await first
        with pytest.raises(MonitorDeferred, match="保存失败"):
            await pending
        with pytest.raises(MonitorDeferred, match="保存未确认"):
            await follow()
        unread.assert_not_awaited()

    asyncio.run(run())


@pytest.mark.parametrize(
    "values",
    [
        (0, 5, 10, 1, 5),
        (1, 0, 10, 1, 5),
        (1, 5, 0, 0, 5),
        (1, 5, float("inf"), 0, 5),
        (1, 5, 10, float("nan"), 5),
        (1, 5, 10, -1, 5),
        (1, 5, 10, 11, 5),
        (1, 5, 10, 1, 0),
    ],
)
def test_invalid_limits(values: tuple[int, int, float, float, float]) -> None:
    with pytest.raises(ValueError, match="调度参数无效"):
        MonitorLimits(*values)


def test_revoked_during_database_guard_does_not_reach_adapter() -> None:
    async def run() -> None:
        queue, lease = await build(MonitorLimits(1, 1, 60, 0, 5))
        read = AsyncMock(return_value="not-allowed")

        async def invalidate() -> None:
            queue.sessions.invalidate(lease)

        with pytest.raises(SessionBlocked, match="STALE"):
            await queue.request(
                uuid4(), "bili_video", lease, read, guard=invalidate, save_limit=no_limit
            )
        read.assert_not_awaited()
        async with asyncio.timeout(1):
            fresh = await queue.sessions.acquire("bilibili")
            assert (
                await queue.request(uuid4(), "live", fresh, ok, guard=enabled, save_limit=no_limit)
                == "ok"
            )

    asyncio.run(run())


def test_limit_committed_while_refreshing_lease_stops_send() -> None:
    async def run() -> None:
        queue, lease = await build(MonitorLimits(2, 6, 60, 0, 5))
        first_started, checked, resume = asyncio.Event(), asyncio.Event(), asyncio.Event()
        unread = AsyncMock()

        async def reject(_: bytes) -> None:
            first_started.set()
            await checked.wait()
            raise Limited("60")

        async def guard() -> None:
            checked.set()

        original = queue.sessions.store.active

        async def active(platform: str) -> object:
            if checked.is_set():
                await resume.wait()
            return await original("bilibili")

        first = asyncio.create_task(
            queue.request(uuid4(), "live", lease, reject, guard=enabled, save_limit=AsyncMock())
        )
        await first_started.wait()
        with patch.object(queue.sessions.store, "active", side_effect=active):
            waiting = asyncio.create_task(
                queue.request(uuid4(), "bili_opus", lease, unread, guard=guard, save_limit=no_limit)
            )
            with pytest.raises(Limited):
                await first
            resume.set()
            with pytest.raises(MonitorDeferred, match="状态已变更"):
                await waiting
        unread.assert_not_awaited()

    asyncio.run(asyncio.wait_for(run(), 2))
