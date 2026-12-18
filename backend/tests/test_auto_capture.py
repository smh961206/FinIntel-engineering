"""双平台自动录制的开关、房间归属和媒体边界。"""

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.auth.bili_media import media_host
from finintel.auth.platform_sessions import SessionLease
from finintel.collection.live_poll import LivePoll
from finintel.collection.rooms import Observation
from finintel.config.loader import ConfigLoadError, load_effective_settings
from finintel.config.models import Role
from finintel.db.models import PlatformAccount
from finintel.recording.douyin import douyin_flv
from finintel.recording.preflight import PreflightBlocked
from test_config import CONFIG_DIR, environment


def test_auto_configuration(tmp_path: Path) -> None:
    env = environment(tmp_path)
    env.update(FININTEL_CAPTURE_ENABLED="true", FININTEL_MODE="auto_record")
    with pytest.raises(ConfigLoadError):
        load_effective_settings(role=Role.API, config_dir=CONFIG_DIR, environment=env)
    del env["FININTEL_SESSION_KEY_FILE"], env["FININTEL_PROVIDER_KEY_FILE"]
    env.update(
        FININTEL_PLATFORM_KEY_FILE=str(tmp_path / "platform"),
        FININTEL_COLLECTOR_DB_PASSWORD_FILE=str(tmp_path / "db"),
    )
    settings = load_effective_settings(role=Role.COLLECTOR, config_dir=CONFIG_DIR, environment=env)
    assert settings.runtime.capture_enabled
    assert not settings.runtime.paid_calls_enabled
    reviewed = load_effective_settings(
        role=Role.COLLECTOR,
        config_dir=CONFIG_DIR,
        environment={**env, "AUTO_RECORD_REVIEW_REDIRECT_RUN": str(uuid4())},
    )
    assert reviewed.runtime == settings.runtime
    for k, v in [
        ("BILI_REVIEW_REDIRECT_RUN", str(uuid4())),
        ("BILI_TRIAL_SESSION", str(uuid4())),
        ("FININTEL_CAPTURE_ENABLED", "false"),
        ("FININTEL_PAID_CALLS_ENABLED", "true"),
    ]:
        with pytest.raises(ConfigLoadError):
            load_effective_settings(
                role=Role.COLLECTOR, config_dir=CONFIG_DIR, environment={**env, k: v}
            )


@pytest.mark.parametrize(
    "change",
    [
        {"id_str": "987"},
        {"id": 987},
        {"status": 4},
        {"owner": {"sec_uid": "other"}},
        {"owner": {"sec_uid": "fixture", "web_rid": "456"}},
        {"is_paid": True},
        {"stream_url": {"drm": True}},
        {
            "stream_url": {
                "flv_pull_url": {"SD1": "https://pull-flv-x.douyincdn.com.invalid/live/a.flv?x=1"}
            }
        },
    ],
)
def test_douyin_guard(change: dict[str, Any]) -> None:
    url = "https://pull-flv-x.douyincdn.com/live/a.flv?x=1"
    room = {
        "status": 2,
        "owner": {"sec_uid": "fixture"},
        "id_str": "789",
        "stream_url": {"flv_pull_url": {"SD1": url}},
    }
    payload: dict[str, object] = {"status_code": 0, "data": {"data": [room]}}
    assert douyin_flv(payload, "fixture", "789", "123") == url
    with pytest.raises(ValueError, match="官方 FLV"):
        media_host(url)
    room.update(change)
    with pytest.raises(PreflightBlocked):
        douyin_flv(payload, "fixture", "789", "123")


def test_same_platform_parallel() -> None:
    async def run() -> None:
        sessions = Mock()
        lease = Mock(spec=SessionLease)
        sessions.acquire = AsyncMock(return_value=lease)
        sessions.store.active = AsyncMock(return_value=Mock())
        first, second = uuid4(), uuid4()
        callback = AsyncMock()
        async with asyncio.TaskGroup() as group:
            poller = LivePoll(
                Mock(), sessions, Mock(), "bilibili", background=group, on_live=callback
            )
            from unittest.mock import patch

            with (
                patch.object(poller, "current", AsyncMock()),
                patch.object(poller, "observe", AsyncMock(return_value=Observation("LIVE"))),
                patch.object(poller, "save", AsyncMock(side_effect=[first, second, first])),
            ):
                for _ in range(3):
                    await poller.poll(Mock(spec=PlatformAccount))
                assert set(poller.captures) == {first, second}
        assert callback.await_count == 2
        assert not poller.captures

    asyncio.run(run())


