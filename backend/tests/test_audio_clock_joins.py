"""用合成 90 kHz 时钟复现批间 1 ms 与尾部 33 ms 同时存在的登记差。"""

import asyncio
from datetime import UTC, datetime
from fractions import Fraction
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from finintel.db.models import LiveSession, MediaArtifact, MediaSegment, RecordingRun
from finintel.recording.audio_boundary import verified_audio_gaps
from finintel.timeline.coverage import read_coverage
from test_coverage import gap, line

HOLES = [(30016, 30017), (102487, 102520)]
START = 129600
END = START + 102486 * 90
SEAM = START + 30016 * 90 + 60
DIGEST = "e" * 64


def _clock(ticks: int) -> str:
    return str(Fraction(ticks, 90000))


def _run() -> RecordingRun:
    return RecordingRun(
        id=uuid4(),
        session_id=uuid4(),
        state="STOPPED",
        ended_at=datetime.now(UTC),
        process_info={
            "start_ms": 0,
            "last_end_ms": 102520,
            "synthetic": False,
            "continuous": True,
            "manifest": "manifest.json",
            "manifest_sha256": DIGEST,
            "stop_reason": "OFFLINE",
            "media_gap_validation": "VERIFIED",
            "audio_dispatch_complete": True,
            "audio_dispatch_sha256": DIGEST,
            "audio_boundary_v1": {
                "manifest_sha256": DIGEST,
                "video_dts": 126000,
                "video_end": 126000 + 102520 * 90,
                "audio_pts": START,
                "audio_end": END,
                "samples": 102486 * 16,
                "pieces": 5,
            },
        },
    )


def _rows() -> list[list[object]]:
    # 第一批内部另按停顿切一次。跨批首末包严格相接，累计采样与 PTS
    # 在同一毫秒，首包相对起点 30016 + 2/3 ms 四舍五入后登记为 30017。
    rows: list[list[object]] = []
    for seq, (start, end, first, last) in enumerate(
        [
            (0, 15000, START, None),
            (15000, 30016, None, SEAM),
            (30017, 60017, SEAM, SEAM + 2700000),
            (60017, 90017, SEAM + 2700000, SEAM + 5400000),
            (90017, 102487, SEAM + 5400000, END),
        ]
    ):
        rows.append(
            [
                "audio",
                seq,
                start,
                end,
                16000,
                (end - start) * 16,
                _clock(last) if last else None,
                _clock(first) if first else None,
            ]
        )
    rows.append(["video", 0, 0, 102520, None, None, None, None])
    return rows


@pytest.mark.parametrize("case", ["verified", "legacy", "disconnect", "no_asr", "no_correction"])
def test_frozen_coverage_keeps_original_durations_and_independent_diagnostics(case: str) -> None:
    run = _run()
    rows = _rows()
    live = LiveSession(
        id=run.session_id,
        content_id=uuid4(),
        state="CLOSED",
        platform_state="OFFLINE",
        ended_at=run.ended_at,
    )
    media = []
    lines = []
    for row in rows:
        if case == "legacy":
            row[7] = None
        track, seq, start, end = row[:4]
        assert isinstance(start, int)
        assert isinstance(end, int)
        part = MediaSegment(
            run_id=run.id,
            artifact_id=uuid4(),
            track=track,
            sequence_no=seq,
            start_ms=start,
            end_ms=end,
        )
        media.append((part, MediaArtifact(kind=track, content_id=live.content_id, part_no=1)))
        if track == "audio" and case != "no_asr":
            lines.append(line(start, end, corrected=case != "no_correction"))
    db = AsyncMock()
    db.get.return_value = live
    db.scalars.side_effect = [[run], MagicMock(all=lambda: [run])]
    db.execute.side_effect = [media, rows]
    recorded = [gap(30016, 30017)] if case == "disconnect" else []
    with (
        patch("finintel.timeline.coverage._lines", return_value=(lines, [])),
        patch("finintel.timeline.coverage.audio_gaps", return_value=recorded),
    ):
        result = asyncio.run(read_coverage(db, run.session_id))
    assert result.audio_ms == 102486
    assert result.duration_ms == 102520
    assert result.audio_bps == 9996
    assert result.partial == (case != "verified")
    if case == "legacy":
        assert [(g.start_ms, g.end_ms) for g in result.gaps] == HOLES
        assert all(g.reason == "AUDIO_MISSING" for g in result.gaps)
    elif case == "disconnect":
        assert [g.reason for g in result.gaps] == ["DISCONNECT", "AUDIO_MISSING"]
    elif case == "verified":
        assert not result.gaps
        assert result.transcribed_ms == result.corrected_ms == result.audio_ms
    else:
        reason = "ASR_MISSING" if case == "no_asr" else "CORRECTION_MISSING"
        assert [g.reason for g in result.gaps] == [reason, reason]


@pytest.mark.parametrize(
    "case",
    [
        "one_tick_lost",
        "overlap",
        "missing_end",
        "missing_start",
        "invalid_start",
        "wrong_origin",
        "samples",
        "wrong_rounding",
        "short_tail",
        "missing_video",
        "unverified",
        "different_manifest",
        "reconnect",
        "incomplete_request",
        "wrong_hole",
    ],
)
def test_unknown_or_discontinuous_packets_never_clear_gaps(case: str) -> None:
    run, rows, holes = _run(), _rows(), HOLES.copy()
    proof = run.process_info["audio_boundary_v1"]
    if case == "one_tick_lost":
        rows[2][7] = _clock(SEAM + 1)
    elif case == "overlap":
        rows[2][7] = _clock(SEAM - 1)
    elif case == "missing_end":
        rows[1][6] = None
    elif case == "missing_start":
        rows[2][7] = None
    elif case == "invalid_start":
        rows[2][7] = "1/0"
    elif case == "wrong_origin":
        rows[0][7] = _clock(START + 1)
    elif case == "samples":
        # 总采样仍可通过首尾核验，但接头处累计误差已跨毫秒。
        rows[1][5] = 15016 * 16 - 8
        proof["samples"] -= 8
    elif case == "wrong_rounding":
        rows[1][6] = rows[2][7] = _clock(SEAM - 60)
    elif case == "short_tail":
        proof["audio_end"] = proof["video_end"] - 1
        rows[4][6] = _clock(proof["audio_end"])
    elif case == "missing_video":
        rows.pop()
    elif case == "unverified":
        run.process_info["audio_unverified_batches"] = [1]
    elif case == "different_manifest":
        proof["manifest_sha256"] = "f" * 64
    elif case == "incomplete_request":
        holes.pop(0)
    elif case == "wrong_hole":
        holes[0] = (30015, 30017)
    db = AsyncMock()
    db.scalars.return_value = MagicMock(all=lambda: [run, _run()] if case == "reconnect" else [run])
    db.execute.return_value = rows
    assert not asyncio.run(verified_audio_gaps(db, run.session_id, holes, 102520))
