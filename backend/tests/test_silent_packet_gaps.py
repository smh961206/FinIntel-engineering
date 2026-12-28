"""封存 AAC 的重复包不能靠摘要相同或能量阈值判定静音。"""

import asyncio
import json
import subprocess
from fractions import Fraction
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest

from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.db.models import MediaSegment, RecordingRun
from finintel.recording import dispatch
from finintel.recording.audio import AudioSegment


def _probe(monkeypatch: pytest.MonkeyPatch, change: str = "") -> None:
    stream = {
        "codec_name": "aac",
        "profile": "LC",
        "channels": 2,
        "time_base": "1/90000",
        "sample_rate": "48000",
    }
    packets = [
        {"pts": i * 1920 + min(10, i // 10) * 9000, "duration": 1920, "data_hash": "zero"}
        for i in range(120)
    ]
    frames = [{"pts": p["pts"], "nb_samples": 1024} for p in packets]
    pcm = bytearray(len(frames) * 8192)
    pcm[0] = pcm[-1] = 1
    if change == "frame":
        frames[60]["pts"] = 1
    if change == "sample":
        pcm[60 * 8192 + 4] = 1
    if change == "truncated":
        pcm.pop()
    if change == "overlap":
        packets[10]["pts"] = 10 * 1920 - 900
    if change == "profile":
        stream["profile"] = "HE-AAC"
    if change == "mixed":
        packets[60]["data_hash"] = "other"
    if change == "corrupt":
        packets[59]["flags"] = "C"

    def probe(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        if cmd[0] == "ffmpeg":
            return subprocess.CompletedProcess(cmd, 0, bytes(pcm), b"")
        values = {"frames": frames} if "-show_frames" in cmd else {"packets": packets}
        return subprocess.CompletedProcess(
            cmd, 0, json.dumps({"streams": [stream], **values}).encode(), b""
        )

    monkeypatch.setattr(subprocess, "run", probe)


def test_repeated_silent_packets_preserve_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    _probe(monkeypatch)
    clock = dispatch._packet_clock((b"test",))
    assert clock.pcm_span == Fraction(256, 100)
    assert len(clock.jumps) == 10
    assert clock.evidence()["resume_sample"] == 2133 * 16
    pcm = b"\x01\x00" * 1600 + bytes(2 * 37760) + b"\x02\x00" * 1600
    source = AudioSegment(uuid4(), 5, 1000, 40960, bytes(44) + pcm)
    cuts, chunks = dispatch._split_at_jumps(source, clock.jumps, None)
    assert cuts == [0, 213 * 16, 40960]
    assert [(c.seq, c.start_ms, c.end_ms) for c in chunks] == [(5, 1000, 1213), (6, 4133, 4560)]
    assert chunks[0].wav[44:] == pcm[: 213 * 32]
    assert chunks[1].wav[44:] == pcm[2133 * 32 :]
    assert dispatch._split_at_jumps(source, clock.jumps, cuts) == (cuts, chunks)
    with pytest.raises(ValueError, match="历史切点"):
        dispatch._split_at_jumps(source, clock.jumps, [0, 40960])


@pytest.mark.parametrize(
    "change", ["frame", "sample", "truncated", "overlap", "profile", "mixed", "corrupt"]
)
def test_reject_unverified_repeated_packets(monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    _probe(monkeypatch, change)
    with pytest.raises(ValueError, match="真实音轨"):
        dispatch._packet_clock((b"test",))


def test_resume_silent_gap_after_first_task(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """首段已派发后重启只给右侧建单，完成再次扫描复用任务。"""
    _probe(monkeypatch)
    run = RecordingRun(id=uuid4(), session_id=uuid4(), run_no=1, state="RECORDING", process_info={})
    runtime, providers = MagicMock(), MagicMock()
    providers.registration.return_value.provider = MagicMock(spec=DeepSeekASRProvider)
    db = runtime.database.session.return_value.__aenter__.return_value
    prior = MagicMock()
    prior.all.return_value = []
    db.execute = AsyncMock(return_value=prior)
    registered: list[MediaSegment] = []

    def dispatch_batch() -> None:
        db.scalar = AsyncMock(return_value=run)
        db.scalars = AsyncMock(side_effect=[registered, registered])
        asyncio.run(
            dispatch.dispatch_audio(
                runtime,
                providers,
                tmp_path,
                run.id,
                missing_only=True,
                real_sessions=(run.session_id,),
            )
        )

    async def seal(db: object, root: Path, chunk: AudioSegment, **kwargs: object) -> UUID:
        item = MediaSegment(
            run_id=run.id,
            sequence_no=chunk.seq,
            artifact_id=uuid4(),
            start_ms=chunk.start_ms,
            end_ms=chunk.end_ms,
            source_pts={
                "speech": kwargs["speech_plan"],
                "sample_count": chunk.sample_count,
                "audio_packet_end": str(kwargs["packet_end"]),
            },
        )
        registered.append(item)
        return item.artifact_id

    pcm = bytes(44 + 2 * 40960)
    with (
        patch.object(dispatch, "_manifest", return_value=[(0, 3560, 188, "a" * 64)]),
        patch.object(dispatch, "_read", return_value=(b"test",)),
        patch.object(
            dispatch, "decode_spools", return_value=AudioSegment(run.id, 0, 0, 40960, pcm)
        ),
        patch.object(dispatch, "seal_audio", side_effect=seal),
        patch.object(dispatch, "enqueue_asr") as enqueue,
    ):
        dispatch_batch()
        assert enqueue.await_count == 2
        first, last = registered
        assert last.start_ms == 3133
        registered.pop()
        first.source_pts["speech"]["resume_sample"] += 16
        with pytest.raises(ValueError, match="历史恢复位置"):
            dispatch_batch()
        first.source_pts["speech"]["resume_sample"] -= 16
        dispatch_batch()
        dispatch_batch()
        assert enqueue.await_count == 3
        assert enqueue.await_args is not None
        assert enqueue.await_args.kwargs["sequence_no"] == 1
        assert registered[-1].source_pts == last.source_pts
