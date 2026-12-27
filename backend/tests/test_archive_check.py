"""单场封存验收不能把空档、缺片或重复事件算作通过。"""

from dataclasses import asdict
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.auth.platform_credentials import Platform
from finintel.db.models import MediaBlob, RecordingRun
from finintel.recording.archive_check import (
    archive_platform,
    check_deferred_corrections,
    check_independent_additions,
    check_reconnections,
    check_run,
    check_timeline,
    retry_launch,
)
from finintel.recording.lease import Video
from finintel.recording.playback import LivePlayback, PlaybackSpan
from finintel.runtime.models import LivePayload


def timeline() -> tuple[LivePlayback, LivePayload]:
    sid = uuid4()
    index = LivePlayback(
        session_id=sid,
        items=[
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=0, end_ms=20066),
            PlaybackSpan(
                kind="GAP",
                segment_id=None,
                start_ms=20066,
                end_ms=60000,
                gap_cause="CAPTURE_PAUSE",
                gap_precision="WALL_CLOCK_ESTIMATE",
            ),
            PlaybackSpan(kind="VIDEO", segment_id=uuid4(), start_ms=60000, end_ms=120000),
        ],
    )
    return index, LivePayload(
        session_id=sid, recording_state="STOPPED", session_state="CLOSED", recorded_ms=80066
    )


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_archive_platform_defaults_to_the_session_owner(platform: Platform) -> None:
    assert archive_platform(None, platform) == platform
    assert archive_platform(platform, platform) == platform
    with pytest.raises(ValueError, match="会话平台"):
        archive_platform("douyin" if platform == "bilibili" else "bilibili", platform)


def test_duration_excludes_pause() -> None:
    index, event = timeline()
    assert check_timeline(index, [event]) == 80066
    for events in ([], [event, event], [event.model_copy(update={"recorded_ms": 120000})]):
        with pytest.raises(ValueError, match="下播事件"):
            check_timeline(index, events)


def test_ended_event_may_report_failed_after_sealed_retry_exhaustion() -> None:
    index, event = timeline()
    for state in ("FAILED", "INTERRUPTED"):
        ended = event.model_copy(update={"recording_state": state})
        assert check_timeline(index, [ended]) == 80066
    for state in ("RECORDING", "UNKNOWN"):
        with pytest.raises(ValueError, match="下播事件"):
            check_timeline(index, [event.model_copy(update={"recording_state": state})])


@pytest.mark.parametrize("legacy", [False, True])
def test_archive_check_rejects_only_registered_prefix_of_complete_input(
    tmp_path: Path, legacy: bool
) -> None:
    info = {
        "start_ms": 0,
        "recovered_video_end_ms": 14082,
        "input_capture": {"size": 218078347},
        "ts_recovery": {"video": {}},
    }
    if not legacy:
        info["input_elapsed_ms"] = 625160
    run = RecordingRun(id=uuid4(), state="INTERRUPTED", process_info=info)
    rows = [(Video("video-999999.mkv", "a" * 64, 100, 0, 14082), MediaBlob())]
    with pytest.raises(ValueError, match="原始输入"):
        check_run(tmp_path, run, rows)


def retry_runs() -> tuple[RecordingRun, RecordingRun, RecordingRun]:
    now = datetime(2026, 12, 19, 7, 13, 31, tzinfo=UTC)
    session = uuid4()
    identity = "a" * 64
    stopped_info = {
        "auto_identity": identity,
        "synthetic": False,
        "continuous": True,
        "retry_policy": "douyin_enter_v1",
        "stop_reason": "AUTH_UNKNOWN",
        "reconnect_attempt": 1,
        "media_requested": True,
        "disconnected_at": now.isoformat(),
    }
    sealed = RecordingRun(
        id=uuid4(),
        session_id=session,
        run_no=2,
        fence=32,
        state="STOPPED",
        started_at=now - timedelta(minutes=7),
        ended_at=now,
        process_info=stopped_info,
    )
    first = RecordingRun(
        id=uuid4(),
        session_id=session,
        run_no=3,
        fence=33,
        state="FAILED",
        started_at=now + timedelta(seconds=76),
        ended_at=now + timedelta(seconds=97),
        process_info={
            "auto_identity": identity,
            "synthetic": False,
            "continuous": True,
            "retry_policy": "douyin_enter_v1",
            "stop_reason": "PRECHECK",
            "douyin_enter_failure": "ENTER_NOT_SENT",
            "reconnect_attempt": 2,
            "retry_since": now.isoformat(),
        },
    )
    second = RecordingRun(
        id=uuid4(),
        session_id=session,
        run_no=4,
        fence=34,
        state="FAILED",
        started_at=now + timedelta(seconds=117),
        ended_at=now + timedelta(seconds=133),
        process_info={
            "auto_identity": identity,
            "synthetic": False,
            "continuous": True,
            "retry_policy": "douyin_enter_v1",
            "stop_reason": "PRECHECK",
            "reconnect_attempt": 3,
            "retry_since": now.isoformat(),
            "network_retry_run": str(first.id),
        },
    )
    return sealed, first, second


