from uuid import uuid4

import pytest

from finintel.notice_archive import archive_alerts
from finintel.notice_live import LiveAssessment


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
def test_archive_status_and_tail_are_independent(platform: str) -> None:
    session, run = uuid4(), uuid4()
    state = LiveAssessment()
    args = (session, run, platform)
    (missing,) = archive_alerts(*args, True, False, None, None, None, state)
    (partial,) = archive_alerts(*args, True, False, 12000, 12000, None, state)
    assert missing.key == partial.key
    assert missing.evidence != partial.evidence
    assert missing.severity == "critical"
    assert missing.target == "live"
    assert partial.object_id == session
    assert "部分" in partial.body
    (tail,) = archive_alerts(*args, True, True, 7631070, 7620812, "FROZEN", state)
    assert missing.key in state.resolutions
    assert "10.258" in tail.body
    assert tail.severity == "warning"
    assert not archive_alerts(*args, False, False, 5000, 4001, "UNVERIFIED", state)
    assert tail.key in state.resolutions
    assert not archive_alerts(*args, False, False, 5000, 4000, "PENDING", state)
    assert archive_alerts(*args, False, False, 5000, 4000, "UNVERIFIED", state)
    (old,) = archive_alerts(*args, True, True, 4538454, 4530698, None, state)
    assert "7.756" in old.body
    assert not archive_alerts(*args, False, False, 4538454, 4530698, None, state)


def test_note_cannot_hide_archive_failure_or_unverified_source() -> None:
    session, run = uuid4(), uuid4()
    state = LiveAssessment()
    failure, tail = archive_alerts(
        session, run, "bilibili", True, False, 10000, 6800, "FROZEN", state, tail_resolution="补记"
    )
    assert failure.reason == "RECORDING_ARCHIVE"
    assert tail.reason == "RECORDING_AUDIO_TAIL"
    assert not state.resolutions
    assert not archive_alerts(
        session, run, "bilibili", True, True, 10000, 6800, "FROZEN", state, tail_resolution="补记"
    )
    assert state.resolutions[tail.key] == "补记"
    assert "恢复凭据" in state.resolutions[failure.key]
