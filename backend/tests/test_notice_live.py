"""双平台业务巡检按有效观测和录制事实判断，不访问真实平台。"""

import asyncio
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest

from finintel.auth.handoff import Binding, BusinessVerification
from finintel.db.models import LiveSession, MonitorCursor, RecordingLease, RecordingRun
from finintel.notice_live import Watch, monitor_signals, recording_signals

NOW = datetime(2026, 12, 26, 7, tzinfo=UTC)
SECOND = timedelta(seconds=1)


def watch(platform: str = "douyin", age: int = 0, reason: str | None = None) -> Watch:
    account = uuid4()
    cursor = MonitorCursor(
        account_id=account,
        kind="live",
        state="UNKNOWN" if reason else "OFFLINE",
        last_success_at=NOW - SECOND * age,
        cursor_data={"reason": reason, "checked": NOW.isoformat()},
    )
    return Watch(account, "合成账号", platform, 3, cursor, NOW - SECOND * age)


def test_business_handoff_is_nonblocking_and_does_not_publish_lease() -> None:
    async def exercise() -> None:
        channel = BusinessVerification()
        channel.observations = asyncio.Queue(3)
        waiting = asyncio.create_task(channel.offer(identity=True))
        await asyncio.wait_for(channel.available.wait(), 1)
        identifier = channel.id
        assert identifier
        current = channel.access(identifier, Binding(owner=uuid4(), proof="a" * 64), claim=True)
        assert await waiting is current
        channel.close(completed=True)
        events = [channel.observations.get_nowait() for _ in range(3)]
        assert [(s, i) for _, s, i in events] == [
            ("pending", True),
            ("claimed", True),
            ("checking", True),
        ]
        assert len({t for t, _, _ in events}) == 1
        assert str(identifier) not in repr(events)

    asyncio.run(exercise())


def test_auth_recovery_waits_for_new_observation_not_only_claim() -> None:
    a = watch(age=10)
    b = watch(platform="bilibili")
    opened = NOW - SECOND * 5
    data = {
        "opened": opened.isoformat(),
        "identity": True,
        "phase": "checking",
        "event": "checking",
        "scope": [[str(a.account), a.revision]],
    }
    credentials = {"douyin": ("VALID", NOW - SECOND), "bilibili": ("VALID", NOW)}
    assert [s.reason for s in monitor_signals([a, b], credentials, data, NOW)] == ["AUTH_VERIFY"]
    assert a.cursor
    a.cursor.last_success_at = NOW
    assert not monitor_signals([a, b], credentials, data, NOW)
    data["phase"] = "claimed"
    assert monitor_signals([a, b], credentials, data, NOW)[0].reason == "AUTH_VERIFY"


@pytest.mark.parametrize(
    ("age", "reason", "expected"),
    [
        (75, None, None),
        (76, None, "MONITOR_STALE"),
        (0, "PAUSED", "MONITOR_PAUSED"),
        (1, "BINDING", "MONITOR_PAUSED"),
        (1, "VERIFY", "MONITOR_PAUSED"),
        (2, "LIMITED", "MONITOR_LIMITED"),
        (76, "ERROR", "MONITOR_FAILED"),
        (20, "ERROR", None),
    ],
)
def test_monitor_boundaries(age: int, reason: str | None, expected: str | None) -> None:
    a = watch(age=age, reason=reason)
    assert a.cursor
    a.cursor.next_poll_at = NOW + SECOND * 10
    result = monitor_signals([a, watch()], {"douyin": ("UNKNOWN", NOW)}, {}, NOW)
    assert [s.reason for s in result] == ([expected] if expected else [])


def test_missing_cursor_and_platform_block_are_not_per_account_failures() -> None:
    a = Watch(uuid4(), "新账号", "douyin", 1, None, NOW)
    credentials = {"douyin": ("VALID", NOW)}
    assert not monitor_signals([a], credentials, {}, NOW + 75 * SECOND)
    assert monitor_signals([a], credentials, {}, NOW + 76 * SECOND)[0].reason == "MONITOR_STALE"
    assert len(monitor_signals([a, watch(age=99)], {"douyin": ("EXPIRED", NOW)}, {}, NOW)) == 1


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
def test_recording_retry_is_same_wait_and_only_fresh_matching_media_heals(platform: str) -> None:
    a = watch(platform)
    live = LiveSession(id=uuid4(), account_id=a.account, state="ACTIVE", platform_state="LIVE")
    c = a.cursor
    assert c
    c.state = "LIVE"
    c.cursor_data = {"session_id": str(live.id)}
    run = RecordingRun(id=uuid4(), state="FAILED", ended_at=NOW, process_info={})
    memory: dict[str, object] = {}
    for age in (0, 59, 60):
        run.id = uuid4()
        result = recording_signals(a, live, run, None, False, memory, NOW + age * SECOND)
        assert [s.reason for s in result] == (["RECORDING_MISSING"] if age == 60 else [])
    c.state = "UNKNOWN"
    assert (
        recording_signals(a, live, run, None, False, memory, NOW + 65 * SECOND)[0].reason
        == "RECORDING_MISSING"
    )
    c.state = "LIVE"
    run.state = "RECORDING"
    run.ended_at = None
    run.started_at = NOW
    run.fence = 1
    run.process_info = {"input_first_media_at": NOW.isoformat()}
    lease = RecordingLease(
        account_id=a.account, session_id=live.id, fence=2, expires_at=NOW + SECOND * 90
    )
    assert recording_signals(a, live, run, lease, False, memory, NOW)[0].reason == "RECORDING_LEASE"
    lease.owner_id = str(run.id)
    lease.fence = 1
    assert (
        recording_signals(a, live, run, lease, True, memory, NOW)[0].reason == "RECORDING_STALLED"
    )
    assert not recording_signals(a, live, run, lease, False, memory, NOW)
    run.process_info = {"manual_stop": True}
    assert not recording_signals(a, live, run, None, True, memory, NOW)
    run.ended_at = NOW - SECOND
    run.process_info = {"stop_reason": "STREAM_ENDED"}
    c.cursor_data["probe_started_at"] = (NOW - 2 * SECOND).isoformat()
    assert not recording_signals(a, live, run, None, False, memory, NOW)
    assert "missing_since" not in memory


def test_platform_pause_does_not_clear_unrelated_room_rejection() -> None:
    room = watch(reason="PAUSED")
    cooldown = watch(reason="LIMITED")
    assert cooldown.cursor
    cooldown.cursor.next_poll_at = NOW + SECOND * 30
    items = monitor_signals([room, cooldown, watch(age=100)], {"douyin": ("EXPIRED", NOW)}, {}, NOW)
    assert sorted(item.reason for item in items) == [
        "AUTH_INVALID",
        "MONITOR_LIMITED",
        "MONITOR_PAUSED",
    ]
    assert next(item.object_id for item in items if item.reason == "MONITOR_PAUSED") == room.account
