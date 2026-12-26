"""合成验证录制优先、上下文隔离和费用读取可观测性。"""

import asyncio
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.browser import BrowserAdapter
from finintel.db.session import _observe_usage
from finintel.heartbeat import measure_activity
from finintel.live_maintenance import _empty_sessions
from test_bili_read_recovery import STATE


def test_reservation_counts_only_fixed_scopes() -> None:
    def read() -> None:
        _observe_usage(
            None, None, "SELECT * FROM finintel.usage_reservations", ("private",), None, False
        )

    with patch("finintel.heartbeat.count_activity") as counted:
        with measure_activity("scan.summary"):
            read()
            with measure_activity("inspection"):
                read()
            read()
        _observe_usage(None, None, "SELECT 1", None, None, False)
        read()
        assert [
            call.args[0]
            for call in counted.call_args_list
            if call.args[0].startswith("reservation.")
        ] == [
            "reservation.scan.summary.reads",
            "reservation.inspection.reads",
            "reservation.scan.summary.reads",
            "reservation.other.reads",
        ]
        assert "private" not in str(counted.call_args_list)


def test_closed_page_only_skips_fully_confirmed_audio() -> None:
    async def run() -> None:
        db = AsyncMock()
        a, b, c, d, e = [uuid4() for _ in range(5)]
        run_id = uuid4()
        now = datetime.now(UTC)
        db.execute.return_value = [
            (a, run_id, "ok", now, True),
            (b, uuid4(), "ok", now, True),
            (c, run_id, "new", now, True),
            (d, run_id, "ok", None, True),
            (e, run_id, "ok", now, True),
            (e, run_id, "ok", now, False),
        ]
        assert await _empty_sessions(db, "asr", [a, b, c, d, e], {run_id: "ok"}) == {a}
        assert await _empty_sessions(db, "asr", [], {}) == set()
        assert db.execute.await_count == 1

    asyncio.run(run())


@pytest.mark.parametrize("route", ["play_status", "play_backup", "bilibili_room"])
def test_cancelled_open_reclaims_late_browser_without_any_request(route: str) -> None:
    async def run() -> None:
        began = asyncio.Event()
        release = asyncio.Event()
        ctx = Mock(close=AsyncMock(), request=Mock(get=AsyncMock()))

        async def create(**kwargs: object) -> Mock:
            began.set()
            await release.wait()
            return ctx

        browser = Mock(new_context=AsyncMock(side_effect=create))
        adapter = BrowserAdapter(browser, resolve=None, intercept=Path("fixture.sock"))
        adapter._json_slots = asyncio.BoundedSemaphore(1)
        with patch("finintel.auth.browser.browser_proxy"):
            task = asyncio.create_task(getattr(adapter, route)("123", STATE))
            await asyncio.wait_for(began.wait(), 2)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            assert adapter._json_slots.locked()
            release.set()
            await asyncio.wait_for(adapter.drain_reads(), 2)
            assert not adapter._json_slots.locked()
            ctx.request.get.assert_not_called()
            ctx.new_page.assert_not_called()
            ctx.close.assert_awaited_once()

    asyncio.run(run())


def test_authorization_probe_does_not_load_heartbeat_runtime() -> None:
    src = Path(__file__).resolve().parents[1] / "src"
    code = """import sys
from finintel import healthcheck
healthcheck._check_authorization=lambda: {"status":"ready"}
assert healthcheck._probe(["--role","collector","--auth-channel"])["status"]=="ready"
assert not {"finintel.heartbeat","pathlib","datetime","asyncio","http.client"} & sys.modules.keys()
"""
    subprocess.run(
        [sys.executable, "-S", "-c", code], env={**os.environ, "PYTHONPATH": str(src)}, check=True
    )
