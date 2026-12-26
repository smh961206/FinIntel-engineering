"""合成验证录制优先、上下文隔离和费用读取可观测性。"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.browser import BrowserAdapter
from finintel.auth.platform_sessions import SessionBlocked
from finintel.db.session import _observe_usage
from finintel.heartbeat import measure_activity
from finintel.live_maintenance import _empty_sessions
from test_bili_read_recovery import PAYLOAD, STATE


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


def test_play_status_uses_disposable_request_for_each_route() -> None:
    async def run() -> None:
        browser = Mock()
        contexts = [
            Mock(
                get=AsyncMock(
                    return_value=Mock(
                        status=status, headers={}, json=AsyncMock(return_value=PAYLOAD)
                    )
                ),
                dispose=AsyncMock(),
            )
            for status in (200, 403)
        ]
        factory = Mock(new_context=AsyncMock(side_effect=contexts))
        adapter = BrowserAdapter(
            browser, requests=factory, resolve=None, intercept=Path("fixture.sock")
        )
        with patch("finintel.auth.browser.browser_proxy") as proxy:
            assert await adapter.play_status("123", STATE) == PAYLOAD
            with pytest.raises(SessionBlocked):
                await adapter.play_backup("123", STATE)
            await adapter.drain_reads()
            for options in factory.new_context.await_args_list:
                assert options.kwargs["storage_state"]["origins"] == []
                assert options.kwargs["proxy"] is proxy.return_value.__aenter__.return_value
                assert options.kwargs["max_redirects"] == 0
            for ctx in contexts:
                assert ctx.get.await_args.kwargs["max_redirects"] == 0
                ctx.dispose.assert_awaited_once()
            browser.new_context.assert_not_called()
            with pytest.raises(OSError, match="直播状态读取失败"):
                await adapter.play_status("123", STATE.replace(b".bilibili.com", b".invalid"))
            assert factory.new_context.await_count == 2

    asyncio.run(run())


def test_light_request_disposes_on_cancel_before_slot_reuse() -> None:
    async def run() -> None:
        started = asyncio.Event()
        closing = asyncio.Event()
        dispose = asyncio.Event()

        async def wait_for_response(*args: object, **kwargs: object) -> None:
            started.set()
            await asyncio.Event().wait()

        async def wait_for_close() -> None:
            closing.set()
            await dispose.wait()

        ctx = Mock(get=wait_for_response, dispose=wait_for_close)
        factory = Mock(new_context=AsyncMock(return_value=ctx))
        adapter = BrowserAdapter(
            Mock(), requests=factory, resolve=None, intercept=Path("fixture.sock")
        )
        adapter._json_slots = asyncio.BoundedSemaphore(1)
        with patch("finintel.auth.browser.browser_proxy"):
            task = asyncio.create_task(adapter.play_status("123", STATE))
            await asyncio.wait_for(started.wait(), 1)
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
            await asyncio.wait_for(closing.wait(), 1)
            assert adapter._json_slots.locked()
            dispose.set()
            await asyncio.wait_for(adapter.drain_reads(), 1)
            assert not adapter._json_slots.locked()

    asyncio.run(run())
