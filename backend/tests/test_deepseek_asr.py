"""已核验 WAV、受控真实 ASR 合约及费用边界的离线测试。"""

import asyncio
import io
import json
import subprocess
import wave
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch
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


@pytest.mark.parametrize(("profile", "rate"), [("HE-AAC", 48000), ("HE-AACv2", 44100)])
def test_he_aac_positive_jumps_require_decoded_frame_evidence(
    monkeypatch: pytest.MonkeyPatch, profile: str, rate: int
) -> None:
    from finintel.recording.audio import AudioSegment
    from finintel.recording.dispatch import _packet_clock, _split_at_jumps

    stream = {
        "time_base": "1/90000",
        "codec_name": "aac",
        "sample_rate": str(rate),
        "profile": profile,
    }
    ticks = Fraction(2048 * 90000, rate)
    packets: list[dict[str, object]] = [
        {
            "pts": round(i * ticks) + (i >= 6) * 9000 + (i >= 12) * 18000,
            "duration": int(ticks),
            "data_hash": str(i),
            "flags": "K_",
        }
        for i in range(18)
    ]
    frames = [{"pts": p["pts"], "nb_samples": 2048} for p in packets]
    decoded: dict[str, object] = {"streams": [stream.copy()], "frames": frames}

    def probe(args: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        assert kwargs["input"] == b"fixture"
        assert "profile" in args[args.index("-show_entries") + 1]
        if "-show_frames" in args:
            assert "nb_samples" in args[args.index("-show_entries") + 1]
            return subprocess.CompletedProcess(args, 0, json.dumps(decoded).encode(), b"")
        data = {"streams": [stream], "packets": packets}
        return subprocess.CompletedProcess(args, 0, json.dumps(data).encode(), b"")

    monkeypatch.setattr(subprocess, "run", probe)
    parts = (b"fix", b"ture")
    clock = _packet_clock(parts)
    assert [j.index for j in clock.jumps] == [6, 12]
    assert [j.cut_ms for j in clock.jumps] == [
        round(Fraction(2048 * i * 1000, rate)) for i in (6, 12)
    ]
    samples = round(Fraction(2048 * len(packets) * 16000, rate))
    pcm = bytes(range(256)) * (samples // 128) + bytes(2 * (samples % 128))
    source = AudioSegment(uuid4(), 4, 500, samples, bytes(44) + pcm)
    assert abs(clock.pcm_span * 16000 - samples) < 1
    cuts, chunks = _split_at_jumps(source, clock.jumps, None)
    assert chunks[1].start_ms - chunks[0].end_ms == 100
    assert chunks[2].start_ms - chunks[1].end_ms == 200
    assert b"".join(c.wav[44:] for c in chunks) == pcm
    assert _split_at_jumps(source, clock.jumps, cuts) == (cuts, chunks)
    with pytest.raises(ValueError, match="历史切点"):
        _split_at_jumps(source, clock.jumps, [0, samples])

    # 即使时长为双倍也不能推断编码档次、每包帧数或使用另一音轨的解码结果。
    for field, replacement in (
        ("streams", [{**stream, "sample_rate": "24000"}]),
        ("frames", frames[:-1]),
        ("frames", [*frames, frames[-1]]),
        ("frames", [{**frames[0], "nb_samples": 1024}, *frames[1:]]),
        ("frames", [{"nb_samples": 2048}, *frames[1:]]),
        ("frames", [frames[1], *frames[1:]]),
    ):
        with monkeypatch.context() as ctx:
            ctx.setitem(decoded, field, replacement)
            with pytest.raises(ValueError, match="逐帧采样"):
                _packet_clock(parts)
    for label in ("LC", "unknown", ""):
        with monkeypatch.context() as ctx:
            ctx.setitem(stream, "profile", label)
            with pytest.raises(ValueError, match="包时长"):
                _packet_clock(parts)
    for index, key, value in (
        (2, "duration", int(ticks) - 2),
        (2, "data_hash", ""),
        (2, "flags", "C"),
        (6, "data_hash", "5"),
    ):
        with monkeypatch.context() as ctx:
            ctx.setitem(packets[index], key, value)
            with pytest.raises(ValueError, match="真实音轨"):
                _packet_clock(parts)
    # 2048 样本分支不允许单次重叠，也不接受多次重叠、混合方向或超过六处前跳。
    for shifts in ((-900,), (-900, -900), (900, -900), (900,) * 7):
        for i, p in enumerate(packets):
            p["pts"] = frames[i]["pts"] = round(i * ticks) + sum(shifts[:i])
        with pytest.raises(ValueError, match="缺口"):
            _packet_clock(parts)
    # 段内小偏移相加超限，以及两段反向偏移互相抵消，均不能通过。
    for second_step, error in ((100, "累计时间偏差"), (-100, "两侧与样本时钟")):
        for i, p in enumerate(packets):
            drift = min(i, 8) * 100 + max(i - 9, 0) * second_step
            p["pts"] = frames[i]["pts"] = round(i * ticks) + drift + (i >= 9) * 9000
        with pytest.raises(ValueError, match=error):
            _packet_clock(parts)


@pytest.mark.parametrize(
    ("batch", "count", "index", "jump", "samples", "cut", "end_ms"),
    [
        (0, 482, 372, 9390, 329045, 253952, 20670),
        (2, 43, 33, 15975, 29355, 22528, 2013),
        (16, 693, 485, 27705, 473088, 331088, 29876),
    ],
)
def test_he_aac_frozen_cuts_and_sealed_input(
    tmp_path: Path,
    batch: int,
    count: int,
    index: int,
    jump: int,
    samples: int,
    cut: int,
    end_ms: int,
) -> None:
    from finintel.live_media import seal_audio
    from finintel.recording.audio import AudioSegment as DecodedAudio
    from finintel.recording.dispatch import _packet_clock, _split_at_jumps
    from finintel.recording.speech import VERSION

    # 仅用本场三批的计数和时钟参数合成输入，不读媒体、不访问数据库。
    stream = {
        "time_base": "1/90000",
        "codec_name": "aac",
        "profile": "HE-AAC",
        "sample_rate": "48000",
    }
    packets = [
        {"pts": i * 3840 + (i >= index) * jump, "duration": 3840, "data_hash": str(i)}
        for i in range(count)
    ]
    frames = [{"pts": p["pts"], "nb_samples": 2048} for p in packets]

    def result(**data: object) -> subprocess.CompletedProcess[bytes]:
        body = json.dumps({"streams": [stream], **data}).encode()
        return subprocess.CompletedProcess([], 0, body, b"")

    with patch("subprocess.run", side_effect=[result(packets=packets), result(frames=frames)]):
        clock = _packet_clock((b"fixture",))
    assert clock.evidence() == {"packet_jump": str(Fraction(jump, 90000)), "packet_index": index}
    assert abs(clock.pcm_span * 16000 - samples) < 1
    pcm = b"\x03\x01" * samples
    audio = DecodedAudio(uuid4(), 0, 0, samples, bytes(44) + pcm)
    cuts, chunks = _split_at_jumps(audio, clock.jumps, [0, cut, samples])
    assert chunks[0].end_ms == cut // 16
    assert chunks[1].start_ms == cut // 16 + round(Fraction(jump, 90))
    assert chunks[1].end_ms == end_ms
    assert b"".join(c.wav[44:] for c in chunks) == pcm
    # 第 16 批按原取整规则比历史空档多 1 ms，不能为回填而移动切点。
    if batch == 16:
        assert end_ms == 421601 - 391726 + 1
    with pytest.raises(ValueError, match="历史切点"):
        _split_at_jumps(audio, clock.jumps, [0, cut - 16, samples])

    # 执行 seal_audio 既有证据复核分支。仅模拟存储边界，仍使用真实 WAV 校验。
    database = MagicMock()
    db = database.session.return_value.__aenter__.return_value
    db.get = AsyncMock(return_value=SimpleNamespace(content_id=uuid4()))
    db.begin = MagicMock()
    row = MagicMock()
    db.execute = AsyncMock(return_value=row)
    run = SimpleNamespace(id=audio.run_id, session_id=uuid4(), state="INTERRUPTED")
    with (
        patch("finintel.live_media.recording_is_retired", return_value=False),
        patch("finintel.live_media.lock_retained_run", return_value=run),
        patch("finintel.live_media._persist"),
    ):
        for pos, piece in enumerate(chunks):
            verified = AudioSegment.from_wav(
                piece.wav,
                run_id=piece.run_id,
                seq=piece.seq,
                start_ms=piece.start_ms,
                sample_count=piece.sample_count,
            )
            plan = {
                "version": VERSION,
                "batch": batch,
                "index": pos,
                "points": cuts,
                **clock.evidence(),
            }
            packet_end = clock.end if pos else None
            source = {"speech": plan, **({"audio_packet_end": str(packet_end)} if pos else {})}
            artifact = SimpleNamespace(id=uuid4(), released_at=None)
            row.one_or_none.return_value = (
                SimpleNamespace(
                    start_ms=verified.start_ms, end_ms=verified.end_ms, source_pts=source
                ),
                artifact,
                SimpleNamespace(sha256=verified.sha256, state="ready"),
            )
            reused = asyncio.run(
                seal_audio(database, tmp_path, piece, packet_end=packet_end, speech_plan=plan)
            )
            assert reused == artifact.id
            with pytest.raises(ValueError, match="切分计划冲突"):
                asyncio.run(
                    seal_audio(database, tmp_path, piece, speech_plan={**plan, "points": [0, cut]})
                )
            if pos:
                with pytest.raises(ValueError, match="包终点冲突"):
                    asyncio.run(
                        seal_audio(
                            database, tmp_path, piece, packet_end=clock.end + 1, speech_plan=plan
                        )
                    )
    db.add.assert_not_called()
