"""不调用真实供应商的候选校对、预处理及付费适配器契约回归。"""

import asyncio
import hashlib
import io
import json
import math
import struct
import wave
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr

from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider, _normalize_candidate
from finintel.ai.deepseek_pricing import ChatTokenTariff
from finintel.ai.errors import FailureStage, ProviderCallError
from finintel.ai.models import ChatMessage, ChatRequest
from finintel.ai.prompts import PromptCompiler
from finintel.config.models import CorrectionPilot
from finintel.db.models import DocumentVersion, TranscriptSegment
from finintel.transcription.audio import AudioSegment
from finintel.transcription.candidates import Term, apply_proposals, relevant_terms
from finintel.transcription.quality import enhance_pcm16, measure_pcm16
from finintel.transcription.real_correction import RealCorrection, build_envelope
from test_ai_prompts import resources, snapshot


def _wav(amplitude: int) -> bytes:
    stream = io.BytesIO()
    samples = [round(amplitude * math.sin(i * 0.2)) for i in range(16000)]
    with wave.open(stream, "wb") as target:
        target.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        target.writeframes(struct.pack(f"<{len(samples)}h", *samples))
    return stream.getvalue()


def test_gain_keeps_audio_length_and_bounds() -> None:
    raw = _wav(1100)
    boosted, quality = enhance_pcm16(raw)
    assert raw != boosted
    assert raw[:44] == boosted[:44]
    assert len(raw) == len(boosted)
    assert 0 < quality.gain_db <= 12.001
    assert max(abs(value) for (value,) in struct.iter_unpack("<h", boosted[44:])) <= 29204
    loud = _wav(32700)
    assert enhance_pcm16(loud)[0] == loud
    silent = _wav(0)
    assert enhance_pcm16(silent)[0] == silent
    measured = measure_pcm16(raw)
    assert measured.gain_db == 0
    assert measured.rms_dbfs is not None
    assert measured.rms_dbfs >= -60
    assert measured.request_sha256 == hashlib.sha256(raw).hexdigest()


@pytest.mark.parametrize(("level", "changed"), [(1100, True), (32700, False), (0, False)])
def test_empty_pcm16_response_records_signal_level_without_enhancing(
    tmp_path: Path, level: int, changed: bool
) -> None:
    raw = _wav(level)
    audio = AudioSegment.from_wav(raw, run_id=uuid4(), seq=0, start_ms=0, sample_count=16000)
    path = tmp_path / "audio" / audio.sha256[:2] / f"{audio.sha256}.wav"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    request = audio.request(
        audio_ref="artifact:fixture",
        preprocessing_version="pcm16-v1",
        provider_config_hash="fixture",
        generation=0,
        timeout_seconds=10,
    )

    async def run() -> None:
        def respond(call: httpx.Request) -> httpx.Response:
            assert raw in call.read()
            return httpx.Response(
                200, json={"request_id": "empty-fixture", "text": "", "duration_ms": 1000}
            )

        provider = DeepSeekASRProvider(
            tmp_path,
            SecretStr("fixture"),
            rate_per_hour=Decimal("0.78"),
            price_version="fixture",
            transport=httpx.MockTransport(respond),
        )
        try:
            result = await provider.transcribe(request)
            assert result.text == ""
            assert result.audio_quality is not None
            assert result.audio_quality["gain_db"] == 0
            assert result.audio_quality["request_sha256"] == audio.sha256
            assert result.audio_quality["gain_changes_pcm"] is changed
            if level:
                assert result.audio_quality["rms_dbfs"] >= -60
            assert path.read_bytes() == raw
        finally:
            await provider.close()

    asyncio.run(run())


def test_asr_gain_sends_only_derived_wave(tmp_path: Path) -> None:
    raw = _wav(1100)
    enhanced, quality = enhance_pcm16(raw)
    audio = AudioSegment.from_wav(raw, run_id=uuid4(), seq=0, start_ms=0, sample_count=16000)
    path = tmp_path / "audio" / audio.sha256[:2] / f"{audio.sha256}.wav"
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    request = audio.request(
        audio_ref="artifact:fixture",
        preprocessing_version="gain-v1",
        provider_config_hash="fixture",
        generation=0,
        timeout_seconds=10,
    )

    async def run() -> None:
        def respond(call: httpx.Request) -> httpx.Response:
            assert enhanced in call.read()
            assert raw not in call.read()
            return httpx.Response(
                200, json={"request_id": "gain-fixture", "text": "增强样本", "duration_ms": 1000}
            )

        provider = DeepSeekASRProvider(
            tmp_path,
            SecretStr("fixture"),
            rate_per_hour=Decimal("0.78"),
            price_version="fixture",
            preprocessing="gain-v1",
            transport=httpx.MockTransport(respond),
        )
        try:
            result = await provider.transcribe(request)
            assert result.duration_seconds == 1
            assert result.audio_quality is not None
            assert result.audio_quality["request_sha256"] == quality.request_sha256
            assert path.read_bytes() == raw
        finally:
            await provider.close()

    asyncio.run(run())


