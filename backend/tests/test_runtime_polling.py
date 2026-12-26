from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, ClassVar, cast
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

import finintel.runtime.scheduler as scheduler_module
from finintel.collection.live_poll import LivePoll
from finintel.db.notifications import MEDIA_CLEANUP_CHANNEL, OUTBOX_READY_CHANNEL, notify_outbox
from finintel.runtime.scheduler import (
    MAX_IDLE_POLL_SECONDS,
    listen_outbox_notifications,
    next_poll_delay,
    run_scheduler_loop,
    wait_for_scheduler_wakeup,
)
from finintel.runtime.worker import DEFAULT_FETCH_POLLING_INTERVAL


def _live_poll_delay(
    next_in_seconds: float | None,
    *,
    in_flight: bool = False,
) -> float:
    async def exercise() -> float:
        account = Mock()
        account.id = uuid4()
        account.room_binding_revision = 1
        cursor = Mock()
        cursor.cursor_data = {"revision": 1}
        cursor.next_poll_at = (
            None
            if next_in_seconds is None
            else datetime.now(UTC) + timedelta(seconds=next_in_seconds)
        )
        cursor.state = "OFFLINE"
        result = Mock()
        result.all.return_value = [(account, cursor)]
        db = Mock()
        db.execute = AsyncMock(return_value=result)
        db.scalar = AsyncMock(return_value=None)

        @asynccontextmanager
        async def session() -> Any:
            yield db

        database = Mock()
        database.session = session
        poller = LivePoll(database, Mock(), Mock(), "bilibili")
        if in_flight:
            poller.poll_tasks[account.id] = Mock()
        return await poller.tick()

    return asyncio.run(exercise())


def test_live_poll_tick_sleeps_until_next_due_with_bounds() -> None:
    assert 2.0 <= _live_poll_delay(3) <= 3.0
    assert _live_poll_delay(60) == 5.0
    assert _live_poll_delay(0.05) == 0.25
    assert _live_poll_delay(None) == 5.0


def test_live_poll_tick_keeps_fast_recheck_for_in_flight_account() -> None:
    assert _live_poll_delay(-1, in_flight=True) == 1.0


def test_scheduler_idle_backoff_grows_then_caps() -> None:
    assert next_poll_delay(1.0, idle_ticks=0) == 1.0
    assert next_poll_delay(1.0, idle_ticks=1) == 1.0
    assert next_poll_delay(1.0, idle_ticks=2) == 2.0
    assert next_poll_delay(1.0, idle_ticks=3) == 4.0
    assert next_poll_delay(1.0, idle_ticks=4) == MAX_IDLE_POLL_SECONDS
    assert next_poll_delay(1.0, idle_ticks=20) == MAX_IDLE_POLL_SECONDS


def test_scheduler_loop_resets_idle_backoff_after_work(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def exercise() -> list[float]:
        stop = asyncio.Event()
        delays: list[float] = []
        ticks = 0

        async def fake_tick(**kwargs: object) -> tuple[int, int]:
            del kwargs
            nonlocal ticks
            ticks += 1
            return (1, 0) if ticks == 3 else (0, 0)

        async def fake_listener(dsn: str, wake: asyncio.Event, cleanup: asyncio.Event) -> None:
            del dsn, wake, cleanup
            await asyncio.Event().wait()

        async def fake_wait(*, wake: asyncio.Event, stop: asyncio.Event, delay: float) -> None:
            del wake
            delays.append(delay)
            if len(delays) == 5:
                stop.set()

        monkeypatch.setattr(scheduler_module, "scheduler_tick", fake_tick)
        monkeypatch.setattr(scheduler_module, "listen_outbox_notifications", fake_listener)
        monkeypatch.setattr(scheduler_module, "wait_for_scheduler_wakeup", fake_wait)
        await run_scheduler_loop(
            runtime=Mock(),
            dispatcher=Mock(),
            media_root=Path("/tmp"),
            stop=stop,
            outbox_dsn="postgresql://fixture/db",
            poll_seconds=1.0,
        )
        return delays

    assert asyncio.run(exercise()) == [1.0, 2.0, 1.0, 1.0, 2.0]


def test_scheduler_wait_wakes_immediately_without_timeout() -> None:
    async def exercise() -> float:
        wake = asyncio.Event()
        stop = asyncio.Event()
        wake.set()
        started = asyncio.get_running_loop().time()
        await wait_for_scheduler_wakeup(wake=wake, stop=stop, delay=5.0)
        return asyncio.get_running_loop().time() - started

    assert asyncio.run(exercise()) < 0.5


class _FakeNotificationConnection:
    queries: ClassVar[list[str]] = []
    channel: ClassVar[str]

    @classmethod
    async def connect(cls, dsn: str, *, autocommit: bool) -> _FakeNotificationConnection:
        assert dsn == "postgresql://fixture/db"
        assert autocommit is True
        return cls()

    async def __aenter__(self) -> _FakeNotificationConnection:
        return self

    async def __aexit__(self, *args: object) -> None:
        del args

    async def execute(self, query: str) -> None:
        self.__class__.queries.append(query)

    async def notifies(self) -> Any:
        yield Mock(channel=self.channel)
        await asyncio.Event().wait()


@pytest.mark.parametrize("channel", [OUTBOX_READY_CHANNEL, MEDIA_CLEANUP_CHANNEL])
def test_scheduler_listener_wakes_on_postgres_notification(
    monkeypatch: pytest.MonkeyPatch,
    channel: str,
) -> None:
    async def exercise() -> None:
        wake, cleanup = asyncio.Event(), asyncio.Event()
        monkeypatch.setattr(scheduler_module, "AsyncConnection", _FakeNotificationConnection)
        _FakeNotificationConnection.channel = channel
        listener = asyncio.create_task(
            listen_outbox_notifications("postgresql://fixture/db", wake, cleanup)
        )
        expected, other = (wake, cleanup) if channel == OUTBOX_READY_CHANNEL else (cleanup, wake)
        await asyncio.wait_for(expected.wait(), timeout=1.0)
        assert not other.is_set()
        listener.cancel()
        with pytest.raises(asyncio.CancelledError):
            await listener

    _FakeNotificationConnection.queries = []
    asyncio.run(exercise())
    assert _FakeNotificationConnection.queries == [
        f"LISTEN {OUTBOX_READY_CHANNEL}",
        f"LISTEN {MEDIA_CLEANUP_CHANNEL}",
    ]


def test_outbox_writer_emits_transactional_channel() -> None:
    async def exercise() -> None:
        session = AsyncMock()
        await notify_outbox(cast(AsyncSession, session))
        session.execute.assert_awaited_once()
        statement, parameters = session.execute.await_args.args
        assert str(statement) == "SELECT pg_notify(:channel, '')"
        assert parameters == {"channel": OUTBOX_READY_CHANNEL}

    asyncio.run(exercise())


def test_worker_fallback_poll_is_relaxed_while_notify_is_authoritative() -> None:
    assert DEFAULT_FETCH_POLLING_INTERVAL == 1.0