def test_retry_is_bound_to_original_window_and_authorization() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    start = now - timedelta(minutes=5)
    run = RecordingRun(
        id=uuid4(),
        run_no=2,
        ended_at=now,
        state="FAILED",
        process_info={
            "auto_identity": "one",
            "synthetic": False,
            "continuous": True,
            "media_requested": True,
            "media_failure": "NETWORK",
            "stop_reason": "PRECHECK",
            "reconnect_attempt": 1,
            "retry_since": start.isoformat(),
        },
    )
    retry = automatic_retry(run, "one", now)
    assert retry
    assert retry.attempt == 2
    assert retry.since == start
    assert automatic_retry(run, "two", now) is None
    assert automatic_retry(run, "one", now + timedelta(microseconds=1)) is None
    original = dict(run.process_info)
    for change in (
        {"manual_stop": True},
        {"error_code": "PERMISSION_DENIED"},
        {"media_failure": "REDIRECT_REJECTED"},
        {"stop_reason": "STORAGE"},
        {"pid": 1},
        {"reconnect_attempt": 3},
        {"retry_since": "invalid"},
    ):
        run.process_info = {**original, **change}
        assert automatic_retry(run, "one", now) is None


def test_redirect_review_stays_bound_to_the_failure() -> None:
    from datetime import UTC, datetime, timedelta

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    run = RecordingRun(
        id=uuid4(),
        run_no=3,
        state="FAILED",
        ended_at=now,
        process_info={
            "auto_identity": "fixture",
            "continuous": True,
            "synthetic": False,
            "stop_reason": "PRECHECK",
            "media_requested": True,
            "reconnect_attempt": 2,
            "media_failure": "REDIRECT_REJECTED",
        },
    )
    assert automatic_retry(run, "fixture", now) is None
    retry = automatic_retry(run, "fixture", now, reviewed_redirect=run.id)
    assert retry
    assert retry.attempt == 0
    assert automatic_retry(run, "fixture", now, reviewed_redirect=uuid4()) is None
    assert automatic_retry(run, "different", now, reviewed_redirect=run.id) is None
    run.run_no = 4
    run.process_info["reconnect_attempt"] = 3
    later = now + timedelta(minutes=15)
    assert automatic_retry(run, "fixture", later) is None
    reviewed = automatic_retry(run, "fixture", later, reviewed_redirect=run.id)
    assert reviewed
    assert reviewed.attempt == 0
    assert reviewed.observed_after == now
    for field in ("pid", "error_code", "manual_stop", "media_started", "continued_from"):
        run.process_info[field] = True
        assert automatic_retry(run, "fixture", later, reviewed_redirect=run.id) is None
        del run.process_info[field]


def test_bili_reconnect_counts_consecutive_faults_only() -> None:
    from datetime import UTC, datetime

    from finintel.db.models import RecordingRun
    from finintel.recording.retry import automatic_retry

    now = datetime.now(UTC)
    run = RecordingRun(
        id=uuid4(),
        run_no=8,
        state="STOPPED",
        ended_at=now,
        process_info={
            "auto_identity": "fixture",
            "continuous": True,
            "synthetic": False,
            "stop_reason": "NETWORK",
            "media_requested": True,
            "media_started": True,
            "reconnect_attempt": 3,
            "start_ms": 900_000,
            "last_end_ms": 1_200_000,
            "gaps": [{"end_ms": 900_000}],
        },
    )
    assert automatic_retry(run, "fixture", now) is None
    run.process_info["retry_policy"] = "bili_incident_v1"
    retry = automatic_retry(run, "fixture", now)
    assert retry
    assert retry.attempt == 1
    assert retry.anchor == run.id
    run.process_info["gaps"].append({"end_ms": 900_001})
    assert automatic_retry(run, "fixture", now) is None
    run.process_info["gaps"] = []
    run.process_info["last_end_ms"] -= 1
    assert automatic_retry(run, "fixture", now) is None
    run.process_info["reconnect_attempt"] = 1
    retry = automatic_retry(run, "fixture", now)
    assert retry
    assert retry.attempt == 2