def proposal(original: str, replacement: str, *, uncertain: bool = False) -> dict[str, object]:
    return {
        "original": original,
        "replacement": replacement,
        "reason": "测试候选",
        "uncertain": uncertain,
    }


def test_candidates_only_apply_unique_approved_terms() -> None:
    raw = "融资容券3%和费成半导体指数"
    terms = (
        Term(term="融资融券", approved_aliases=("融资容券",)),
        Term(term="费城半导体指数", cues=("半导体",)),
    )
    selected, _, approved = relevant_terms(raw, {}, terms, ())
    assert selected[0].term == "融资融券"
    output = {
        "segment_ref": "s1",
        "proposals": [
            proposal("融资容券", "融资融券"),
            proposal("费成半导体指数", "费城半导体指数"),
            proposal("3%", "8%"),
        ],
    }
    result = apply_proposals("s1", raw, output, {**approved, "3%": "8%"}, {})
    assert result["corrected_text"] == "融资融券3%和费成半导体指数"
    assert len(result["edits"]) == 1
    assert len(result["uncertain_terms"]) == 2
    assert apply_proposals("s1", raw, output, {}, {})["corrected_text"] == raw


def test_candidates_reject_ambiguity_conflicting_alias_and_cross_boundary_duplicate() -> None:
    terms = (
        Term(term="铠侠", approved_aliases=("凯侠",)),
        Term(term="恺侠", approved_aliases=("凯侠",)),
    )
    assert relevant_terms("凯侠", {}, terms[:1], terms[1:])[2] == {}
    output = {"segment_ref": "s", "proposals": [proposal("凯侠", "铠侠")]}
    assert apply_proposals("s", "凯侠凯侠", output, {"凯侠": "铠侠"}, {})["edits"] == []
    assert (
        apply_proposals("s", "凯侠", output, {"凯侠": "铠侠"}, {"previous": "我们关注铠侠"})[
            "edits"
        ]
        == []
    )


def test_approved_full_name_alias_preserves_numeric_and_direction() -> None:
    output = {
        "segment_ref": "s",
        "proposals": [
            proposal("宁德时带", "宁德时代"),
            proposal("上涨", "下跌"),
            proposal("3%", "5%"),
            proposal("元", "股"),
        ],
    }
    approved = {"宁德时带": "宁德时代", "上涨": "下跌", "3%": "5%", "元": "股"}
    result = apply_proposals("s", "宁德时带上涨3%元", output, approved, {})
    assert result["corrected_text"] == "宁德时代上涨3%元"
    assert len(result["edits"]) == 1


def test_product_correction_envelope_compiles_with_context_and_glossary() -> None:
    segment = TranscriptSegment(id=uuid4(), part_no=1, start_ms=0, end_ms=30000)
    raw = DocumentVersion(id=uuid4(), body="现在关注融资容券。")
    spec = RealCorrection(
        session_id=uuid4(),
        content_id=uuid4(),
        segment_id=segment.id,
        raw_version_id=raw.id,
        anchor_id=uuid4(),
        seed_hash="fixture",
    )
    term = Term(term="融资融券", approved_aliases=("融资容券",))
    envelope = build_envelope(segment, raw, spec, {"previous": "杠杆交易"}, (term,), (term,))
    compiled = PromptCompiler(resources()).compile(snapshot("PT-025"), envelope)
    assert "融资容券。" in compiled.messages[-1].content
    assert "杠杆交易" in compiled.messages[-1].content
    assert "融资融券" in compiled.messages[-1].content
    assert "融资容券。" not in compiled.messages[0].content


def test_candidate_response_shape_normalization_preserves_real_values() -> None:
    schema = resources().schema("schemas/ai/transcript-term-proposals.schema.json")
    raw = '{"segment_ref":"test","proposals":[]}'
    normalized, shape = _normalize_candidate(raw, schema)
    assert shape == "wrapped_candidate"
    assert json.loads(normalized) == {"decision": "final", "output": json.loads(raw)}
    duplicate = '{"segment_ref":"a","segment_ref":"b","proposals":[]}'
    assert _normalize_candidate(duplicate, schema) == (duplicate, "invalid_json")
    extra = '{"segment_ref":"test","proposals":[],"corrected_text":"extra"}'
    assert _normalize_candidate(extra, schema) == (extra, "invalid_shape")
    assert _normalize_candidate(normalized, schema) == (normalized, "decision")


def _pilot() -> CorrectionPilot:
    return CorrectionPilot(
        session_id=uuid4(),
        limit_cny="2",
        max_calls=10,
        price_version="fixture",
        input_per_million="2",
        output_per_million="8",
    )


def _chat_request() -> ChatRequest:
    return ChatRequest(
        request_key="fixture-1",
        model_id="deepseek-flash",
        messages=(ChatMessage(role="system", content="请返回 JSON。"),),
        response_schema={},
        max_output_tokens=1600,
        timeout_seconds=10,
    )


