"""五路本地 PCM 实时回放。只用历史回执模拟识别，禁止访问供应商。"""

import asyncio
import hashlib
import json
import math
import tempfile
import time
import wave
from pathlib import Path
from typing import Any

from finintel_poc04.listening import ROOT, Clip, load_clips

SIZE = 960000
WINDOWS = ("B1-clip-01", "B1-clip-03", "B2-v1-01", "B2-v2-01", "B2-v3-01")


def pcm(clip: Clip) -> bytes:
    with wave.open(str(ROOT / clip.path), "rb") as f:
        return f.readframes(480000)


async def run() -> dict[str, Any]:
    clips = {c.key: c for c in load_clips(ROOT)}
    slots = asyncio.Semaphore(8)
    outcomes: list[dict[str, Any]] = []
    start = time.monotonic()

    async def replay(channel: int, seq: int, clip: Clip, saved: Path, origin: float) -> None:
        queued = time.monotonic()
        state = "replayed"
        if channel == 1 and seq == 0:
            # 一路等待超过整片时长，不持有任何识别槽。
            await asyncio.sleep(35)
            state = "budget_wait_replayed"
        async with slots:
            if channel == 2 and seq == 0:
                state = "timeout_held"
            else:
                await asyncio.sleep(clip.result.elapsed_ms / 1000)
            data = await asyncio.to_thread(saved.read_bytes)
            if data != await asyncio.to_thread(pcm, clip):
                raise ValueError("录制内容与历史音频不一致")
            outcomes.append(
                dict(
                    channel=channel,
                    seq=seq,
                    state=state,
                    pcm_sha256=hashlib.sha256(data).hexdigest(),
                    sealed_ms=round((queued - origin) * 1000),
                    end_ms=round((time.monotonic() - origin) * 1000),
                )
            )

    async def record(channel: int, key: str, folder: Path) -> None:
        pair = [clips[key], clips[key[:-2] + f"{int(key[-2:]) + 1:02}"]]
        source = folder / f"{channel}.pcm"
        await asyncio.to_thread(lambda: source.write_bytes(b"".join(map(pcm, pair))))
        origin = time.monotonic()
        proc = await asyncio.create_subprocess_exec(
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-re",
            "-f",
            "s16le",
            "-ar",
            "16000",
            "-ac",
            "1",
            "-i",
            str(source),
            "-f",
            "s16le",
            "pipe:1",
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            if proc.stdout is None:
                raise RuntimeError("录制管道不可用")
            async with asyncio.TaskGroup() as group:
                for seq, clip in enumerate(pair):
                    saved = folder / f"{channel}-{seq}.pcm"
                    await asyncio.to_thread(saved.write_bytes, await proc.stdout.readexactly(SIZE))
                    group.create_task(replay(channel, seq, clip, saved, origin + 30 * seq))
                if await proc.stdout.read() or await proc.wait():
                    raise RuntimeError("回放输出长度或进程状态异常")
        finally:
            if proc.returncode is None:
                proc.kill()
                await proc.wait()

    with tempfile.TemporaryDirectory() as tmp:
        async with asyncio.timeout(100), asyncio.TaskGroup() as tasks:
            for ch, key in enumerate(WINDOWS, 1):
                tasks.create_task(record(ch, key, Path(tmp)))
    if {(r["channel"], r["seq"]) for r in outcomes} != {
        (c, s) for c in range(1, 6) for s in range(2)
    }:
        raise ValueError("存在未记录的片段")
    normal = sorted(r["end_ms"] for r in outcomes if r["state"] == "replayed")
    return dict(
        mode="local_ffmpeg_historical_asr_replay",
        provider_requests=0,
        elapsed_ms=round((time.monotonic() - start) * 1000),
        normal_n=len(normal),
        normal_p95_ms=normal[math.ceil(0.95 * len(normal)) - 1],
        silent_loss=0,
        events=outcomes,
    )


if __name__ == "__main__":
    print(json.dumps(asyncio.run(run()), indent=2))
