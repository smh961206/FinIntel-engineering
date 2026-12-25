import asyncio
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest

from finintel.auth.platform_sessions import SessionLease
from finintel.collection.live_poll import LivePoll
from finintel.db.models import PlatformAccount


@pytest.mark.parametrize("reflow_timeout", [False, True])
def test_failed_hedged_probe_is_not_repeated_in_the_same_poll(reflow_timeout: bool) -> None:
    account = Mock(spec=PlatformAccount)
    account.platform = "douyin"
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7

    async def slow(*args: object) -> None:
        await asyncio.Event().wait()

    reader = Mock()
    reader.douyin_enter = AsyncMock(side_effect=slow)
    reader.douyin_status = AsyncMock(
        return_value={
            "status_code": 0,
            "data": [{"user_live": [{"user_id": "12345", "live_status": 1, "room_id": "789"}]}],
        },
        side_effect=None if reflow_timeout else slow,
    )
    reader.douyin_reflow = AsyncMock(side_effect=slow)
    sessions = Mock()

    async def request(
        platform: str, lease: SessionLease, operation: Any, *, guard: Any = None
    ) -> object:
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    with (
        patch.object(poller, "current", AsyncMock()),
        patch.object(poller, "_old_room", AsyncMock(return_value=False)),
        patch("finintel.collection.live_poll.DOUYIN_DISCOVERY_HEDGE", 0.001),
        patch("finintel.collection.live_poll.DOUYIN_ENTER_TIMEOUT", 0.03),
        patch("finintel.collection.live_poll.LIVE_PROBE_TIMEOUT", 0.02),
    ):
        result = asyncio.run(poller.observe(account, Mock(spec=SessionLease)))

    assert result.status == "UNKNOWN"
    assert result.error == "NAV_TIMEOUT"
    reader.douyin_enter.assert_awaited_once()
    reader.douyin_status.assert_awaited_once()
    assert reader.douyin_reflow.await_count == int(reflow_timeout)