def test_trailing_failed_retries_require_exact_launch_chain() -> None:
    sealed, first, second = retry_runs()
    assert retry_launch(sealed, first)
    assert retry_launch(first, second)
    for field, value in (
        ("reconnect_attempt", 3),
        ("retry_since", (sealed.started_at - timedelta(seconds=1)).isoformat()),
        ("auto_identity", "b" * 64),
    ):
        original = first.process_info[field]
        first.process_info[field] = value
        assert not retry_launch(sealed, first)
        first.process_info[field] = original
    second.process_info.pop("network_retry_run")
    assert not retry_launch(first, second)
    second.started_at = datetime(2026, 12, 19, 7, 20, 31, tzinfo=UTC)
    assert not retry_launch(first, second)


@pytest.mark.parametrize("fault", ["hole", "overlap", "missing", "open"])
def test_incomplete_playback(fault: str) -> None:
    index, event = timeline()
    if fault == "missing":
        index.items[0].kind = "UNAVAILABLE"
    elif fault == "open":
        index.items[-1].end_ms = None
    else:
        index.items[1].end_ms = 60001 if fault == "overlap" else 59999
    with pytest.raises(ValueError, match="时间轴"):
        check_timeline(index, [event])


def chain() -> tuple[LivePlayback, list[RecordingRun]]:
    index, _ = timeline()
    now = datetime.now(UTC)
    runs: list[RecordingRun] = []
    for number, (start, end) in enumerate([(0, 20066), (60000, 120000), (124000, 150000)], 1):
        run = RecordingRun(
            id=uuid4(),
            session_id=index.session_id,
            run_no=number,
            fence=number,
            state="STOPPED",
            started_at=now + timedelta(milliseconds=start),
            ended_at=now + timedelta(milliseconds=end),
            process_info={
                "start_ms": start,
                "last_end_ms": end,
                "synthetic": False,
                "media_requested": True,
            },
        )
        if runs:
            previous = runs[-1]
            left = previous.process_info["last_end_ms"]
            cause = "CAPTURE_PAUSE" if number == 2 else "DISCONNECT"
            run.process_info.update(
                continued_from=str(previous.id),
                previous_end_ms=left,
                gap_reason=cause,
                gaps=[
                    dict(start_ms=left, end_ms=start, reason=cause, precision="WALL_CLOCK_ESTIMATE")
                ],
            )
        runs.append(run)
    return index, runs


def test_pause_and_unlinked_disconnect_are_not_recovery() -> None:
    index, runs = chain()
    assert check_reconnections(index, runs[:2]) == []
    index.items[1].gap_cause = "DISCONNECT"
    with pytest.raises(ValueError, match="空档"):
        check_reconnections(index, runs[:2])
    runs[1].process_info["gap_reason"] = "DISCONNECT"
    with pytest.raises(ValueError, match="代次"):
        check_reconnections(index, runs[:2])


@pytest.mark.parametrize(
    "fault",
    [
        "none",
        "wrong_session",
        "stale",
        "synthetic",
        "no_media",
        "precision",
        "orphan",
        "offset",
        "source",
        "missing_gap",
    ],
)
def test_reconnect_evidence(fault: str) -> None:
    index, runs = chain()
    gap = PlaybackSpan(
        kind="GAP",
        start_ms=120000,
        end_ms=124000,
        segment_id=None,
        gap_cause="DISCONNECT",
        gap_precision="WALL_CLOCK_ESTIMATE",
    )
    index.items.extend(
        [gap, PlaybackSpan(kind="VIDEO", start_ms=124000, end_ms=150000, segment_id=uuid4())]
    )
    last = runs[-1]
    if fault == "none":
        assert check_reconnections(index, runs) == [(120000, 124000)]
        return
    if fault == "wrong_session":
        last.session_id = uuid4()
    elif fault == "stale":
        last.fence = runs[-2].fence
    elif fault == "synthetic":
        last.process_info["synthetic"] = True
    elif fault == "no_media":
        runs[-2].process_info["media_requested"] = False
    elif fault == "precision":
        gap.gap_precision = "PTS"
    elif fault == "orphan":
        runs.pop()
    elif fault == "offset":
        gap.end_ms = 124001
    elif fault == "source":
        last.process_info["continued_from"] = str(runs[0].id)
    elif fault == "missing_gap":
        last.process_info["gaps"] = []
    with pytest.raises(ValueError, match=r"续录|封存"):
        check_reconnections(index, runs)


def test_clock_bound_and_first_continuous_run() -> None:
    index, runs = chain()
    runs[1].started_at -= timedelta(milliseconds=1)
    with pytest.raises(ValueError, match="代次"):
        check_reconnections(index, runs[:2])
    runs[1].started_at += timedelta(milliseconds=1)
    runs[0].process_info["continuous"] = True
    index.items[1].gap_cause = "DISCONNECT"
    runs[1].process_info["gap_reason"] = "DISCONNECT"
    runs[1].process_info["gaps"][0]["reason"] = "DISCONNECT"
    assert check_reconnections(index, runs[:2]) == [(20066, 60000)]


