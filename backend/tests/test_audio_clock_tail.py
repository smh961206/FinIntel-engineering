"""不同起点的音轨和录像必须由首尾包、采样及清单共同证明。"""

import asyncio
import json
import subprocess
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import pytest

from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.db.models import MediaSegment, RecordingRun
from finintel.recording.audio_boundary import AudioBoundary, measure_boundary
from finintel.recording.dispatch import _boundary, dispatch_audio
from finintel.timeline.coverage import summarize
from test_coverage import gap, line


def _proof() -> AudioBoundary:
    # 录音在视频 DTS 后 275 毫秒开始。音频末包比画面末帧晚 15.28 毫秒结束。
    return AudioBoundary(
        manifest_sha256="e" * 64,
        video_dts=126000,
        audio_pts=150750,
        audio_end=18893775,
        video_end=18892400,
        samples=3332096,
        pieces=41,
    )


def test_verified_clocks_reconcile_pcm_rounding_without_overwriting_coverage() -> None:
    proof = _proof()
    assert proof.matches(208258, 208515, Fraction(251917, 1200))
    assert not proof.matches(208258, 208515, Fraction(251918, 1200))
    assert not proof.matches(208258, 208518, Fraction(251917, 1200))
    assert not proof.matches(208258, 208515, Fraction(0))
    assert not proof.matches(208255, 208515, Fraction(251917, 1200))


@pytest.mark.parametrize(
    "change",
    [
        {"audio_end": 18892399},  # 差一个时钟刻度亦不可判定为覆盖
        {"video_dts": 150750},
        {"samples": 3330000},
        {"pieces": 1},
        {"audio_pts": 171000},
    ],
)
def test_bad_or_short_packet_clock_is_not_accepted(change: dict[str, int]) -> None:
    proof = _proof().model_copy(update=change)
    assert not proof.matches(208258, 208515, Fraction(proof.audio_end, 90000))


def test_probe_uses_display_end_instead_of_last_decoded_video_packet() -> None:
    def result(video: int, audio: int) -> subprocess.CompletedProcess[bytes]:
        streams = [
            {"index": 0, "codec_type": "video", "time_base": "1/90000"},
            {"index": 1, "codec_type": "audio", "time_base": "1/90000"},
        ]
        packets = [
            {"stream_index": 0, "pts": video + 1, "dts": video, "duration": 2, "flags": "K"},
            {"stream_index": 0, "pts": video, "dts": video + 1, "duration": 2, "flags": ""},
            {"stream_index": 1, "pts": audio, "dts": audio, "duration": 1, "flags": ""},
        ]
        return subprocess.CompletedProcess(
            [], 0, json.dumps({"streams": streams, "packets": packets}).encode(), b""
        )

    with patch(
        "finintel.recording.audio_boundary.subprocess.run",
        side_effect=[
            result(126000, 150750),
            result(18892397, 18893774),
        ],
    ) as probe:
        assert measure_boundary(b"first", b"last", "e" * 64, 3332096, 41) == _proof()
    assert probe.call_count == 2


def test_unreadable_boundary_does_not_abort_audio_dispatch(tmp_path: Path) -> None:
    assert _boundary(tmp_path, [(0, 1257, 188, "e" * 64)], "e" * 64, 16000, 1) is None


@pytest.mark.parametrize(
    ("case", "missing"),
    [
        ("verified", []),
        ("old", ["AUDIO_MISSING"]),
        ("skipped", ["ASR_MISSING"]),
        ("uncorrected", ["CORRECTION_MISSING"]),
        ("open", ["AUDIO_MISSING", "DISCONNECT"]),
        ("middle", ["AUDIO_MISSING", "AUDIO_MISSING"]),
        ("wrong", ["AUDIO_MISSING"]),
    ],
)
def test_coverage_separates_clock_offset_from_missing_material(
    case: str, missing: list[str]
) -> None:
    now = datetime.now(UTC)
    audio = [(0, 208258)] if case != "middle" else [(0, 1000), (1001, 208258)]
    lines = (
        [line(a, b, corrected=case != "uncorrected") for a, b in audio] if case != "skipped" else []
    )
    result = summarize(
        session_id=uuid4(),
        content_id=uuid4(),
        ended_at=now,
        sealed_at=now,
        extent=208515,
        audio=audio,
        lines=lines,
        gaps=[gap(208515, None)] if case == "open" else [],
        verified_tail=None if case == "old" else (208258, 208515 if case != "wrong" else 208516),
    )
    assert [g.reason for g in result.gaps] == missing
    assert result.partial == bool(missing)
    if case == "verified":
        assert result.audio_ms == result.transcribed_ms == result.corrected_ms == 208258
        assert result.duration_ms == 208515
        assert result.audio_bps == 9987


