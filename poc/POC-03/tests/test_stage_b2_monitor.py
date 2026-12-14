from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from datetime import UTC, datetime
from itertools import count
from pathlib import Path

import pytest
from finintel_poc03 import stage_b2
from finintel_poc03.douyin_web import DouyinUserLiveStatus
from finintel_poc03.models import LiveSnapshot, LiveState, Platform


def _run(tmp_path: Path, *, poll_count: int) -> stage_b2.PlatformRun:
    return stage_b2.PlatformRun(
        platform=Platform.BILIBILI,
        target_url="https://space.bilibili.com/2137589551",
        output_dir=tmp_path,
        media_dir=tmp_path / "media",
        approval_reference="offline-live-monitor-test",
        monitor_poll_interval_s=0.1,
        monitor_max_polls=poll_count,
        monitor_max_duration_s=3600,
        monitor_record_on_live=True,
    )


def _snapshot(state: LiveState, *, provider_session_id: str | None = None) -> LiveSnapshot:
    return LiveSnapshot(
        platform=Platform.BILIBILI,
        account_id="2137589551",
        room_id="545068",
        state=state,
        observed_at=datetime(2026, 12, 14, 8, 0, tzinfo=UTC),
        provider_session_id=provider_session_id,
        evidence_kind="OFFLINE_FIXTURE",
    )


def _clock() -> Callable[[], float]:
    ticks = count()
    return lambda: next(ticks) / 100


