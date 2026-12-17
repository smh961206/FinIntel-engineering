"""仅使用临时合成流，不连接平台或登录态。"""

import asyncio
import io
import subprocess
import wave
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.recording.audio import decode_spools
from finintel.recording.session import Gap, Session

T0 = datetime(2026, 12, 17, tzinfo=UTC)


def test_offline_requires_continuous_confirmation() -> None:
    session = Session(uuid4(), T0).begin_run()
    suspect = session.observe("OFFLINE", T0 + timedelta(seconds=1))
    assert suspect.state == "SUSPECT_END"
    unknown = suspect.observe("UNKNOWN", T0 + timedelta(seconds=120))
    assert unknown.offline_since is None
    assert unknown.observe("OFFLINE", T0 + timedelta(seconds=2)) is unknown
    repeated = unknown.observe("OFFLINE", T0 + timedelta(seconds=121))
    assert repeated.observe("OFFLINE", T0 + timedelta(seconds=240)).state == "SUSPECT_END"
    final = repeated.observe("OFFLINE", T0 + timedelta(seconds=241))
    assert final.state == "FINALIZING"
    assert final.sealed().state == "CLOSED"
    with pytest.raises(ValueError, match="不允许开录"):
        unknown.disconnected(1).begin_run()


def test_reconnect_new_run_preserves_session_gap_and_rejects_stale_media() -> None:
    first = Session(uuid4(), T0).begin_run()
    first, gap = first.media(1, 0, 6112, precision="PTS")
    assert gap is None
    with pytest.raises(ValueError, match="不允许开录"):
        first.disconnected(1).begin_run()
    second = (
        first.disconnected(1)
        .observe("LIVE", T0 + timedelta(seconds=10), matched_session=first.session_id)
        .begin_run()
    )
    assert second.run_no == 2
    with pytest.raises(ValueError, match="无效录制代次"):
        second.media(1, 6112, 7000, precision="PTS")
    with pytest.raises(ValueError, match="无效会话偏移"):
        second.media(2, 6000, 7000, precision="PTS")
    second, gap = second.media(2, 10201, 16500, precision="ESTIMATED")
    assert gap == Gap(6112, 10201, "DISCONNECT", "ESTIMATED")
    assert second.session_id == first.session_id


def test_manual_stop_and_new_broadcast() -> None:
    stopped = Session(uuid4(), T0).begin_run().stop()
    same = stopped.observe("LIVE", T0 + timedelta(seconds=10), matched_session=stopped.session_id)
    with pytest.raises(ValueError, match="不允许开录"):
        same.begin_run()
    assert same.begin_run(resume=True).run_no == 2
    changed = stopped.observe("LIVE", T0 + timedelta(seconds=20), matched_session=uuid4())
    assert changed.state == "FINALIZING"
    with pytest.raises(ValueError, match="不允许开录"):
        changed.begin_run(resume=True)
    with pytest.raises(ValueError, match="开播必须先核验场次"):
        stopped.observe("LIVE", T0 + timedelta(seconds=21))


def test_real_ffmpeg_single_input_copy_and_audio_tail(tmp_path: Path) -> None:
    source = tmp_path / "source.mkv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=5:duration=32",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=16000:duration=32",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-sc_threshold",
            "0",
            "-g",
            "10",
            "-bf",
            "0",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        timeout=20,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(source),
            "-map",
            "0",
            "-c",
            "copy",
            "-f",
            "segment",
            "-segment_time",
            "60",
            str(tmp_path / "video-%d.mkv"),
            "-map",
            "0",
            "-c",
            "copy",
            "-f",
            "segment",
            "-segment_time",
            "6",
            str(tmp_path / "audio-%d.ts"),
        ],
        check=True,
        timeout=20,
    )
    assert (tmp_path / "video-0.mkv").stat().st_size > 0
    parts = tuple(path.read_bytes() for path in sorted(tmp_path.glob("audio-*.ts")))
    assert len(parts) == 6
    run_id = uuid4()
    full = asyncio.run(decode_spools(run_id, 0, 127, parts[:5]))
    tail = asyncio.run(decode_spools(run_id, 1, full.end_ms, parts[5:], tail=True))
    assert 29 * 16000 <= full.sample_count <= 31 * 16000
    assert 1 * 16000 <= tail.sample_count <= 3 * 16000
    for seq, part in enumerate((full, tail)):
        assert (part.run_id, part.seq) == (run_id, seq)
        with wave.open(io.BytesIO(part.wav)) as wav:
            assert wav.getparams()[:4] == (1, 2, 16000, part.sample_count)
            assert len(wav.readframes(part.sample_count)) == 2 * part.sample_count
        assert part.end_ms == part.start_ms + (part.sample_count + 15) // 16


def test_partial_batch_or_corrupt_input_cannot_be_published() -> None:
    with pytest.raises(ValueError, match="分片批次"):
        asyncio.run(decode_spools(uuid4(), 0, 0, (b"incomplete",)))
    with pytest.raises(ValueError, match="不完整"):
        asyncio.run(decode_spools(uuid4(), 0, 0, (b"corrupt",), tail=True))
    with pytest.raises(ValueError, match="解码失败"):
        asyncio.run(decode_spools(uuid4(), 0, 0, (b"G" * 188,), tail=True))