@pytest.mark.parametrize(
    "mode", ["new", "legacy", "raced", "retired_manifest", "skipped", "probe_failed"]
)
def test_only_first_sealed_dispatch_can_record_matching_clock_evidence(
    tmp_path: Path, mode: str
) -> None:
    digest = "e" * 64
    session = uuid4()
    now = datetime.now(UTC)
    info = {
        "synthetic": False,
        "continuous": True,
        "manifest": "manifest.json",
        "manifest_sha256": digest,
        "stop_reason": "OFFLINE",
        "media_gap_validation": "VERIFIED",
        "start_ms": 0,
        "last_end_ms": 1257,
    }
    confirmed = {"audio_dispatch_complete": True, "audio_dispatch_sha256": digest}
    if mode == "skipped":
        info["audio_unverified_batches"] = [0]
    if mode == "legacy":
        info.update(confirmed)
    run = RecordingRun(
        id=uuid4(), session_id=session, run_no=1, process_info=info, ended_at=now, state="STOPPED"
    )
    current = RecordingRun(
        id=run.id,
        session_id=session,
        run_no=1,
        process_info=dict(info),
        ended_at=now,
        state="STOPPED",
    )
    if mode == "raced":
        current.process_info.update(confirmed)
    if mode == "retired_manifest":
        current.process_info["manifest_sha256"] = "f" * 64
    audio = MediaSegment(
        run_id=run.id,
        sequence_no=0,
        start_ms=0,
        end_ms=1000,
        track="audio",
        source_pts={
            "speech": {"version": "pause-v1", "index": 0, "batch": 0, "points": [0, 16000]},
            "audio_packet_end": "107/40",
            "sample_count": 16000,
            "sample_rate": 16000,
        },
    )
    runtime = MagicMock()
    db = runtime.database.session.return_value.__aenter__.return_value
    db.scalar = AsyncMock(return_value=run)
    db.execute = AsyncMock(return_value=MagicMock())
    db.execute.return_value.all.return_value = []
    db.scalars = AsyncMock(return_value=[audio])
    providers = MagicMock()
    providers.registration.return_value.provider = MagicMock(spec=DeepSeekASRProvider)
    proof = AudioBoundary(
        manifest_sha256=digest,
        video_dts=126000,
        audio_pts=150750,
        video_end=239130,
        audio_end=240750,
        samples=16000,
        pieces=1,
    )
    with (
        patch("finintel.recording.dispatch._manifest", return_value=[(0, 1257, 188, digest)]),
        patch(
            "finintel.recording.dispatch._boundary",
            return_value=None if mode == "probe_failed" else proof,
        ) as verify,
        patch("finintel.recording.dispatch.lock_retained_run", AsyncMock(return_value=current)),
        patch("finintel.recording.dispatch.enqueue_asr", AsyncMock()) as asr,
    ):
        assert (
            asyncio.run(
                dispatch_audio(
                    runtime,
                    providers,
                    tmp_path,
                    run.id,
                    missing_only=True,
                    real_sessions=(session,),
                )
            )
            == []
        )
    asr.assert_not_awaited()
    if mode in ("legacy", "skipped"):
        verify.assert_not_called()
    if mode == "new":
        assert current.process_info["audio_boundary_v1"] == proof.model_dump()
    else:
        assert "audio_boundary_v1" not in current.process_info
    assert bool(current.process_info.get("audio_dispatch_complete")) == (mode != "retired_manifest")
