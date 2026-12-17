"""本机合成 TS 尾片跨 M1-02、M1-03 的契约回归。"""

import asyncio
import subprocess
from datetime import UTC, datetime
from uuid import uuid4

from finintel.recording.audio import decode_spools
from finintel.transcription import AudioSegment, Transcript


def test_recording_tail_is_asr_input() -> None:
    ts = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "sine=frequency=440:duration=1.25",
            "-c:a",
            "aac",
            "-f",
            "mpegts",
            "pipe:1",
        ],
        timeout=15,
        stdout=subprocess.PIPE,
        check=True,
    ).stdout
    run_id = uuid4()
    tail = asyncio.run(decode_spools(run_id, 0, 0, (ts,), tail=True))
    segment = AudioSegment.from_wav(
        tail.wav,
        run_id=tail.run_id,
        seq=tail.seq,
        start_ms=tail.start_ms,
        sample_count=tail.sample_count,
    )
    assert segment.run_id == run_id
    assert segment.end_ms == tail.end_ms
    # AAC 可有编码填充，实际采样数决定尾片边界。
    assert 1200 <= segment.end_ms <= 1350
    transcript = Transcript()
    now = datetime.now(UTC)
    transcript.register(segment, at=now)
    pending = transcript.snapshot(at=now)
    assert pending.watermark == 0
    assert pending.rows[0].text is None
