"""离线维护调度必须隔离各阶段故障，退出时收回全部子任务。"""

import asyncio
from pathlib import Path
from unittest.mock import Mock, patch
from uuid import UUID, uuid4

import pytest

from finintel.ai.providers import ProviderRegistry
from finintel.live_maintenance import _poll, live_maintenance
from finintel.runtime.service import TaskRuntime


def test_cursor_survives_error_without_logging_payload(caplog: pytest.LogCaptureFixture) -> None:
    async def run() -> None:
        marker = uuid4()
        calls: list[UUID | None] = []

        async def scan(after: UUID | None) -> UUID | None:
            calls.append(after)
            if len(calls) == 1:
                return marker
            if len(calls) == 2:
                raise OSError("敏感路径")
            if len(calls) == 3:
                return None
            raise asyncio.CancelledError

        with pytest.raises(asyncio.CancelledError):
            await _poll("test", scan, interval=0)
        assert calls == [None, marker, marker, None]

    asyncio.run(run())
    assert "OSError" in caplog.text
    assert "敏感路径" not in caplog.text


def test_worker_stages_are_independent(tmp_path: Path) -> None:
    async def run() -> None:
        active: set[str] = set()
        ready = asyncio.Event()

        async def block(*args: object, **kwargs: object) -> None:
            task = asyncio.current_task()
            assert task
            name = task.get_name()
            active.add(name)
            if len(active) == 5:
                ready.set()
            try:
                await asyncio.Event().wait()
            finally:
                active.remove(name)

        runtime = Mock(spec=TaskRuntime)
        runtime.database = Mock()
        with (
            patch("finintel.live_maintenance.reconcile_page", side_effect=block),
            patch("finintel.live_maintenance.recover_page", side_effect=block),
            patch("finintel.live_maintenance.release_terminal_holds", side_effect=block),
            patch("finintel.live_maintenance.index_page", side_effect=block),
            patch("finintel.live_maintenance.schedule_page", side_effect=block),
            patch("finintel.live_maintenance.scan_corrections") as corrections,
            patch("finintel.live_maintenance.scan_entities") as entities,
            patch("finintel.live_maintenance.scan_revisions") as revisions,
        ):
            async with live_maintenance(runtime, Mock(spec=ProviderRegistry), tmp_path):
                await asyncio.wait_for(ready.wait(), timeout=2)
                assert active == {
                    "live-recording",
                    "live-audio",
                    "live-holds",
                    "live-reports",
                    "live-index",
                }
            assert not active
            revisions.assert_not_awaited()
            corrections.assert_not_awaited()
            entities.assert_not_awaited()

    asyncio.run(run())
