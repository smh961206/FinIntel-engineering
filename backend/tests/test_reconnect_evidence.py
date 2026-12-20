"""实际接收等待、回放续录偏移及源端双轨时间证据互不替代。"""

import asyncio
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.db.models import RecordingRun
from finintel.recording.input_journal import InputJournal
from finintel.recording.reconnect_evidence import ReconnectEvidence, reconnect_evidence


def resumed_hls() -> tuple[RecordingRun, RecordingRun]:
    old = RecordingRun(
        id=uuid4(),
        session_id=uuid4(),
        fence=1,
        run_no=1,
        process_info={
            "input_protocol": "HLS",
            "input_last_media_at": "2026-12-20T08:11:10.725114+00:00",
            "hls_boundary": {"format": "mpegts", "key": "a" * 64, "next_sequence": 5},
        },
    )
    new = RecordingRun(
        id=uuid4(),
        session_id=old.session_id,
        fence=2,
        run_no=2,
        process_info={
            "input_protocol": "HLS",
            "input_first_media_at": "2026-12-20T16:11:19.939817+08:00",
            "previous_end_ms": 2148,
            "start_ms": 3174,
            "gap_reason": "DISCONNECT",
            "hls_boundary": {
                "format": "mpegts",
                "key": "a" * 64,
                "first_sequence": 6,
                "next_sequence": 7,
                "first_discontinuity": False,
            },
        },
    )
    return old, new


def test_receipt_interval_is_independent_of_index_and_source_timeline(tmp_path: Path) -> None:
    old, new = resumed_hls()
    new.process_info["input_protocol"] = "FLV"
    assert reconnect_evidence(tmp_path, [old, new]) == [
        ReconnectEvidence(2, 1026, 9214, None, None)
    ]


@pytest.mark.parametrize("stamp", [None, "bad", "2026-12-20T08:11:11", "2026-12-20T08:10:00Z"])
def test_old_invalid_or_reversed_clock_is_unknown(tmp_path: Path, stamp: str | None) -> None:
    old, new = resumed_hls()
    new.process_info["input_first_media_at"] = stamp
    new.process_info["hls_boundary"].pop("first_sequence")
    assert reconnect_evidence(tmp_path, [old, new]) == [
        ReconnectEvidence(2, 1026, None, None, None)
    ]


@pytest.mark.parametrize("change", [{"key": "b" * 64}, {"format": "mp4"}, {"first_sequence": 3}])
def test_unrelated_or_reset_playlist_cannot_prove_skipped_sequences(
    tmp_path: Path, change: dict[str, object]
) -> None:
    old, new = resumed_hls()
    new.process_info["hls_boundary"].update(change)
    boundary = reconnect_evidence(tmp_path, [old, new])[0]
    assert boundary.hls_skipped_sequences is None
    assert boundary.source_dual_pts_gap_ms is None


async def record(root: Path, run: RecordingRun, piece: bytes) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        yield piece

    folder = root / run.id.hex
    folder.mkdir()
    with InputJournal(folder, max_bytes=10**6, reserve_bytes=0, media_format="mpegts") as journal:
        await journal.capture(chunks())
        proof = await journal.evidence(str(run.id), str(run.session_id), run.fence)
    run.process_info["input_capture"] = proof.metadata()


def test_same_hls_playlist_uses_verified_packet_edges_and_sequence(tmp_path: Path) -> None:
    subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=size=96x96:rate=25",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=48000",
            "-t",
            "3",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-bf",
            "0",
            "-g",
            "25",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-f",
            "hls",
            "-hls_time",
            "1",
            str(tmp_path / "live.m3u8"),
        ],
        check=True,
        timeout=10,
    )
    old, new = resumed_hls()
    asyncio.run(record(tmp_path, old, (tmp_path / "live0.ts").read_bytes()))
    asyncio.run(record(tmp_path, new, (tmp_path / "live2.ts").read_bytes()))
    gap = reconnect_evidence(tmp_path, [old, new])[0]
    assert gap.hls_skipped_sequences == 1
    assert gap.source_dual_pts_gap_ms is not None
    assert 900 <= gap.source_dual_pts_gap_ms <= 1000
    assert gap.receipt_interval_ms == 9214
    assert gap.indexed_pause_ms == 1026

    new.process_info["hls_boundary"]["first_discontinuity"] = True
    assert reconnect_evidence(tmp_path, [old, new])[0].source_dual_pts_gap_ms is None
    new.process_info["hls_boundary"]["first_discontinuity"] = False
    new.process_info["input_capture"]["sha256"] = "b" * 64
    assert reconnect_evidence(tmp_path, [old, new])[0].source_dual_pts_gap_ms is None
