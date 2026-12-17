"""五路本地实时封片与两轮 ASR，发送操作由宿主显式注入。"""

import asyncio
import hashlib
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from finintel_poc04.listening import ROOT, Clip, load_clips
from finintel_poc04.paced_replay import SIZE, WINDOWS, pcm


@dataclass(frozen=True)
class Chunk:
    channel: int
    seq: int
    clip: Clip
    path: Path
    origin: float
    sealed: float


def sources() -> list[list[Clip]]:
    clips = {c.key: c for c in load_clips(ROOT)}
    ref = ROOT.parents[1] / "docs/development/poc/POC-04/evidence/flow04-local-20261217.json"
    events = json.loads(ref.read_text())["events"]
    expected = {(r["channel"], r["seq"]): r["pcm_sha256"] for r in events}
    pairs = []
    for ch, k in enumerate(WINDOWS, 1):
        pair = [clips[k[:-2] + f"{int(k[-2:]) + seq:02}"] for seq in range(2)]
        for seq, c in enumerate(pair):
            if hashlib.sha256(pcm(c)).hexdigest() != expected[ch, seq]:
                raise ValueError("与上次回放不符")
        pairs.append(pair)
    if len({c.result.source_sha256 for pair in pairs for c in pair}) != 10:
        raise ValueError("重复输入")
    return pairs


def seal(clip: Clip, path: Path, data: bytes) -> None:
    original = (ROOT / clip.path).read_bytes()
    wav = original[:44] + data
    if len(data) != SIZE or hashlib.sha256(wav).hexdigest() != clip.result.source_sha256:
        raise ValueError("封片与原始音频不符")
    with path.open("xb") as w:
        w.write(wav)


async def record(ch: int, pair: list[Clip], folder: Path, emit: Callable[[Chunk], None]) -> None:
    source = folder / f"{ch}.pcm"
    await asyncio.to_thread(lambda: source.write_bytes(b"".join(map(pcm, pair))))
    origin = time.monotonic()
    proc = await asyncio.create_subprocess_exec(
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-re",
        "-readrate_initial_burst",
        "0",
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
            raise RuntimeError("管道不可用")
        async with asyncio.timeout(85):
            for seq, clip in enumerate(pair):
                path = folder / f"{ch}-{seq}.wav"
                data = await proc.stdout.readexactly(SIZE)
                await asyncio.to_thread(seal, clip, path, data)
                emit(Chunk(ch, seq, clip, path, origin + 30 * seq, time.monotonic()))
            if await proc.stdout.read() or await proc.wait():
                raise RuntimeError("录制异常")
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def run_waves(
    pairs: list[list[Clip]],
    folder: Path,
    send: Callable[[Chunk], Awaitable[None]],
    recorder: Callable[[int, list[Clip], Path, Callable[[Chunk], None]], Awaitable[None]] = record,
) -> list[Chunk]:
    """录制与识别独立。任何异常只关闭新发送，等待录制和在途请求结束。"""
    if len(pairs) != 5 or any(len(pair) != 2 for pair in pairs):
        raise ValueError("需要五路各两片")
    ready = [asyncio.Event(), asyncio.Event()]
    sealed: dict[tuple[int, int], Chunk] = {}
    failures: list[Exception] = []

    def emit(chunk: Chunk) -> None:
        ch, seq = chunk.channel, chunk.seq
        if (
            not 1 <= ch <= 5
            or seq not in (0, 1)
            or (ch, seq) in sealed
            or chunk.clip != pairs[ch - 1][seq]
        ):
            raise ValueError("重复或错误的封片")
        sealed[ch, seq] = chunk
        if all((i, seq) in sealed for i in range(1, 6)):
            ready[seq].set()

    async def produce(ch: int, pair: list[Clip]) -> None:
        try:
            await recorder(ch, pair, folder, emit)
            if any((ch, s) not in sealed for s in range(2)):
                raise ValueError("录制缺片")
        except Exception as exc:
            failures.append(exc)
            for event in ready:
                event.set()

    async def dispatch(chunk: Chunk) -> None:
        if failures:
            return
        try:
            await send(chunk)
        except Exception as exc:
            failures.append(exc)

    async with asyncio.TaskGroup() as group:
        for channel, pair in enumerate(pairs, 1):
            group.create_task(produce(channel, pair))
        for seq, event in enumerate(ready):
            await event.wait()
            if failures:
                break
            await asyncio.gather(*(dispatch(sealed[c, seq]) for c in range(1, 6)))
    if failures:
        raise ExceptionGroup("停止后续请求", failures)
    return list(sealed.values())
