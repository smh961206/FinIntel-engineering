import asyncio
from collections.abc import Callable
from pathlib import Path

import pytest
from finintel_poc04.flow_probe import Chunk, run_waves
from finintel_poc04.listening import Clip
from finintel_poc04.models import AsrResult


def sample(k: int) -> Clip:
    return Clip(
        str(k),
        "test.wav",
        AsrResult(
            request_id=str(k),
            text="测试",
            duration_ms=30000,
            elapsed_ms=100,
            source_sha256="0" * 64,
        ),
    )


@pytest.mark.parametrize("fault", ["none", "timeout", "missing", "duplicate", "rejected"])
def test_waves(tmp_path: Path, fault: str) -> None:
    async def scenario() -> None:
        pairs = [[sample(i * 2), sample(i * 2 + 1)] for i in range(5)]
        sent = []
        done = []
        recorded = []
        first = asyncio.Event()
        second = asyncio.Event()

        async def recorder(
            ch: int, pair: list[Clip], folder: Path, emit: Callable[[Chunk], None]
        ) -> None:
            for seq, clip in enumerate(pair):
                if seq:
                    await first.wait()
                if ch == 1 and fault == "missing" and seq == 0:
                    return
                item = Chunk(ch, seq, clip, folder / "fake", 0, 30)
                emit(item)
                recorded.append((ch, seq))
                if ch == 1 and fault == "duplicate" and seq == 0:
                    emit(item)
                if len(recorded) == 10:
                    second.set()

        async def send(chunk: Chunk) -> None:
            sent.append((chunk.channel, chunk.seq))
            if fault == "rejected":
                first.set()
                raise ValueError("拒绝")
            if len(sent) == 5:
                first.set()
            await second.wait()
            if fault == "timeout" and chunk.channel == 1:
                raise TimeoutError
            done.append((chunk.channel, chunk.seq))

        if fault in {"missing", "duplicate"}:
            first.set()
        async with asyncio.timeout(2):
            if fault == "none":
                assert len(await run_waves(pairs, tmp_path, send, recorder)) == 10
                assert len(done) == 10
                return
            with pytest.raises(ExceptionGroup, match="停止后续请求"):
                await run_waves(pairs, tmp_path, send, recorder)
        if fault == "timeout":
            assert len(sent) == 5
            assert len(done) == 4
            assert len(recorded) == 10
        elif fault == "rejected":
            assert len(sent) == 1
            assert len(recorded) == 10
        else:
            assert not sent

    asyncio.run(scenario())


def test_overlap_and_p95_are_independent() -> None:
    from finintel_poc04.flow_audit import summarize

    calls = [
        dict(
            channel=ch,
            seq=seq,
            start_ms=seq * 30000 + ch,
            end_ms=seq * 30000 + 100 + ch,
            seal_latency_ms=30000,
            queue_ms=ch,
            asr_ms=100,
            total_ms=30100 + ch,
        )
        for seq in range(2)
        for ch in range(1, 6)
    ]
    assert summarize(calls)["overlap_ms"] == [96, 96]
    calls[0].update(end_ms=4, asr_ms=3, total_ms=30004)
    assert not summarize(calls)["five_in_flight"]
    calls[-1].update(total_ms=90001)
    assert not summarize(calls)["within_90s"]
    with pytest.raises(ValueError, match="缺片"):
        summarize(calls[:-1])