@pytest.mark.parametrize("fault", ["none", "manual", "denied", "missing", "jump", "bool"])
def test_strict_automatic_evidence(fault: str) -> None:
    index, runs = chain()
    index.items.extend(
        [
            PlaybackSpan(
                kind="GAP",
                start_ms=120000,
                end_ms=124000,
                segment_id=None,
                gap_cause="DISCONNECT",
                gap_precision="WALL_CLOCK_ESTIMATE",
            ),
            PlaybackSpan(kind="VIDEO", start_ms=124000, end_ms=150000, segment_id=uuid4()),
        ]
    )
    prior, last = runs[-2:]
    prior.process_info.update(stop_reason="NETWORK", reconnect_attempt=0)
    last.process_info.update(reconnect_attempt=1)
    if fault == "none":
        assert check_reconnections(index, runs, require_automatic=True) == [(120000, 124000)]
        return
    if fault == "manual":
        prior.process_info["manual_stop"] = True
    elif fault == "denied":
        prior.process_info["stop_reason"] = "AUTH_BLOCKED"
    elif fault == "missing":
        del prior.process_info["stop_reason"]
    elif fault == "jump":
        last.process_info["reconnect_attempt"] = 2
    elif fault == "bool":
        last.process_info["reconnect_attempt"] = True
    with pytest.raises(ValueError, match="自动续录"):
        check_reconnections(index, runs, require_automatic=True)


def test_strict_automatic_evidence_allows_attempts_beyond_three_and_long_gaps() -> None:
    index, runs = chain()
    index.items.extend(
        [
            PlaybackSpan(
                kind="GAP",
                start_ms=120000,
                end_ms=124000,
                segment_id=None,
                gap_cause="DISCONNECT",
                gap_precision="WALL_CLOCK_ESTIMATE",
            ),
            PlaybackSpan(kind="VIDEO", start_ms=124000, end_ms=150000, segment_id=uuid4()),
        ]
    )
    prior, last = runs[-2:]
    prior.process_info.update(stop_reason="NETWORK", reconnect_attempt=3)
    last.process_info.update(reconnect_attempt=4)
    last.started_at += timedelta(hours=2)
    assert check_reconnections(index, runs, require_automatic=True) == [(120000, 124000)]


def test_video_correction_requires_one_matching_event() -> None:
    from finintel.recording.archive_check import check_correction

    index, corrected = timeline()
    original = corrected.model_copy(update={"recorded_ms": 20066})
    assert check_timeline(index, check_correction([original], [corrected], 60000)) == 80066
    for changes in ([], [original], [corrected, corrected]):
        with pytest.raises(ValueError, match="补登记事件"):
            check_correction([original], changes, 60000)


def test_closed_independent_recovery_binds_audit_and_event_to_registered_duration() -> None:
    index, event = timeline()
    original = event.model_copy(update={"recording_state": "INTERRUPTED", "recorded_ms": 0})
    corrected = original.model_copy(update={"recorded_ms": 80066})
    run = str(uuid4())
    proof = {
        "csv_sha256": "c" * 64,
        "videos": [
            asdict(Video("video-000000.mkv", "a" * 64, 123, 0, 20066)),
            asdict(Video("video-000001.mkv", "b" * 64, 456, 60000, 120000)),
        ],
        "after_end": {"event_id": 112, "added_ms": 80066},
    }
    log = {"run": run, **proof}
    pre_close = {"run": str(uuid4()), "videos": proof["videos"]}
    changes = check_independent_additions({run: proof}, [pre_close, log])
    assert changes == {run: proof["after_end"]}
    by_event = {item["event_id"]: item["added_ms"] for item in changes.values()}
    updates = [(112, corrected)]
    effective = check_deferred_corrections([original], updates, by_event, 0)
    assert check_timeline(index, effective) == 80066
    assert original.recorded_ms == 0
    for invalid in ([], updates * 2, [(113, corrected)], [(112, event)]):
        with pytest.raises(ValueError, match=r"更正事件|补登记事件"):
            check_deferred_corrections([original], invalid, by_event, 0)
    for bad_logs in (
        [],
        [log, log],
        [dict(log, run=str(uuid4()))],
        [dict(log, csv_sha256="f" * 64)],
        [dict(log, videos=[])],
        [dict(log, after_end={"event_id": 113, "added_ms": 80066})],
    ):
        with pytest.raises(ValueError, match="补登记审计"):
            check_independent_additions({run: proof}, bad_logs)
    # 即使运行和审计被同步改坏，也不能把空档计入实录或使用无效的事件号。
    for event_id, added_ms in ((112, 120000), (0, 80066), (True, 80066)):
        bad = dict(proof, after_end={"event_id": event_id, "added_ms": added_ms})
        with pytest.raises(ValueError, match="更正依据"):
            check_independent_additions({run: bad}, [{"run": run, **bad}])
