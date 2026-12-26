"""下播总结节点完成后立即接续，同时保留低频兜底扫描。"""

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import ClassVar
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel import live_maintenance as maintenance
from finintel.db.models import Task
from finintel.db.notifications import SUMMARY_TRANSITION_CHANNEL, notify_summary_transition
from finintel.runtime.models import EventTopic
from finintel.runtime.service import TaskRuntime


def test_summary_transition_notification_is_transactional() -> None:
    async def run() -> None:
        session = AsyncMock(spec=AsyncSession)
        content = uuid4()
        await notify_summary_transition(session, content)
        statement, parameters = session.execute.await_args.args
        assert str(statement) == "SELECT pg_notify(:channel, :content)"
        assert parameters == {
            "channel": SUMMARY_TRANSITION_CHANNEL,
            "content": f"live.summary:{content}",
        }

    asyncio.run(run())


def test_text_and_summary_terminal_tasks_notify_main_worker() -> None:
    async def run(kind: str, state: str) -> None:
        task = Mock(spec=Task)
        task.id = uuid4()
        task.kind = kind
        task.content_id = uuid4()
        task.state = state
        task.progress = None
        writer = Mock()
        writer.append = AsyncMock(return_value=object())
        runtime = TaskRuntime(Mock(), limits=Mock(), event_writer=writer)
        with patch("finintel.runtime.service.notify_summary_transition", new=AsyncMock()) as notify:
            await runtime._append_task_event(
                AsyncMock(spec=AsyncSession),
                task,
                EventTopic.TASK_COMPLETED,
                attempt_no=1,
                reason=None,
            )
            assert notify.await_count == int(kind != "live.topics" and state == "SUCCESS")

    asyncio.run(run("live.summary", "SUCCESS"))
    asyncio.run(run("live.summary", "RUNNING"))
    asyncio.run(run("live.topics", "SUCCESS"))
    asyncio.run(run("transcript.reading_layout", "SUCCESS"))


def test_poll_wakes_immediately_when_summary_child_finishes() -> None:
    async def run() -> None:
        wake = asyncio.Event()
        second_scan = asyncio.Event()
        calls = 0

        async def scan(after: UUID | None) -> UUID | None:
            nonlocal calls
            assert after is None
            calls += 1
            if calls == 1:
                asyncio.get_running_loop().call_later(0.05, wake.set)
            else:
                second_scan.set()
                await asyncio.Event().wait()
            return None

        task = asyncio.create_task(maintenance._poll("summary", scan, interval=60, wake=wake))
        try:
            await asyncio.wait_for(second_scan.wait(), timeout=1)
            assert calls == 2
            assert not wake.is_set()
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    asyncio.run(run())


def test_summary_listener_uses_dedicated_channel(monkeypatch: pytest.MonkeyPatch) -> None:
    class Connection:
        queries: ClassVar[list[str]] = []

        @classmethod
        async def connect(cls, dsn: str, *, autocommit: bool) -> "Connection":
            assert dsn == "postgresql://fixture/db"
            assert autocommit is True
            return cls()

        async def __aenter__(self) -> "Connection":
            return self

        async def __aexit__(self, *args: object) -> None:
            del args

        async def execute(self, query: str) -> None:
            self.queries.append(query)

        async def notifies(self) -> AsyncIterator[Mock]:
            yield Mock()
            await asyncio.Event().wait()

    async def run() -> None:
        wake = asyncio.Event()
        monkeypatch.setattr(maintenance, "AsyncConnection", Connection)
        listener = asyncio.create_task(
            maintenance.listen_summary_transitions("postgresql://fixture/db", wake)
        )
        try:
            await asyncio.wait_for(wake.wait(), timeout=1)
        finally:
            listener.cancel()
            with suppress(asyncio.CancelledError):
                await listener

    asyncio.run(run())
    assert Connection.queries == [f"LISTEN {SUMMARY_TRANSITION_CHANNEL}"]


def test_wake_coalesces_valid_contents_and_tolerates_legacy_notifications() -> None:
    wake = maintenance.SummaryWake()
    first, second = uuid4(), uuid4()
    for payload in ("", "bad", str(first), str(second), str(first)):
        wake.receive(payload)
    assert list(wake.pending) == [first, second]
    assert wake.is_set()
