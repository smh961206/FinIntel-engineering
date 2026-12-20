"""只使用可控的授权读取替身验证抖音同场离线复核与任务回收。"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import Any
from unittest.mock import AsyncMock, Mock, patch
from uuid import uuid4

import pytest

from finintel.auth.platform_sessions import SessionBlocked, SessionLease
from finintel.auth.poll_errors import Limited, VerificationStopped
from finintel.collection.live_poll import LivePoll, probe_started_after
from finintel.collection.rooms import Observation
from finintel.db.models import MonitorCursor, PlatformAccount


def _offline_uid_poll(monkeypatch: pytest.MonkeyPatch) -> tuple[LivePoll, Mock, Mock]:
    account = Mock(spec=PlatformAccount)
    account.external_uid = "sec-fixture"
    account.platform_user_id = "12345"
    account.web_rid = "123"
    account.room_binding_state = "VERIFIED"
    account.room_binding_revision = 7
    reader = Mock()
    reader.douyin_status = AsyncMock(return_value={"status_code": 0, "data": [{"user_live": []}]})
    sessions = Mock()

    async def request(platform: str, lease: SessionLease, operation: Any, *, guard: Any) -> object:
        await guard()
        return await operation(b"fixture")

    sessions.request = AsyncMock(side_effect=request)
    poller = LivePoll(Mock(), sessions, reader, "douyin")
    monkeypatch.setattr(poller, "current", AsyncMock())
    monkeypatch.setattr(poller, "_old_room", AsyncMock(return_value=False))
    poller.confirmed[account.id] = (7, "789")
    return poller, account, reader


@pytest.mark.parametrize(
    ("enter", "reflow", "expected"),
    [
        ("timeout", "offline", Observation("OFFLINE")),
        ("timeout", "timeout", Observation(error="OFFLINE_UNCONFIRMED")),
        ("timeout", "wrong_room", Observation(error="OFFLINE_UNCONFIRMED")),
        ("timeout", "wrong_owner", Observation(error="TARGET_MISMATCH")),
        ("timeout", "wrong_binding", Observation(error="TARGET_MISMATCH")),
        ("live", "offline", Observation("LIVE", "789", "123")),
        ("new", "offline", Observation("LIVE", "987", "123")),
        ("offline", "live", Observation("LIVE", "789", "123")),
        ("missing_anchor", "live", Observation("LIVE", "789", "123")),
    ],
)
def test_offline_uid_checks_tracked_room_while_enter_pending(
    enter: str, reflow: str, expected: Observation, monkeypatch: pytest.MonkeyPatch
) -> None:
    poller, account, reader = _offline_uid_poll(monkeypatch)
    checked = asyncio.Event()
    owner = {"sec_uid": "sec-fixture", "web_rid": "123"}

    async def slow_enter(*args: object) -> object:
        # 串行实现永远等不到这个信号。慢入口可能较晚才确认仍在直播或已换场。
        await checked.wait()
        if enter == "timeout":
            raise TimeoutError
        room = {
            "id": "987" if enter == "new" else "789",
            "owner": {} if enter == "missing_anchor" else owner,
            "status": 4 if enter == "offline" else 2,
        }
        return {"status_code": 0, "data": {"data": [room]}}

    async def verify_room(*args: object) -> object:
        checked.set()
        if reflow == "timeout":
            raise TimeoutError
        room = {
            "id": "111" if reflow == "wrong_room" else "789",
            "status": 2 if reflow == "live" else 4,
            "owner": {
                "sec_uid": "other" if reflow == "wrong_owner" else owner["sec_uid"],
                "web_rid": "456" if reflow == "wrong_binding" else owner["web_rid"],
            },
        }
        return {"status_code": 0, "data": {"room": room}}

    reader.douyin_enter = AsyncMock(side_effect=slow_enter)
    reader.douyin_reflow = AsyncMock(side_effect=verify_room)
    with patch("finintel.collection.live_poll.DOUYIN_DISCOVERY_HEDGE", 0.001):
        result = asyncio.run(asyncio.wait_for(poller.observe(account, Mock()), timeout=1))
    assert result == expected
    reader.douyin_status.assert_awaited_once()
    reader.douyin_reflow.assert_awaited_once_with("789", "sec-fixture", b"fixture")
    if enter == "new":
        assert isinstance(poller._old_room, AsyncMock)
        poller._old_room.assert_awaited_once_with(account, "987")


def test_slow_enter_and_uid_start_tracked_room_probe_before_either_timeout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    poller, account, reader = _offline_uid_poll(monkeypatch)
    checked = asyncio.Event()

    async def enter(*_: object) -> object:
        await checked.wait()
        raise TimeoutError

    async def uid(*_: object) -> object:
        await checked.wait()
        return {"status_code": 0, "data": [{"user_live": []}]}

    async def room(*_: object) -> object:
        checked.set()
        return {
            "status_code": 0,
            "data": {
                "room": {
                    "id": "789",
                    "status": 2,
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                }
            },
        }

    reader.douyin_enter = AsyncMock(side_effect=enter)
    reader.douyin_status = AsyncMock(side_effect=uid)
    reader.douyin_reflow = AsyncMock(side_effect=room)
    with patch("finintel.collection.live_poll.DOUYIN_DISCOVERY_HEDGE", 0.001):
        result = asyncio.run(asyncio.wait_for(poller.observe(account, Mock()), timeout=1))
    assert result == Observation("LIVE", "789", "123")
    reader.douyin_enter.assert_awaited_once()
    reader.douyin_status.assert_awaited_once()
    reader.douyin_reflow.assert_awaited_once()


@pytest.mark.parametrize("stop", ["limited", "verify", "cancel", "live"])
def test_offline_uid_recheck_cleans_up_all_probes(
    stop: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    poller, account, reader = _offline_uid_poll(monkeypatch)
    pending = asyncio.Event()
    finished: set[str] = set()

    async def slow_enter(*args: object) -> object:
        try:
            await pending.wait()
            if stop == "verify":
                raise VerificationStopped
            if stop == "live":
                room = {
                    "id": "789",
                    "status": 2,
                    "owner": {"sec_uid": "sec-fixture", "web_rid": "123"},
                }
                return {"status_code": 0, "data": {"data": [room]}}
            return await asyncio.Event().wait()
        finally:
            finished.add("enter")

    async def verify_room(*args: object) -> object:
        try:
            pending.set()
            if stop == "limited":
                raise Limited("15")
            return await asyncio.Event().wait()
        finally:
            finished.add("reflow")

    async def run() -> None:
        reader.douyin_enter = AsyncMock(side_effect=slow_enter)
        reader.douyin_reflow = AsyncMock(side_effect=verify_room)
        task = asyncio.create_task(poller.observe(account, Mock()))
        await pending.wait()
        if stop == "live":
            assert (await task).status == "LIVE"
        else:
            if stop == "cancel":
                task.cancel()
            errors = {
                "limited": Limited,
                "verify": VerificationStopped,
                "cancel": asyncio.CancelledError,
            }
            with pytest.raises(errors[stop]):
                await task
        assert finished == {"enter", "reflow"}
        reader.douyin_reflow.assert_awaited_once()

    with patch("finintel.collection.live_poll.DOUYIN_DISCOVERY_HEDGE", 0.001):
        asyncio.run(asyncio.wait_for(run(), timeout=1))


def test_offline_uid_never_rechecks_a_previous_binding(monkeypatch: pytest.MonkeyPatch) -> None:
    poller, account, reader = _offline_uid_poll(monkeypatch)
    account.room_binding_revision += 1
    uid_read = asyncio.Event()

    async def slow_enter(*args: object) -> object:
        await uid_read.wait()
        raise TimeoutError

    async def offline(*args: object) -> object:
        uid_read.set()
        return {"status_code": 0, "data": [{"user_live": []}]}

    reader.douyin_enter = AsyncMock(side_effect=slow_enter)
    reader.douyin_status = AsyncMock(side_effect=offline)
    reader.douyin_reflow = AsyncMock(side_effect=AssertionError("旧绑定不能发起房间复核"))
    with patch("finintel.collection.live_poll.DOUYIN_DISCOVERY_HEDGE", 0.001):
        result = asyncio.run(asyncio.wait_for(poller.observe(account, Mock()), timeout=1))
    assert result == Observation(error="OFFLINE_UNCONFIRMED")
    reader.douyin_reflow.assert_not_awaited()


@pytest.mark.parametrize("stop", [Limited("11"), VerificationStopped(), SessionBlocked("EXPIRED")])
def test_enter_block_during_old_room_lookup_prevents_live_handoff(
    stop: Exception, monkeypatch: pytest.MonkeyPatch
) -> None:
    poller, account, reader = _offline_uid_poll(monkeypatch)
    checking, blocked = asyncio.Event(), asyncio.Event()

    async def old_room(*args: object) -> bool:
        checking.set()
        await blocked.wait()
        return False

    async def slow_enter(*args: object) -> object:
        await checking.wait()
        blocked.set()
        raise stop

    monkeypatch.setattr(poller, "_old_room", old_room)
    reader.douyin_enter = AsyncMock(side_effect=slow_enter)
    item = {"user_id": "12345", "live_status": 1, "room_id": "987"}
    reader.douyin_status.return_value = {"status_code": 0, "data": [{"user_live": [item]}]}
    room = {"id": "987", "status": 2, "owner": {"sec_uid": "sec-fixture", "web_rid": "123"}}
    reader.douyin_reflow = AsyncMock(return_value={"status_code": 0, "data": {"room": room}})
    with (
        patch("finintel.collection.live_poll.DOUYIN_DISCOVERY_HEDGE", 0.001),
        pytest.raises(type(stop)) as failure,
    ):
        asyncio.run(asyncio.wait_for(poller.observe(account, Mock()), timeout=1))
    assert failure.value is stop


def test_late_probe_cannot_suppress_eof_recheck(monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        poller, account, _ = _offline_uid_poll(monkeypatch)
        session_id = uuid4()
        completed = datetime.now(UTC)
        eof = completed - timedelta(seconds=1)
        cursor = MonitorCursor(
            state="LIVE",
            last_success_at=completed,
            cursor_data={"session_id": str(session_id), "revision": 7},
        )
        assert probe_started_after(cursor, eof)  # 旧游标兼容
        for invalid in (None, "invalid", eof.replace(tzinfo=None).isoformat(), eof.isoformat()):
            cursor.cursor_data["probe_started_at"] = invalid
            assert not probe_started_after(cursor, eof)
        cursor.cursor_data["probe_started_at"] = (eof - timedelta(seconds=1)).isoformat()
        query = AsyncMock()
        db = AsyncMock()
        db.scalar.side_effect = [cursor, None]
        monkeypatch.setattr(poller, "_poll", query)
        context = AsyncMock()
        context.__aenter__.return_value = db
        monkeypatch.setattr(poller.db, "session", Mock(return_value=context))
        async with asyncio.TaskGroup() as group:
            poller.background = group
            poller.captures[session_id] = group.create_task(asyncio.sleep(0))
            await poller.recheck_capture(account, session_id, eof)
        query.assert_awaited_once_with(account)

    asyncio.run(run())
