from datetime import UTC, datetime, timedelta
from uuid import uuid4

from finintel.recording.bili_sources import preferred_routes, route_host_key
from finintel.recording.route_feedback import FlvHandoff, recent_failures


def test_flv_handoff_is_short_lived_bound_to_last_run_and_redacted() -> None:
    now = datetime.now(UTC)
    run = uuid4()
    url = "https://fixture.example/a.flv?fixture=1"
    candidate = FlvHandoff(run, "credential-identity", now, "DOUYIN", url)
    assert "fixture" not in repr(candidate)
    assert "credential-identity" not in repr(candidate)
    assert candidate.current(run, "credential-identity", now + timedelta(seconds=14))
    assert not candidate.current(run, "credential-identity", now + timedelta(seconds=15))
    assert not candidate.current(run, "credential-identity", now - timedelta(seconds=1))
    assert not candidate.current(uuid4(), "credential-identity", now)
    assert not candidate.current(run, "room-changed", now)
    expired = FlvHandoff(run, "original", now, "PLAY_INFO", url + "&expires=1000000000")
    assert not expired.current(run, "original", now)


def test_route_feedback_diversifies_and_recovers_without_blacklisting() -> None:
    now = datetime.now(UTC)
    a, a2, b = (
        "https://a.example/a.flv",
        "https://a.example/other.flv",
        "https://b.example/b.flv",
    )
    key = route_host_key(a)
    record: dict[str, object] = {"route_failed_at": {key: now.isoformat(), "legacy": "invalid"}}
    assert recent_failures({}, now) == {}
    assert preferred_routes([a, a2, b], key) == [a, b, a2]
    assert preferred_routes([a, a2, b], key, set(recent_failures(record, now))) == [b, a, a2]
    assert recent_failures(record, now + timedelta(seconds=30)) == {}
