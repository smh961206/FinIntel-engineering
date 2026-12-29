"""回放覆盖率只统计可播放片段，自动衔接不掩盖真实缺口。"""

import asyncio
from datetime import UTC, datetime
from itertools import pairwise
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest
from sqlalchemy.exc import SQLAlchemyError

from finintel.db.models import LiveSession, RecordingRun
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
    report = acceptance.metrics(index)
    assert report["indexed_coverage_pct"] is None
    assert report["media_gap_pending"] is True
    assert report["media_gaps"] == []


@pytest.mark.parametrize("split", [False, True])
def test_indexed_coverage_does_not_hide_verified_media_holes(split: bool) -> None:
    # 用合成的片内空档验证索引层和媒体层互不替代，缺口也可能跨越连续片界。
    points = [0, 3_364_000, 3_450_000] if split else [0, 3_450_000]
    index = LivePlayback(
        session_id=uuid4(),
        items=[
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=a, end_ms=b)
            for a, b in pairwise(points)
        ],
        media_gaps=[
            PlaybackSpan(
                kind="GAP",
                segment_id=None,
                start_ms=3_363_598,
                end_ms=3_365_317,
                gap_cause="DISCONNECT",
                gap_precision="PTS",
            )
        ],
    )
    report = acceptance.metrics(index)
    assert report["indexed_coverage_pct"] == 100
    assert report["indexed_video_ms"] == 3_450_000
    assert report["gaps"] == []
    assert report["media_gap_pending"] is False
    assert report["media_gaps"] == [
        {"start_ms": 3_363_598, "end_ms": 3_365_317, "cause": "DISCONNECT", "precision": "PTS"}
    ]
    index.media_gap_pending = True
    partial = acceptance.metrics(index)
    assert partial["media_gap_pending"] is True
    assert partial["media_gaps"] == report["media_gaps"]
    assert partial["indexed_video_ms"] is None


def test_stream_reconnection_is_not_a_playback_gap() -> None:
    run = RecordingRun(
        run_no=1,
        process_info={
            "input_protocol": "FLV",
            "stream_reconnect_count": 1,
            "last_stream_gap_ms": 1507,
            "media_gap_validation": "VERIFIED",
            "last_stream_input_gap_ms": 1480,
            "last_stream_recovery_ms": 355,
            "private": "not-for-report",
        },
    )
    assert acceptance.run_evidence(run) == {
        "run_no": 1,
        "stream_reconnect_count": 1,
        "last_stream_gap_ms": 1507,
        "media_gap_validation": "VERIFIED",
        "last_stream_input_gap_ms": 1480,
        "last_stream_recovery_ms": 355,
    }
    run.process_info["input_protocol"] = "HLS"
    assert acceptance.run_evidence(run)["last_stream_gap_ms"] is None


@pytest.mark.parametrize("count", [None, False, 0, -1, "1"])
def test_unknown_reconnection_never_inherits_timings(count: object) -> None:
    run = RecordingRun(
        run_no=2,
        process_info={
            "input_protocol": "FLV",
            "stream_reconnect_count": count,
            "last_stream_gap_ms": 0,
            "media_gap_validation": "untrusted",
            "last_stream_input_gap_ms": 1,
            "last_stream_recovery_ms": 2,
        },
    )
    report = acceptance.run_evidence(run)
    assert report["stream_reconnect_count"] == (0 if type(count) is int and count == 0 else None)
    assert all(
        value is None
        for key, value in report.items()
        if key not in ("run_no", "stream_reconnect_count")
    )


@pytest.mark.parametrize(
    "case", ["verified", "legacy", "changed", "failed", "multi", "monitor", "late_busy"]
)
def test_only_stable_audited_media_can_report_net_duration(tmp_path: Path, case: str) -> None:
    index = sample(100)
    index.media_gaps = [
        PlaybackSpan(
            kind="GAP",
            segment_id=None,
            start_ms=300,
            end_ms=550,
            gap_cause="DISCONNECT",
            gap_precision="PTS",
        )
    ]
    after = index.model_copy(update={"media_gaps": []}) if case == "changed" else index
    live = LiveSession(id=index.session_id, state="CLOSED", detected_at=datetime.now(UTC))
    info = {
        "input_protocol": "FLV",
        "input_first_media_at": live.detected_at.isoformat(),
        "stream_reconnect_count": 1,
        "last_stream_gap_ms": 270,
    }
    if case != "legacy":
        info["media_gap_validation"] = "VERIFIED"
    runs = [RecordingRun(run_no=1, state="STOPPED", process_info=info)]
    if case == "multi":
        runs.append(RecordingRun(run_no=2, state="STOPPED", process_info=info))
    db = MagicMock(spec=Database, session_factory=MagicMock())
    tx = db.session_factory.begin.return_value.__aenter__.return_value
    tx.execute.return_value = MagicMock()
    tx.execute.return_value.one.return_value = live, "douyin"
    tx.scalars.return_value = runs
    tx.scalar.side_effect = [None, uuid4() if case == "monitor" else None, None, None]
    with (
        patch.object(acceptance, "playback_index", side_effect=[index, after]),
        patch.object(
            acceptance, "audit", return_value=2 if case == "late_busy" else int(case == "failed")
        ) as audit,
    ):
        report = asyncio.run(acceptance.inspect_session(db, tmp_path, live.id))
    if case in ("monitor", "late_busy"):
        assert report["result"] == "BUSY"
        assert audit.await_count == int(case == "late_busy")
        return
    assert report["indexed_video_ms"] == 900
    assert report["run_evidence"] == [acceptance.run_evidence(run) for run in runs]
    if case in ("changed", "failed"):
        assert report["result"] == ("INDEX_CHANGED" if case == "changed" else "INCONSISTENT")
        assert report.get("video_without_gaps_ms") is None
    else:
        assert report["result"] == "ARCHIVE_DECODED"
        # 只扣已核验的 250ms，不重复扣除片间 100ms 或取流估算 270ms。
        assert report["video_without_gaps_ms"] == (650 if case == "verified" else None)


def test_media_thread_yields_when_other_session_starts(tmp_path: Path) -> None:
    from finintel.db.models import MediaBlob
    from finintel.recording.archive_check import check_run
    from finintel.recording.flv_retry import RecordingBusy, idle_probe
    from finintel.recording.lease import Video

    async def verify() -> None:
        database = MagicMock(spec=Database)
        tx = database.session.return_value.__aenter__.return_value
        tx.scalar.side_effect = [None] * 4 + [uuid4()]
        run = RecordingRun(
            id=uuid4(),
            state="STOPPED",
            process_info={
                "media_gap_validation": "VERIFIED",
                "start_ms": 0,
            },
        )
        (tmp_path / run.id.hex).mkdir()
        rows = [(Video("video-000000.mkv", "0" * 64, 10, 0, 1000), MediaBlob())]
        with (
            patch("finintel.recording.media_discontinuity._packet_ranges") as read,
            pytest.raises(RecordingBusy),
        ):
            await asyncio.to_thread(check_run, tmp_path, run, rows, check_idle=idle_probe(database))
        read.assert_not_called()
        assert database.session.call_count == 2

    asyncio.run(verify())