@pytest.mark.parametrize(
    ("model", "thinking"), [("deepseek-flash", False), ("deepseek-v4-pro", True)]
)
def test_real_chat_contract_and_cost(model: str, thinking: bool) -> None:
    async def run() -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            assert str(request.url) == "https://api.deepseek.com/chat/completions"
            body = json.loads(request.content)
            assert body["model"] == model
            assert body["thinking"] == {"type": "enabled" if thinking else "disabled"}
            assert body["response_format"] == {"type": "json_object"}
            assert "tools" not in body
            return httpx.Response(
                200,
                json={
                    "id": "fixture",
                    "model": model,
                    "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 2},
                },
            )

        provider = DeepSeekCorrectionProvider(
            SecretStr("test-key"), _pilot(), model_id=model, transport=httpx.MockTransport(respond)
        )
        try:
            request = _chat_request().model_copy(update={"model_id": model, "thinking": thinking})
            result = await provider.complete(request)
            assert result.actual_cost == Decimal("0.00003600")
            assert result.actual_cost < provider.estimate_chat(request).amount
            assert result.provider_request_id == "fixture"
            assert not result.simulated
            assert result.cost_quality == "estimated"
        finally:
            await provider.close()

    asyncio.run(run())


def _timed_tariff() -> ChatTokenTariff:
    return ChatTokenTariff.model_validate(
        {
            "effective_from": "2026-01-01T00:00:00+08:00",
            "peak_windows": [
                {"start": "09:00", "end": "12:00"},
                {"start": "14:00", "end": "18:00"},
            ],
            "public_holidays": [],
            "peak": {
                "cache_hit_input_per_million": "0.04",
                "cache_miss_input_per_million": "2",
                "output_per_million": "8",
            },
            "off_peak": {
                "cache_hit_input_per_million": "0.02",
                "cache_miss_input_per_million": "1",
                "output_per_million": "4",
            },
        }
    )


@pytest.mark.parametrize(
    ("sent_at", "received_at", "amount", "band"),
    [
        (
            datetime(2026, 12, 21, 2, 0, tzinfo=UTC),
            datetime(2026, 12, 21, 2, 0, 1, tzinfo=UTC),
            Decimal("0.00231000"),
            "peak",
        ),
        (
            datetime(2026, 12, 21, 5, 0, tzinfo=UTC),
            datetime(2026, 12, 21, 5, 0, 1, tzinfo=UTC),
            Decimal("0.00115500"),
            "off_peak",
        ),
    ],
)
def test_timed_chat_reply_uses_cache_and_reported_band(
    sent_at: datetime, received_at: datetime, amount: Decimal, band: str
) -> None:
    async def run() -> None:
        def respond(request: httpx.Request) -> httpx.Response:
            assert json.loads(request.content)["model"] == "deepseek-flash"
            return httpx.Response(
                200,
                json={
                    "id": "timed-fixture",
                    "model": "deepseek-flash",
                    "choices": [{"message": {"content": "{}"}, "finish_reason": "stop"}],
                    "usage": {
                        "prompt_tokens": 1000,
                        "completion_tokens": 100,
                        "prompt_cache_hit_tokens": 250,
                        "prompt_cache_miss_tokens": 750,
                    },
                },
            )

        moments = iter((sent_at, received_at))
        provider = DeepSeekCorrectionProvider(
            SecretStr("test-key"),
            _pilot(),
            transport=httpx.MockTransport(respond),
            tariff=_timed_tariff(),
            clock=lambda: next(moments),
        )
        try:
            result = await provider.complete(_chat_request())
            assert result.actual_cost == amount
            assert result.cost_quality == "reported"
            assert result.usage.cache_hit_input_tokens == 250
            assert result.usage.cache_miss_input_tokens == 750
            assert result.pricing_snapshot["time_band"] == band
            assert result.pricing_snapshot["cache_basis"] == "reported"
            assert result.pricing_snapshot["policy"] == "enclosing_band_with_cache_v1"
            assert result.pricing_snapshot["sent_at"] == sent_at.isoformat()
            assert result.pricing_snapshot["received_at"] == received_at.isoformat()
            assert result.pricing_snapshot["tariff"] == _timed_tariff().model_dump(mode="json")
        finally:
            await provider.close()

    asyncio.run(run())


def test_unknown_chat_response_is_not_retried() -> None:
    async def run() -> None:
        calls = []

        def respond(request: httpx.Request) -> httpx.Response:
            calls.append(request.url)
            return httpx.Response(503)

        provider = DeepSeekCorrectionProvider(
            SecretStr("test-key"), _pilot(), transport=httpx.MockTransport(respond)
        )
        try:
            with pytest.raises(ProviderCallError) as failed:
                await provider.complete(_chat_request())
            assert failed.value.stage == FailureStage.AFTER_SEND
            assert failed.value.cost_unknown
            assert len(calls) == 1
        finally:
            await provider.close()

    asyncio.run(run())
