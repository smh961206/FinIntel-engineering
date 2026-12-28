"""独立音频 Worker 的封存 TS 批次解码器。只读管道，不接入平台。"""

import asyncio
import io
import wave
from contextlib import suppress
from dataclasses import dataclass, field
from uuid import UUID

_RATE = 16000
_MAX_INPUT_BYTES = 128 * 1024**2
_MAX_SAMPLES = 60 * _RATE


@dataclass(frozen=True, slots=True)
class AudioSegment:
    run_id: UUID
    seq: int
    start_ms: int
    sample_count: int
    wav: bytes = field(repr=False)

    @property
    def end_ms(self) -> int:
        return self.start_ms + (self.sample_count + 15) // 16


async def decode_spools(
    run_id: UUID, seq: int, start_ms: int, spools: tuple[bytes, ...], *, tail: bool = False
) -> AudioSegment:
    """同一 run 的有序连续封存片。只在结束或断流时允许不足五片。"""
    if seq < 0 or start_ms < 0 or not 1 <= len(spools) <= 5 or (not tail and len(spools) != 5):
        raise ValueError("无效音频分片批次")
    if sum(map(len, spools)) > _MAX_INPUT_BYTES:
        raise ValueError("音频输入超限")
    for part in spools:
        if not part or len(part) % 188 or part[::188] != b"G" * (len(part) // 188):
            raise ValueError("TS 封存片不完整")
    # 输出多取一秒用于识别超限，禁止把静默截断的 PCM 作为完整结果。
    process = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-loglevel",
        "error",
        "-xerror",
        "-protocol_whitelist",
        "pipe",
        "-f",
        "mpegts",
        "-i",
        "pipe:0",
        "-map",
        "0:a:0",
        "-ac",
        "1",
        "-ar",
        str(_RATE),
        "-t",
        "61",
        "-f",
        "s16le",
        "pipe:1",
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        async with asyncio.timeout(30):
            pcm, _ = await process.communicate(b"".join(spools))
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            await process.communicate()
    if process.returncode != 0 or not pcm or len(pcm) % 2 or len(pcm) > 2 * _MAX_SAMPLES:
        raise ValueError("音频解码失败或时长超限")
    return pcm_segment(run_id, seq, start_ms, pcm)


def pcm_segment(run_id: UUID, seq: int, start_ms: int, pcm: bytes) -> AudioSegment:
    if not pcm or len(pcm) % 2 or len(pcm) > 2 * _MAX_SAMPLES or seq < 0 or start_ms < 0:
        raise ValueError("音频样本或坐标无效")
    stream = io.BytesIO()
    with wave.open(stream, "wb") as writer:
        writer.setparams((1, 2, _RATE, 0, "NONE", "not compressed"))
        writer.writeframes(pcm)
    return AudioSegment(run_id, seq, start_ms, len(pcm) // 2, stream.getvalue())
