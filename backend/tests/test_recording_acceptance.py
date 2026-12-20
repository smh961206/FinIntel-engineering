"""回放覆盖率只统计可播放片段，自动衔接不掩盖真实缺口。"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from finintel.db.models import RecordingRun
from finintel.db.session import Database
from finintel.recording import acceptance
from finintel.recording.playback import LivePlayback, PlaybackSpan


def sample(duration: int) -> LivePlayback:
    return LivePlayback(
        session_id=uuid4(),
        items=[
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=0, end_ms=100),
            PlaybackSpan(
                kind="GAP",
                segment_id=None,
                start_ms=100,
                end_ms=100 + duration,
                gap_cause="UNKNOWN",
                gap_precision="PTS",
            ),
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=100 + duration, end_ms=1000),
        ],
    )


@pytest.mark.parametrize("ms", [1, 4, 5, 6, 33, 34, 35, 250])
def test_coverage(ms: int) -> None:
    report = acceptance.metrics(sample(ms))
    assert report["indexed_coverage_pct"] == (1000 - ms) / 10
    assert report["videos"] == 2
    assert report["joins"] == int(ms <= 34)
    assert report["join_ms"] == (ms if ms <= 34 else 0)
    assert bool(report["gaps"]) == (ms > 34)


@pytest.mark.parametrize("ms", [1, 33, 34])
def test_small_real_gaps(ms: int) -> None:
    data = sample(ms)
    gap = data.items[1]
    for reason in ("DISCONNECT", "MANUAL_STOP", "CAPTURE_PAUSE"):
        gap.gap_cause = reason
        assert acceptance.metrics(data)["joins"] == 0
    gap.gap_cause = "UNKNOWN"
    gap.gap_precision = "WALL_CLOCK_ESTIMATE"
    assert acceptance.metrics(data)["joins"] == 0


@pytest.mark.parametrize("case", ["absent", "overlap", "hole", "missing", "open"])
def test_no_misleading_rate(case: str) -> None:
    index = sample(3)
    if case == "absent":
        index.items = []
    elif case == "missing":
        index.items[2].kind = "UNAVAILABLE"
    elif case == "open":
        index.items[1].end_ms = None
    else:
        index.items[0].end_ms = 99 if case == "hole" else 101
    result = acceptance.metrics(index)
    assert result["indexed_coverage_pct"] is None
    assert result["joins"] == 0


def test_reason_redaction() -> None:
    run = RecordingRun(
        process_info={"stop_reason": "private-value", "media_failure": "REDIRECT_REJECTED"}
    )
    assert acceptance._reason(run) == "REDIRECT_REJECTED"
    run.process_info = {"stop_reason": "private-value"}
    assert acceptance._reason(run) == "UNKNOWN"


def test_wait_retries_and_tracks_only_first_session(tmp_path: Path) -> None:
    sid = uuid4()
    db = AsyncMock(spec=Database)
    with (
        patch.object(
            acceptance, "next_session", side_effect=[None, SQLAlchemyError(), sid]
        ) as discover,
        patch.object(
            acceptance,
            "inspect_session",
            side_effect=[{"result": status} for status in ("PENDING", "BUSY", "ARCHIVE_DECODED")],
        ) as check,
        patch.object(asyncio, "sleep") as sleep,
    ):
        assert asyncio.run(acceptance.watch(db, tmp_path, None, datetime.now(UTC))) == 0
        assert discover.await_count == 3
        assert sleep.await_count == 4
        assert check.await_count == 3
        for call in check.await_args_list:
            assert call.args[-1] == sid


def test_observe_recovers_without_erasing_gaps(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from finintel.recording import observation

    db = AsyncMock(spec=Database)
    with (
        patch.object(
            observation, "sample", side_effect=[SQLAlchemyError(), {"enabled": 1, "runs": 2}]
        ),
        patch.object(observation, "monotonic", side_effect=[0, 0, 60]),
        patch.object(asyncio, "sleep"),
    ):
        assert asyncio.run(observation.observe(db, tmp_path, seconds=60)) == 1
    output = capsys.readouterr().out
    assert '"errors": 1' in output
    assert '"recoveries": 1' in output
    assert '"peak_runs": 2' in output


def test_observe_72_hours_clock(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    from finintel.recording import observation

    db = AsyncMock(spec=Database)
    # 仅验证定时与汇总逻辑，时间由测试时钟推进。
    clock = iter([0, *range(0, 72 * 3600 + 1, 60)])
    with (
        patch.object(observation, "sample", return_value={"enabled": 1, "leases": 1, "runs": 1}),
        patch.object(observation, "monotonic", side_effect=clock),
        patch.object(asyncio, "sleep") as sleep,
    ):
        assert asyncio.run(observation.observe(db, tmp_path)) == 0
        assert sleep.await_count == 4320
    assert '"samples": 4321' in capsys.readouterr().out


def test_unfinished_archive_cannot_report_complete_coverage() -> None:
    index = sample(1)
    index.items = index.items[:1]
    index.media_gap_pending = True
    assert acceptance.metrics(index)["indexed_coverage_pct"] is None
