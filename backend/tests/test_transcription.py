import asyncio
import io
import wave
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest

from finintel.ai.models import ASRRequest, ProviderCapability
from finintel.ai.providers import FakeProvider, ProviderRegistration, ProviderRegistry
from finintel.transcription import AudioSegment, Transcript

AT = datetime(2026, 12, 17, tzinfo=UTC)


def wav(samples: int, rate: int = 16000, channels: int = 1, width: int = 2) -> bytes:
    output = io.BytesIO()
    with wave.open(output, "wb") as writer:
        writer.setparams((channels, width, rate, samples, "NONE", ""))
        writer.writeframes(bytes(samples * width * channels))
    return output.getvalue()


def segment(count: int = 17) -> AudioSegment:
    return AudioSegment.from_wav(
        wav(count), run_id=uuid4(), seq=0, start_ms=350, sample_count=count
    )


@pytest.mark.parametrize(
    "data",
    [
        wav(17, 8000),
        wav(17)[:34] + bytes([12]) + wav(17)[35:],
        wav(17, channels=2),
        wav(17, width=1),
        wav(16),
        wav(17)[:-1],
        b"not wav!",
    ],
)
def test_invalid_audio(data: bytes) -> None:
    with pytest.raises(ValueError, match=r"WAV|PCM"):
        AudioSegment.from_wav(data, run_id=uuid4(), seq=0, start_ms=0, sample_count=17)


def test_audio_identity_and_registry() -> None:
    audio = segment(480000)
    assert audio.end_ms == 30350
    assert segment().end_ms == 352

    def request(value: AudioSegment, provider: str = "fake-v1", generation: int = 0) -> ASRRequest:
        return value.request(
            audio_ref="artifact:1",
            preprocessing_version="pcm16-v1",
            provider_config_hash=provider,
            generation=generation,
            timeout_seconds=5,
        )

    first = request(audio)
    assert first == request(audio)
    assert (
        len(
            {
                first.request_key,
                request(audio, "v2").request_key,
                request(audio, generation=1).request_key,
                request(replace(audio, sha256="a" * 64)).request_key,
            }
        )
        == 4
    )
    provider = FakeProvider()
    routes = ProviderRegistry()
    routes.register(
        ProviderRegistration(ProviderCapability.ASR, "fake", "fake-v1", "v1", provider),
        default=True,
    )
    estimate = provider.estimate_asr(first)
    assert estimate.simulated
    response = asyncio.run(routes.transcribe(first))
    assert response.actual_cost == estimate.amount
    assert response.duration_seconds == Decimal(30)
    tail = asyncio.run(routes.transcribe(request(segment())))
    assert tail.duration_seconds == Decimal(17) / 16000
    assert tail.usage.audio_seconds == tail.duration_seconds
    assert response.simulated
    assert response.provider_request_id
    transcript = Transcript()
    transcript.register(audio, at=AT)
    transcript.recognize(audio, text=response.text, request_id=response.provider_request_id, at=AT)
    assert transcript.snapshot(at=AT).rows[0].text == response.text


def test_out_of_order_gap_and_late_result() -> None:
    first = segment()
    second = replace(first, seq=1, start_ms=first.end_ms)
    third = replace(first, run_id=uuid4(), start_ms=15000)
    transcript = Transcript()
    for item in (first, second, third):
        transcript.register(item, at=AT)
    transcript.register(first, at=AT + timedelta(seconds=60))
    transcript.recognize(third, text="尾片", request_id="3", at=AT)
    transcript.recognize(first, text="", request_id="1", at=AT)
    before = transcript.snapshot(at=AT + timedelta(seconds=89))
    assert before.watermark == before.ready_count == 1
    assert [row.text for row in before.rows] == ["", None, "尾片"]
    cutoff = AT + timedelta(seconds=90)
    gaps = transcript.snapshot(at=cutoff)
    assert gaps.gaps == (second,)
    assert gaps.watermark == 1
    assert gaps.ready_count == 3
    transcript.recognize(second, text="迟到", request_id="2", at=cutoff)
    after = transcript.snapshot(at=cutoff)
    assert after.watermark == after.ready_count == 3
    assert not after.gaps
    assert after.rows[1].text == "迟到"
    assert gaps.rows[1].text is None


def test_history_and_manual_protection() -> None:
    t = Transcript()
    audio = segment()
    t.register(audio, at=AT)
    t.recognize(audio, text="原文", request_id="1", at=AT)

    def auto(version: int) -> None:
        t.correct(
            audio,
            expected_version=version,
            text="自动稿",
            reason="术语",
            source="model",
            model="fake",
            prompt_version="v1",
            at=AT,
        )

    auto(1)
    t.correct(audio, expected_version=2, text="人工稿", reason="听写", source="manual", at=AT)
    t.recognize(audio, text="原文", request_id="1", at=AT)
    with pytest.raises(ValueError, match=r"不可覆盖"):
        t.recognize(audio, text="不同", request_id="1", at=AT)
    with pytest.raises(ValueError, match=r"版本"):
        auto(2)
    with pytest.raises(ValueError, match=r"人工"):
        auto(3)
    row = t.snapshot(at=AT).rows[0]
    assert [revision.text for revision in row.history] == ["原文", "自动稿", "人工稿"]
    assert row.precision == "SEGMENT"


def test_reject_invalid_registration() -> None:
    t = Transcript()
    audio = segment()
    with pytest.raises(ValueError, match=r"时区"):
        t.register(audio, at=AT.replace(tzinfo=None))
    t.register(audio, at=AT)
    for invalid in [
        replace(audio, sha256="0" * 64),
        replace(audio, seq=1),
        replace(audio, seq=2, start_ms=400),
    ]:
        with pytest.raises(ValueError, match=r"输入已变化|时间重叠|不连续"):
            t.register(invalid, at=AT)
    t.register(replace(audio, run_id=uuid4(), start_ms=400), at=AT)
    with pytest.raises(ValueError, match=r"重新打开"):
        t.register(replace(audio, seq=1, start_ms=500), at=AT)
