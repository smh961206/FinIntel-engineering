"""双平台业务巡检按有效观测和录制事实判断，不访问真实平台。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.auth.handoff import Binding, BusinessVerification
from finintel.db.models import (
    LiveSession,
    MonitorCursor,
    NoticeObservation,
    RecordingLease,
    RecordingRun,
)
from finintel.notice_live import (
    COLLECTOR,
    COLLECTOR_WAIT,
    HANDOFF,
    VERIFY,
    LiveAssessment,
    Watch,
    handoff_evidence,
    live_signals,
    missing_session,
    monitor_signals,
    recording_signals,
)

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


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_transient_identity_and_monitor_failures_recover_independently(platform: str) -> None:
    other = "bilibili" if platform == "douyin" else "douyin"
    a = watch(platform, age=75, reason="ERROR")
    b = watch(other)
    assert a.cursor
    a.cursor.next_poll_at = NOW + 5 * SECOND
    credentials = {platform: ("UNKNOWN", NOW), other: ("VALID", NOW)}
    assert not monitor_signals([a, b], credentials, {}, NOW)
    alerts = monitor_signals([a, b], credentials, {}, NOW + SECOND)
    assert [(s.reason, s.platform) for s in alerts] == [("MONITOR_FAILED", platform)]
    # 仅登录复核恢复不能清除监控失败。新的有效直播观测可以独立恢复。
    credentials[platform] = ("VALID", NOW + SECOND)
    assert monitor_signals([a, b], credentials, {}, NOW + SECOND)[0].key == alerts[0].key
    a.cursor.state = "OFFLINE"
    a.cursor.cursor_data = {"checked": (NOW + SECOND).isoformat()}
    a.cursor.last_success_at = NOW + SECOND
    credentials[platform] = ("UNKNOWN", NOW + SECOND)
    assert not monitor_signals([a, b], credentials, {}, NOW + SECOND)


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
    assert (
        recording_signals(a, live, run, lease, False, memory, NOW)[0].reason == "RECORDING_STALLED"
    )
    run.process_info["stream_first_media_after_reconnect_at"] = (NOW + SECOND).isoformat()
    assert not recording_signals(a, live, run, lease, False, memory, NOW + SECOND)
    run.process_info = {"manual_stop": True}
    assert not recording_signals(a, live, run, None, True, memory, NOW)
    run.ended_at = NOW - SECOND
    run.process_info = {"stop_reason": "STREAM_ENDED"}
    c.cursor_data["probe_started_at"] = (NOW - 2 * SECOND).isoformat()
    assert not recording_signals(a, live, run, None, False, memory, NOW)
    assert "missing_since" not in memory


def test_cooldown_expires_without_clearing_verification() -> None:
    room = watch(reason="VERIFY")
    assert room.cursor
    room.cursor.cursor_data["limited_until"] = (NOW + SECOND).isoformat()
    assert sorted(
        s.reason for s in monitor_signals([room], {"douyin": ("VALID", NOW)}, {}, NOW)
    ) == [
        "MONITOR_LIMITED",
        "MONITOR_PAUSED",
    ]
    assert [
        s.reason for s in monitor_signals([room], {"douyin": ("VALID", NOW)}, {}, NOW + SECOND)
    ] == ["MONITOR_PAUSED"]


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


@pytest.mark.parametrize("state", ["EXPIRED", "UNREADABLE", "REVOKED"])
def test_invalid_credential_supersedes_pending_check_and_requires_new_probe(state: str) -> None:
    a = watch()
    assert a.cursor
    opened = NOW - 120 * SECOND
    data = {
        "opened": opened.isoformat(),
        "identity": True,
        "phase": "checking",
        "event": "checking",
        "scope": [[str(a.account), a.revision]],
    }
    checking = monitor_signals([a], {"douyin": ("UNKNOWN", NOW)}, data, NOW)[0]
    data = handoff_evidence(data, state, NOW, NOW, monitored=True)
    invalid = monitor_signals([a], {"douyin": (state, NOW)}, data, NOW)
    assert len(invalid) == 1
    assert invalid[0].reason == "AUTH_INVALID"
    assert invalid[0].key == checking.key == VERIFY
    assert "复核" not in invalid[0].title
    checked = NOW + SECOND
    data = handoff_evidence(data, "VALID", checked, checked, monitored=True)
    credentials = {"douyin": ("VALID", checked)}
    a.cursor.last_success_at = checked + 2 * SECOND
    # 探测完成晚于授权恢复，但发起于授权无效时，不得作为恢复依据。
    a.cursor.cursor_data["probe_started_at"] = NOW.isoformat()
    pending = monitor_signals([a], credentials, data, checked + 3 * SECOND)[0]
    assert pending.key == VERIFY
    assert pending.evidence != checking.evidence
    assert not monitor_signals([], credentials, data, checked + 3 * SECOND)
    a.cursor.cursor_data["probe_started_at"] = (checked + SECOND).isoformat()
    assert not monitor_signals([a], credentials, data, checked + 3 * SECOND)


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
def test_stall_retained_across_run_lease_and_delayed_or_future_media(platform: str) -> None:
    a = watch(platform)
    assert a.cursor
    live = LiveSession(id=uuid4(), account_id=a.account, state="ACTIVE", platform_state="LIVE")
    a.cursor.state = "LIVE"
    a.cursor.cursor_data = {"session_id": str(live.id)}
    run = RecordingRun(
        id=uuid4(),
        session_id=live.id,
        state="RECORDING",
        started_at=NOW - 100 * SECOND,
        fence=1,
        process_info={
            "media_stall_at": NOW.isoformat(),
            "input_first_media_at": (NOW - 90 * SECOND).isoformat(),
        },
    )
    lease = RecordingLease(
        account_id=a.account,
        session_id=live.id,
        owner_id=str(run.id),
        fence=1,
        expires_at=NOW + 180 * SECOND,
    )
    memory: dict[str, object] = {}
    (stalled,) = recording_signals(a, live, run, lease, True, memory, NOW)
    run.state = "STOPPED"
    run.ended_at = NOW + SECOND
    run.process_info["stop_reason"] = "STREAM_ENDED"
    assert recording_signals(a, live, run, None, False, memory, NOW + 2 * SECOND) == [stalled]
    run = RecordingRun(
        id=uuid4(),
        session_id=live.id,
        state="STARTING",
        started_at=NOW + 10 * SECOND,
        fence=2,
        process_info={},
    )
    pending = recording_signals(a, live, run, lease, False, memory, NOW + 10 * SECOND)
    assert [s.reason for s in pending] == ["RECORDING_LEASE", "RECORDING_STALLED"]
    lease.owner_id, lease.fence = str(run.id), run.fence
    for t in (10, 65, 70):
        # 模拟 Scheduler 重启后读取已有观察行。
        memory = dict(memory)
        assert recording_signals(a, live, run, lease, False, memory, NOW + t * SECOND) == [stalled]
    run.process_info = {
        "input_first_media_at": (NOW + 9 * SECOND).isoformat(),
        "input_last_media_at": (NOW + 80 * SECOND).isoformat(),
    }
    assert recording_signals(a, live, run, lease, False, memory, NOW + 72 * SECOND) == [stalled]
    live.state = "SUSPECT_END"
    assert recording_signals(a, live, run, lease, False, memory, NOW + 73 * SECOND) == [stalled]
    live.state = "ACTIVE"
    for kind in ("manual_stop", "closed", "binding"):
        scope = LiveAssessment()
        if kind == "manual_stop":
            run.process_info["manual_stop"] = True
        elif kind == "closed":
            live.state = "CLOSED"
        else:
            memory["revision"] = a.revision - 1
        assert not recording_signals(
            a, live, run, lease, False, dict(memory), NOW + 74 * SECOND, assessment=scope
        )
        assert stalled.key in scope.resolutions
        assert "收到" not in scope.resolutions[stalled.key]
        run.process_info.pop("manual_stop", None)
        live.state = "ACTIVE"
        memory["revision"] = a.revision
    run.process_info = {"input_last_media_at": (NOW + 74 * SECOND).isoformat()}
    scope = LiveAssessment()
    assert not recording_signals(
        a, live, run, lease, False, memory, NOW + 75 * SECOND, assessment=scope
    )
    assert "收到" in scope.resolutions[stalled.key]


def test_initial_collector_wait_is_unknown_until_registration_and_persists_across_restart() -> None:
    db = AsyncMock()
    db.add = MagicMock()
    db.get.return_value = None
    db.execute.return_value = MagicMock()
    db.scalar.return_value = uuid4()
    scope = LiveAssessment()
    assert not asyncio.run(live_signals(db, NOW, assessment=scope))
    assert scope.unverified_prefixes
    assert db.scalar.await_count == 1
    waiting = db.add.call_args.args[0]
    assert isinstance(waiting, NoticeObservation)
    assert waiting.key == COLLECTOR_WAIT
    for age in (90, 91, 300):
        scope = LiveAssessment()
        db.get.side_effect = [None, None, waiting]
        alerts = asyncio.run(live_signals(db, NOW + age * SECOND, assessment=scope))
        assert [alert.reason for alert in alerts] == ([] if age == 90 else ["MONITOR_STALE"])
        assert scope.unverified_prefixes
    db.scalar.return_value = None
    db.get.side_effect = [None, None, waiting]
    db.execute.return_value = MagicMock()
    db.execute.return_value.all.return_value = []
    db.scalars.return_value = []
    scope = LiveAssessment()
    assert not asyncio.run(live_signals(db, NOW + 310 * SECOND, assessment=scope))
    assert not scope.unverified_prefixes
    db.delete.assert_awaited_once_with(waiting)


def test_unknown_collector_capability_preserves_alerts_and_explicit_auth_failure() -> None:
    db = AsyncMock()
    db.add = MagicMock()
    db.scalar.return_value = uuid4()
    incomplete = NoticeObservation(key=COLLECTOR, data={}, observed_at=NOW)
    opened = NOW - 120 * SECOND
    handoff = NoticeObservation(
        key=HANDOFF,
        data={
            "phase": "checking",
            "opened": opened.isoformat(),
            "identity": True,
            "scope": [[str(uuid4()), 3]],
            "event": "checking",
        },
        observed_at=opened,
    )
    db.get.side_effect = [incomplete, handoff, None]
    db.execute.return_value = MagicMock()
    db.execute.return_value.first.return_value = ("UNREADABLE", NOW)
    scope = LiveAssessment()
    (alert,) = asyncio.run(live_signals(db, NOW, assessment=scope))
    assert "recording:" in scope.unverified_prefixes
    assert alert.key == VERIFY
    assert alert.reason == "AUTH_INVALID"
    assert handoff.data["invalid_at"] == NOW.isoformat()
    db.get.side_effect = [None, handoff, db.add.call_args.args[0]]
    db.execute.return_value.first.return_value = ("VALID", NOW + SECOND)
    assert not asyncio.run(live_signals(db, NOW + 2 * SECOND, assessment=scope))
    assert "auth:" in scope.unverified_prefixes
    assert handoff.data["phase"] == "checking"
    assert handoff.data["valid_after"] == (NOW + SECOND).isoformat()


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize(
    "outcome",
    [
        "LIVE",
        "OFFLINE",
        "UNKNOWN",
        "RESUME",
        "STALE",
        "ROOM",
        "STOPPING",
        "STREAM_ENDED",
        "FINALIZE",
        "PUBLISH",
    ],
)
def test_new_stall_waits_for_fresh_poll_or_bounded_timeout(platform: str, outcome: str) -> None:
    a = watch(platform, age=13)
    c = a.cursor
    assert c
    live = LiveSession(id=uuid4(), account_id=a.account, state="ACTIVE", platform_state="LIVE")
    c.state = "LIVE"
    c.cursor_data = {
        "session_id": str(live.id),
        "probe_started_at": (NOW - 14 * SECOND).isoformat(),
    }
    run = RecordingRun(
        id=uuid4(),
        session_id=live.id,
        state="RECORDING",
        started_at=NOW - 60 * SECOND,
        fence=2,
        process_info={"media_stall_at": NOW.isoformat()},
    )
    lease = RecordingLease(
        account_id=a.account,
        session_id=live.id,
        owner_id=str(run.id),
        fence=2,
        expires_at=NOW + 120 * SECOND,
    )
    memory: dict[str, object] = {}

    def check(t: int, stalled: bool = True) -> list[str]:
        return [
            s.reason
            for s in recording_signals(a, live, run, lease, stalled, memory, NOW + t * SECOND)
        ]

    assert check(10) == []
    c.last_success_at = NOW + 15 * SECOND
    assert check(15) == []  # 停滞之前发起的慢请求
    if outcome in {"STALE", "ROOM", "STOPPING", "STREAM_ENDED", "FINALIZE", "PUBLISH"}:
        if outcome == "ROOM":
            live.external_session_key = "room"
            c.cursor_data.update(
                probe_started_at=(NOW + SECOND).isoformat(), provider_room_id="other"
            )
        if outcome == "STOPPING":
            run.state = "STOPPING"
        if outcome in {"STREAM_ENDED", "FINALIZE", "PUBLISH"}:
            run.ended_at = NOW + 16 * SECOND
            run.state = "STOPPED" if outcome == "STREAM_ENDED" else "INTERRUPTED"
            if outcome == "STREAM_ENDED":
                run.process_info["stop_reason"] = outcome
            else:
                run.process_info["stop_error_stage"] = outcome
            c.cursor_data["probe_started_at"] = (NOW + SECOND).isoformat()
        assert check(31, outcome in {"STALE", "ROOM"}) == []
        assert check(70, outcome in {"STALE", "ROOM"}) == []
        if outcome == "STOPPING":
            live.state = "SUSPECT_END"
            assert check(80, False) == []
        else:
            c.last_success_at = NOW + 76 * SECOND
            c.cursor_data.update(
                probe_started_at=(NOW + 73 * SECOND).isoformat(),
                provider_room_id=live.external_session_key,
            )
            assert check(77) == ["RECORDING_STALLED"]
    elif outcome == "RESUME":
        run.process_info["input_last_media_at"] = (NOW + 16 * SECOND).isoformat()
        assert check(17, False) == check(45, False) == []
        assert not memory.get("stalled_since")
    elif outcome == "OFFLINE":
        c.state = live.platform_state = "OFFLINE"
        live.state = "SUSPECT_END"
        assert check(18, False) == check(60, False) == []
        live.state = "CLOSED"
        assert check(120, False) == []
        assert not memory.get("stall_pending")
    elif outcome == "UNKNOWN":
        c.state = live.platform_state = "UNKNOWN"
        assert check(29) == []
        assert check(30) == ["RECORDING_STALLED"]
    else:
        c.cursor_data["probe_started_at"] = (NOW + SECOND).isoformat()
        assert check(16) == ["RECORDING_STALLED"]
        live.state = "SUSPECT_END"
        assert check(22, False) == ["RECORDING_STALLED"]


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize("reason", ["OFFLINE", "STREAM_ENDED", "FINALIZE", "PUBLISH"])
def test_closing_waits_for_new_probe_before_missing_alarm(platform: str, reason: str) -> None:
    a = watch(platform)
    live = LiveSession(
        id=uuid4(),
        account_id=a.account,
        state="ACTIVE",
        platform_state="LIVE",
        external_session_key="room",
    )
    c = a.cursor
    assert c
    c.state = "LIVE"
    c.cursor_data = {
        "session_id": str(live.id),
        "provider_room_id": "room",
        "probe_started_at": (NOW - SECOND).isoformat(),
    }
    run = RecordingRun(
        id=uuid4(),
        state="INTERRUPTED",
        ended_at=NOW,
        process_info={"stop_error_stage": reason}
        if reason in {"FINALIZE", "PUBLISH"}
        else {"stop_reason": reason},
    )
    memory: dict[str, object] = {}
    for age in (1, 62):
        c.last_success_at = NOW + age * SECOND
        assert not recording_signals(a, live, run, None, False, memory, c.last_success_at)
    for age in (63, 123):
        c.last_success_at = NOW + age * SECOND
        c.cursor_data["probe_started_at"] = (c.last_success_at - SECOND).isoformat()
        signals = recording_signals(a, live, run, None, False, memory, c.last_success_at)
        assert [item.reason for item in signals] == (["RECORDING_MISSING"] if age == 123 else [])


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
@pytest.mark.parametrize("state", ["EXPIRED", "UNREADABLE", None])
def test_auth_is_checked_even_without_collector_registration(
    platform: str, state: str | None
) -> None:
    db = AsyncMock()
    db.add = MagicMock()
    db.scalar.return_value = uuid4()
    db.get.return_value = None
    db.execute.return_value = MagicMock()
    db.execute.return_value.all.return_value = [(platform, 2, state, NOW)]
    scope = LiveAssessment()
    alerts = asyncio.run(live_signals(db, NOW, assessment=scope))
    assert [(a.reason, a.platform) for a in alerts] == [("AUTH_INVALID", platform)]
    assert "recording:" in scope.unverified_prefixes
    assert "auth:" in scope.unverified_prefixes


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
def test_fresh_live_without_session_needs_repeated_matching_observations(platform: str) -> None:
    w = replace(watch(platform), verified=True)
    scope = LiveAssessment()
    memory: dict[str, object] = {}
    cursor = w.cursor
    assert cursor
    cursor.state = "LIVE"
    cursor.cursor_data["provider_room_id"] = "fixture-room"
    assert not missing_session(replace(w, verified=False), memory, NOW, scope)
    assert not memory
    assert not missing_session(w, memory, NOW, scope)
    assert not missing_session(w, memory, NOW + 60 * SECOND, scope)
    cursor.last_success_at = NOW + 59 * SECOND
    assert not missing_session(w, memory, NOW + 60 * SECOND, scope)
    cursor.last_success_at = NOW + 60 * SECOND
    signal = missing_session(w, memory, NOW + 60 * SECOND, scope)
    assert signal
    assert signal.reason == "MONITOR_SESSION_MISSING"
    assert signal.object_id == w.account
    assert "fixture-room" not in repr(signal)
    cursor.state = "UNKNOWN"
    assert not missing_session(w, memory, NOW + 61 * SECOND, scope)
    assert signal.key in scope.unverified_prefixes
    cursor.state = "LIVE"
    cursor.last_success_at = NOW + 62 * SECOND
    cursor.cursor_data["provider_room_id"] = "other"
    assert not missing_session(w, memory, NOW + 62 * SECOND, scope)
    cursor.last_success_at = NOW + 150 * SECOND
    assert not missing_session(w, memory, NOW + 150 * SECOND, scope)
    cursor.state = "OFFLINE"
    assert not missing_session(w, memory, NOW + 151 * SECOND, scope)
    assert not memory


def test_patrol_backs_off_only_until_snapshot_recovers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from finintel import notice_inspection as inspection

    delays = []

    async def sleep(delay: float) -> None:
        delays.append(delay)
        if len(delays) == 4:
            raise asyncio.CancelledError

    inspect = AsyncMock(side_effect=[TimeoutError, TimeoutError, TimeoutError, None])
    mark = AsyncMock()
    monkeypatch.setattr(inspection, "retry_snapshot", inspect)
    monkeypatch.setattr(inspection, "mark_inspection_failed", mark)
    monkeypatch.setattr(asyncio, "sleep", sleep)
    with pytest.raises(asyncio.CancelledError):
        asyncio.run(inspection.patrol(MagicMock(), AsyncMock()))
    assert delays == [20, 30, 30, 10]
    assert mark.await_count == 3