def test_bilibili_status_adapter_maps_live_room(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = _run(tmp_path, poll_count=1)
    monkeypatch.setattr(
        stage_b2,
        "_bilibili_room_play_info",
        lambda observed_run, *, requested_room_id, profile: (
            {"live_status": 1, "title": "fixture live"},
            {
                "status": "ROOM_RESOLVED",
                "room": {
                    "room_id": requested_room_id,
                    "uid": profile["expected_uid"],
                    "live_status": 1,
                },
            },
            f"https://live.bilibili.com/{requested_room_id}",
        ),
    )

    snapshot, evidence = stage_b2._probe_bilibili_live_status(
        run,
        room_id=545068,
        profile={"expected_uid": "2137589551"},
    )

    assert snapshot.state == LiveState.LIVE
    assert snapshot.room_id == "545068"
    assert snapshot.title == "fixture live"
    assert evidence["provider_state"] == "LIVE"


@pytest.mark.parametrize(
    ("live_status", "expected"),
    [
        (0, LiveState.OFFLINE),
        (1, LiveState.LIVE),
        (2, LiveState.OFFLINE),
        (99, LiveState.UNKNOWN),
    ],
)
def test_bilibili_live_status_normalization(
    live_status: int,
    expected: LiveState,
) -> None:
    assert stage_b2._bilibili_live_state(live_status) == expected


def test_douyin_status_adapter_preserves_unknown_uid_mapping(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    run = stage_b2.PlatformRun(
        platform=Platform.DOUYIN,
        target_url="https://www.douyin.com/user/sec-fixture",
        output_dir=tmp_path,
        media_dir=tmp_path / "media",
        approval_reference="offline-live-monitor-test",
    )
    profile = stage_b2.DouyinProfileIdentity(
        sec_uid="sec-fixture",
        user_id="123456789",
        web_rid=None,
        evidence={},
    )
    monkeypatch.setattr(
        stage_b2,
        "_probe_douyin_live",
        lambda observed_run, observed_profile: stage_b2.DouyinLiveProbe(
            status=DouyinUserLiveStatus(
                user_id="123456789",
                status=0,
                record_present=False,
                observed_at=datetime(2026, 12, 14, 8, 0, tzinfo=UTC),
            ),
            room=None,
            evidence={"status_source": "DOUYIN_USER_LIVE_STATUS"},
        ),
    )

    snapshot, evidence = stage_b2._probe_douyin_live_status(run, profile=profile)

    assert snapshot.state == LiveState.OFFLINE
    assert snapshot.web_rid is None
    assert snapshot.provider_session_id is None
    assert evidence["provider_state"] == "OFFLINE"


def test_callback_adapter_runs_sync_playwright_probe_outside_event_loop() -> None:
    def probe() -> tuple[LiveSnapshot, dict[str, object]]:
        with pytest.raises(RuntimeError, match="no running event loop"):
            asyncio.get_running_loop()
        return _snapshot(LiveState.OFFLINE), {"state": "OFFLINE"}

    adapter = stage_b2._CallbackLiveStatusAdapter(probe)
    snapshot = asyncio.run(
        adapter.get_live_status(
            "account",
            room_id="545068",
            web_rid=None,
        )
    )

    assert snapshot.state == LiveState.OFFLINE
    assert adapter.last_evidence == {"state": "OFFLINE"}


def test_monitor_records_only_once_for_repeated_live_observation(tmp_path: Path) -> None:
    run = _run(tmp_path, poll_count=3)
    responses = [
        (_snapshot(LiveState.OFFLINE), {"state": "OFFLINE"}),
        (_snapshot(LiveState.LIVE, provider_session_id="session-a"), {"state": "LIVE"}),
        (_snapshot(LiveState.LIVE, provider_session_id="session-a"), {"state": "LIVE"}),
    ]
    record_calls: list[stage_b2.PlatformRun] = []
    sleeps: list[float] = []

    def recorder(observed_run: stage_b2.PlatformRun) -> Path:
        record_calls.append(observed_run)
        path = tmp_path / "live-recording.json"
        path.write_text('{"status":"PASS"}\n', encoding="utf-8")
        return path

    path = stage_b2._run_live_monitor(
        run,
        status_probe=lambda: responses.pop(0),
        recorder=recorder,
        sleeper=sleeps.append,
        clock=_clock(),
    )
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert len(record_calls) == 1
    assert [event["action"] for event in payload["events"]] == [
        "WAITING",
        "LIVE_DETECTED",
        "LIVE_OBSERVED",
    ]
    assert len(payload["recordings"]) == 1
    assert payload["recordings"][0]["status"] == "PASS"
    assert payload["stopped_reason"] == "MAX_POLLS"
    assert sleeps == [0.1, 0.1]


def test_monitor_creates_new_recording_when_live_session_changes(tmp_path: Path) -> None:
    run = _run(tmp_path, poll_count=2)
    responses = [
        (_snapshot(LiveState.LIVE, provider_session_id="session-a"), {"state": "LIVE"}),
        (_snapshot(LiveState.LIVE, provider_session_id="session-b"), {"state": "LIVE"}),
    ]
    record_calls: list[str] = []

    def recorder(observed_run: stage_b2.PlatformRun) -> Path:
        del observed_run
        record_calls.append(f"record-{len(record_calls) + 1}")
        path = tmp_path / "live-recording.json"
        path.write_text('{"status":"PASS"}\n', encoding="utf-8")
        return path

    path = stage_b2._run_live_monitor(
        run,
        status_probe=lambda: responses.pop(0),
        recorder=recorder,
        sleeper=lambda _delay: None,
        clock=_clock(),
    )
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert record_calls == ["record-1", "record-2"]
    assert [event["action"] for event in payload["events"]] == [
        "LIVE_DETECTED",
        "SESSION_CHANGED",
    ]
    assert [item["session_key"] for item in payload["recordings"]] == [
        "session-a",
        "session-b",
    ]


def test_monitor_does_not_record_unknown_or_offline(tmp_path: Path) -> None:
    run = _run(tmp_path, poll_count=2)
    responses = [
        (_snapshot(LiveState.UNKNOWN), {"state": "UNKNOWN"}),
        (_snapshot(LiveState.OFFLINE), {"state": "OFFLINE"}),
    ]
    record_calls: list[stage_b2.PlatformRun] = []

    def recorder(observed_run: stage_b2.PlatformRun) -> Path:
        record_calls.append(observed_run)
        return tmp_path / "unexpected.json"

    path = stage_b2._run_live_monitor(
        run,
        status_probe=lambda: responses.pop(0),
        recorder=recorder,
        sleeper=lambda _delay: None,
        clock=_clock(),
    )
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert not record_calls
    assert payload["recordings"] == []
    assert [event["provider_state"] for event in payload["events"]] == [
        "UNKNOWN",
        "OFFLINE",
    ]


def test_failed_recording_is_not_retried_for_the_same_session(tmp_path: Path) -> None:
    run = _run(tmp_path, poll_count=2)
    responses = [
        (_snapshot(LiveState.LIVE, provider_session_id="session-a"), {"state": "LIVE"}),
        (_snapshot(LiveState.LIVE, provider_session_id="session-a"), {"state": "LIVE"}),
    ]
    attempts = 0

    def recorder(observed_run: stage_b2.PlatformRun) -> Path:
        nonlocal attempts
        del observed_run
        attempts += 1
        raise RuntimeError("fixture recording failure")

    path = stage_b2._run_live_monitor(
        run,
        status_probe=lambda: responses.pop(0),
        recorder=recorder,
        sleeper=lambda _delay: None,
        clock=_clock(),
    )
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert attempts == 1
    assert len(payload["recordings"]) == 1
    assert payload["recordings"][0]["status"] == "FAILED"
    assert payload["recordings"][0]["error"] == {"message": "fixture recording failure"}


def test_monitor_propagates_recording_fail_result(tmp_path: Path) -> None:
    run = _run(tmp_path, poll_count=1)
    responses = [
        (_snapshot(LiveState.LIVE, provider_session_id="session-a"), {"state": "LIVE"}),
    ]

    def recorder(observed_run: stage_b2.PlatformRun) -> Path:
        del observed_run
        path = tmp_path / "live-recording.json"
        path.write_text(
            '{"status":"FAIL","checks":{"spool_six_second_boundaries":false}}\n',
            encoding="utf-8",
        )
        return path

    path = stage_b2._run_live_monitor(
        run,
        status_probe=lambda: responses.pop(0),
        recorder=recorder,
        sleeper=lambda _delay: None,
        clock=_clock(),
    )
    payload = json.loads(path.read_text(encoding="utf-8"))

    assert payload["recordings"][0]["status"] == "FAILED"
    assert payload["recordings"][0]["recording_status"] == "FAIL"
    assert payload["recordings"][0]["failed_checks"] == ["spool_six_second_boundaries"]
