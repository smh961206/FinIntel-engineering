"""已核验 WAV、受控真实 ASR 合约及费用边界的离线测试。"""

import asyncio
import io
import json
import subprocess
import wave
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.errors import FailureStage, ProviderCallError
from finintel.ai.models import ASRRequest
from finintel.recording.dispatch import _audio_span, _batches, _real_audio_start
from finintel.transcription.audio import AudioSegment


def _audio(tmp_path: Path) -> tuple[ASRRequest, Path, bytes]:
    stream = io.BytesIO()
    with wave.open(stream, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(b"\x00\x00" * 16000)
    data = stream.getvalue()
    audio = AudioSegment.from_wav(data, run_id=uuid4(), seq=0, start_ms=0, sample_count=16000)
    path = tmp_path / "audio" / audio.sha256[:2] / (audio.sha256 + ".wav")
    path.parent.mkdir(parents=True)
    path.write_bytes(data)
    return (
        audio.request(
            audio_ref=f"artifact:{uuid4()}",
            preprocessing_version="pcm16-v1",
            provider_config_hash="test",
            generation=0,
            timeout_seconds=10,
        ),
        path,
        data,
    )


def test_deepseek_contract(tmp_path: Path) -> None:
    request, _, wav = _audio(tmp_path)

    async def run() -> None:
        def respond(call: httpx.Request) -> httpx.Response:
            assert str(call.url) == "https://api.deepseek.com/v1/tools/asr"
            assert call.method == "POST"
            assert call.headers["Authorization"] == "Bearer fixture-key"
            assert b'name="file"; filename="audio.wav"' in call.read()
            assert wav in call.read()
            return httpx.Response(
                200, json={"request_id": "fixture-1", "text": "示例转写", "duration_ms": 1000}
            )

        provider = DeepSeekASRProvider(
            tmp_path,
            SecretStr("fixture-key"),
            rate_per_hour=Decimal("0.78"),
            price_version="fixture",
            transport=httpx.MockTransport(respond),
        )
        try:
            estimate = provider.estimate_asr(request)
            response = await provider.transcribe(request)
            assert response.text == "示例转写"
            assert response.provider_request_id == "fixture-1"
            assert response.duration_seconds == 1
            assert response.usage.audio_seconds == 1
            assert response.actual_cost == estimate.amount == Decimal("0.00021667")
            assert not response.simulated
        finally:
            await provider.close()

    asyncio.run(run())


@pytest.mark.parametrize(
    ("status", "stage", "unknown"),
    [
        (429, FailureStage.BEFORE_SEND, False),
        (401, FailureStage.BEFORE_SEND, False),
        (302, FailureStage.AFTER_SEND, True),
        (503, FailureStage.AFTER_SEND, True),
    ],
)
def test_deepseek_failure(tmp_path: Path, status: int, stage: FailureStage, unknown: bool) -> None:
    request, _, _ = _audio(tmp_path)

    async def run() -> None:
        calls = []

        def respond(call: httpx.Request) -> httpx.Response:
            calls.append(call.url)
            return httpx.Response(
                status, headers={"Location": "https://example.invalid/", "Retry-After": "2"}
            )

        provider = DeepSeekASRProvider(
            tmp_path,
            SecretStr("fixture-key"),
            rate_per_hour=Decimal("0.78"),
            price_version="fixture",
            transport=httpx.MockTransport(respond),
        )
        try:
            with pytest.raises(ProviderCallError) as failure:
                await provider.transcribe(request)
            assert failure.value.stage == stage
            assert failure.value.cost_unknown is unknown
            assert len(calls) == 1
            if status == 429:
                assert failure.value.retry_after_seconds == 2
        finally:
            await provider.close()

    asyncio.run(run())


def test_corrupt_wav_never_sent(tmp_path: Path) -> None:
    request, path, data = _audio(tmp_path)
    path.write_bytes(data[:-1] + b"\x01")

    async def run() -> None:
        def reject(_: httpx.Request) -> httpx.Response:
            pytest.fail("损坏音频不得发送")

        provider = DeepSeekASRProvider(
            tmp_path,
            SecretStr("fixture-key"),
            rate_per_hour=Decimal("0.78"),
            price_version="fixture",
            transport=httpx.MockTransport(reject),
        )
        try:
            with pytest.raises(ProviderCallError) as failure:
                await provider.transcribe(request)
            assert failure.value.stage == FailureStage.BEFORE_SEND
        finally:
            await provider.close()

    asyncio.run(run())


def test_spool_groups_stable_across_gaps_and_checkpoints() -> None:
    records = [
        (0, 6000, 1, ""),
        (6000, 12000, 1, ""),
        (15000, 21000, 1, ""),
        (21000, 27000, 1, ""),
        (27000, 33000, 1, ""),
    ]
    assert _batches(records) == [(0, 2), (2, 5)]
    assert _batches([*records, (33000, 39000, 1, "")]) == [(0, 2), (2, 5), (5, 6)]


def test_real_audio_start_preserves_packet_time_and_gap() -> None:
    # 真实抖音批次的音频起点约 29.994 秒，视频片界 30.261 秒。
    assert _real_audio_start(29994, 29995, Fraction(0)) == 29995
    # 毫秒向上取整误差在连续批次上累积，不是音频重复。
    assert _real_audio_start(122986, 122988, Fraction(0)) == 122988
    assert _real_audio_start(123000, 122990, Fraction(12, 1000)) == 123002
    with pytest.raises(ValueError, match="包时间重叠"):
        _real_audio_start(122970, 122990, Fraction(-20, 1000))


def test_verified_cross_batch_aac_frame_overlap() -> None:
    from finintel.recording.dispatch import PacketClock, verified_frame_overlap

    frame = Fraction(1024, 44100)
    previous = PacketClock(
        Fraction(0),
        frame * 8,
        frame * 8,
        first_hash="prev-first",
        last_hash="prev-last",
        sample_rate=44100,
        codec_name="aac",
        time_base=Fraction(1, 90000),
    )
    current = PacketClock(
        previous.end - Fraction(21944, 1_000_000),
        frame * 8,
        previous.end - Fraction(21944, 1_000_000) + frame * 8,
        first_hash="next-first",
        last_hash="next-last",
        sample_rate=44100,
        codec_name="aac",
        time_base=Fraction(1, 90000),
    )
    gap = current.first - previous.end
    assert verified_frame_overlap(previous, current, gap)
    assert not verified_frame_overlap(previous, current, Fraction(-2, 1000))
    same = PacketClock(
        current.first,
        current.pcm_span,
        current.end,
        first_hash="prev-last",
        last_hash="next-last",
        sample_rate=44100,
        codec_name="aac",
        time_base=Fraction(1, 90000),
    )
    assert not verified_frame_overlap(previous, same, gap)
    wide = PacketClock(
        previous.end - frame - Fraction(10, 1000),
        current.pcm_span,
        current.end,
        first_hash="next-first",
        last_hash="next-last",
        sample_rate=44100,
        codec_name="aac",
        time_base=Fraction(1, 90000),
    )
    assert not verified_frame_overlap(previous, wide, wide.first - previous.end)


def test_explicit_fake_route_remains_available_when_real_asr_is_default(tmp_path: Path) -> None:
    from finintel.ai.models import ProviderCapability
    from finintel.ai.providers import ProviderRegistration, ProviderRegistry, register_fake_provider

    request, _, _ = _audio(tmp_path)

    async def run() -> None:
        def reject(_: httpx.Request) -> httpx.Response:
            pytest.fail("已有 Fake 任务不得转发到真实接口")

        provider = DeepSeekASRProvider(
            tmp_path,
            SecretStr("fixture-key"),
            rate_per_hour=Decimal("0.78"),
            price_version="fixture",
            transport=httpx.MockTransport(reject),
        )
        try:
            registry = ProviderRegistry()
            register_fake_provider(registry)
            registry.register(
                ProviderRegistration(
                    capability=ProviderCapability.ASR,
                    provider_name="deepseek",
                    model_id="deepseek-tools-asr",
                    config_version="fixture",
                    provider=provider,
                ),
                default=True,
            )
            response = await registry.transcribe(
                request, provider_name="fake", model_id="fake-model-v1"
            )
            assert response.simulated
        finally:
            await provider.close()

    asyncio.run(run())


@pytest.mark.parametrize(("rate", "count"), [(44100, 803), (48000, 1547)])
def test_packet_span_uses_pts(monkeypatch: pytest.MonkeyPatch, rate: int, count: int) -> None:
    ticks = Fraction(1024 * 90000, rate)
    packets = [
        {"pts": 12345 + round(i * ticks), "duration": int(ticks), "flags": "K_"}
        for i in range(count)
    ]

    def probe(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        data = {"streams": [{"time_base": "1/90000"}], "packets": packets}
        return subprocess.CompletedProcess([], 0, json.dumps(data).encode(), b"")

    monkeypatch.setattr(subprocess, "run", probe)
    first, span, end = _audio_span((b"fixture",))
    assert first == Fraction(12345, 90000)
    assert end == first + span
    assert abs(span - Fraction(1024 * count, rate)) < Fraction(2, 90000)
    packets[10]["pts"] = 12345 + round(10 * ticks) + 900
    with pytest.raises(ValueError, match="缺口"):
        _audio_span((b"fixture",))


@pytest.mark.parametrize("jump_ticks", [-1970, 195548])
def test_aac_single_clock_jump(monkeypatch: pytest.MonkeyPatch, jump_ticks: int) -> None:
    from finintel.recording.dispatch import _packet_clock

    ticks = Fraction(1024 * 90000, 44100)
    packets = [
        {
            "pts": round(i * ticks) + (jump_ticks if i >= 112 else 0),
            "duration": int(ticks),
            "flags": "K_",
            "data_hash": str(i),
        }
        for i in range(191)
    ]
    stream = {"time_base": "1/90000", "codec_name": "aac", "sample_rate": "44100"}

    def probe(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(
            [], 0, json.dumps({"streams": [stream], "packets": packets}).encode(), b""
        )

    monkeypatch.setattr(subprocess, "run", probe)
    clock = _packet_clock((b"fixture",))
    (jump,) = clock.jumps
    assert jump.index == 112
    assert jump.cut_ms == 2601
    assert clock.evidence() == {"packet_index": 112, "packet_jump": str(jump.delta)}
    assert abs(clock.pcm_span - Fraction(191 * 1024, 44100)) < Fraction(3, 90000)
    assert clock.end - clock.first == clock.pcm_span + jump.delta
    for key, value in (
        ("flags", "C"),
        ("data_hash", "111"),
        ("pts", packets[111]["pts"]),
        ("duration", 2000),
    ):
        with monkeypatch.context() as ctx:
            ctx.setitem(packets[112], key, value)
            with pytest.raises(ValueError, match="真实音轨"):
                _packet_clock((b"fixture",))
    stream["codec_name"] = "mp3"
    with pytest.raises(ValueError, match="真实音轨"):
        _packet_clock((b"fixture",))
    stream["codec_name"] = "aac"
    packets[0].pop("duration")
    with pytest.raises(ValueError, match="真实音轨缺少可核验时间"):
        _packet_clock((b"fixture",))


@pytest.mark.parametrize("rate", [44100, 48000])
def test_aac_ts_two_discontinuities_with_real_decode(rate: int) -> None:
    from finintel.recording.audio import decode_spools
    from finintel.recording.dispatch import _packet_clock, _split_at_jumps

    # 在编码后修改包时钟，保留源样本。两种常用采样率均须逐样本复原。
    shift = "if(gte(N,50),30/TB,0)+if(gte(N,100),2.414/TB,0)"
    stream = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"anoisesrc=r={rate}:d=4:s=16",
            "-threads",
            "1",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-bsf:a",
            f"setts=pts='PTS+{shift}':dts='DTS+{shift}'",
            "-f",
            "mpegts",
            "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        timeout=10,
    ).stdout
    clock = _packet_clock((stream,))
    sealed = asyncio.run(decode_spools(uuid4(), 3, 0, (stream,), tail=True))
    assert abs(clock.pcm_span * 16000 - sealed.sample_count) < 80
    _, chunks = _split_at_jumps(sealed, clock.jumps, None)
    first, second, third = chunks
    assert second.start_ms - first.end_ms == 30000
    assert third.start_ms - second.end_ms == 2414
    assert b"".join(chunk.wav[44:] for chunk in chunks) == sealed.wav[44:]


def test_repeated_aac_gaps_keep_all_samples_and_original_positions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from finintel.recording.audio import AudioSegment
    from finintel.recording.dispatch import _packet_clock, _split_at_jumps

    stream = {"time_base": "1/90000", "codec_name": "aac", "sample_rate": "48000"}
    packets = [
        {
            "pts": i * 1920 + (i >= 75) * 2700000 + (i >= 150) * 217260,
            "duration": 1920,
            "data_hash": str(i),
        }
        for i in range(225)
    ]

    def probe(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        return subprocess.CompletedProcess(
            [], 0, json.dumps({"streams": [stream], "packets": packets}).encode(), b""
        )

    monkeypatch.setattr(subprocess, "run", probe)
    clock = _packet_clock((b"fixture",))
    assert clock.pcm_span == Fraction(48, 10)
    assert clock.evidence() == {"packet_jumps": [[75, "30"], [150, "1207/500"]]}
    pcm = bytes(range(256)) * 600
    audio = AudioSegment(uuid4(), 3, 5000, len(pcm) // 2, bytes(44) + pcm)
    cuts, chunks = _split_at_jumps(audio, clock.jumps, None)
    assert cuts == [0, 25600, 51200, 76800]
    assert [(c.seq, c.start_ms, c.end_ms) for c in chunks] == [
        (3, 5000, 6600),
        (4, 36600, 38200),
        (5, 40614, 42214),
    ]
    assert b"".join(c.wav[44:] for c in chunks) == pcm
    assert _split_at_jumps(audio, clock.jumps, cuts) == (cuts, chunks)
    with pytest.raises(ValueError, match="历史切点"):
        _split_at_jumps(audio, clock.jumps, [0, 76800])
    with monkeypatch.context() as ctx:
        ctx.setitem(packets[150], "data_hash", "149")
        with pytest.raises(ValueError, match="缺口"):
            _packet_clock((b"fixture",))
    # 先跳再回、时钟多次交错不能用净偏差通过校验。
    for i in range(150, len(packets)):
        packets[i]["pts"] = i * 1920 + 2700000 - 900
    with pytest.raises(ValueError, match="缺口"):
        _packet_clock((b"fixture",))
