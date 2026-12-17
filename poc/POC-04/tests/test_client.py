from __future__ import annotations

import asyncio
import base64
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, cast

import httpx
import pytest
from finintel_poc04.audio import write_silent_pcm_wav
from finintel_poc04.client import DeepSeekClient
from finintel_poc04.models import (
    BillingState,
    ProviderError,
    ProviderErrorKind,
    SideEffectState,
)
from pydantic import SecretStr

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAusB9Y9ZQmcAAAAASUVORK5CYII="
)


async def _with_client(
    handler: Callable[[httpx.Request], httpx.Response],
    operation: Callable[[DeepSeekClient], Any],
) -> Any:
    async with DeepSeekClient(
        SecretStr("test-key"),
        transport=httpx.MockTransport(handler),
    ) as client:
        return await operation(client)


def test_asr_upload_contract(tmp_path: Path) -> None:
    audio = write_silent_pcm_wav(tmp_path / "finance.wav").path
    captured: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        captured.append(request)
        return httpx.Response(
            200,
            json={"request_id": "asr-1", "text": "测试转写", "duration_ms": 30_000},
        )

    result = asyncio.run(_with_client(handler, lambda client: client.transcribe_wav(audio)))

    assert result.text == "测试转写"
    assert result.duration_ms == 30_000
    assert captured[0].url.path == "/v1/tools/asr"
    assert b'name="file"' in captured[0].content
    assert b'filename="finance.wav"' in captured[0].content
    assert captured[0].headers["Authorization"] == "Bearer test-key"


def test_ocr_marks_incomplete_pages(tmp_path: Path) -> None:
    image = tmp_path / "page.png"
    image.write_bytes(PNG_BYTES)

    def handler(request: httpx.Request) -> httpx.Response:
        assert b'name="purpose"' in request.content
        assert b"text_recognition" in request.content
        return httpx.Response(
            200,
            json={
                "id": "ocr-1",
                "purpose": "text_recognition",
                "page_count": 2,
                "pages": [
                    {"index": 0, "text": "完整", "finish_reason": "stop"},
                    {"index": 1, "text": "截断", "finish_reason": "length"},
                ],
                "usage": {"input_tokens": 10, "output_tokens": 2, "total_tokens": 12},
            },
        )

    result = asyncio.run(_with_client(handler, lambda client: client.recognize_document(image)))

    assert result.page_count == 2
    assert result.incomplete_pages == (1,)


def test_vision_uses_data_url_and_chat_format(tmp_path: Path) -> None:
    image = tmp_path / "chart.png"
    image.write_bytes(PNG_BYTES)

    def handler(request: httpx.Request) -> httpx.Response:
        body = cast(dict[str, Any], json.loads(request.content))
        content = body["messages"][0]["content"]
        assert content[1]["type"] == "image_url"
        assert content[1]["image_url"]["url"].startswith("data:image/png;base64,")
        return httpx.Response(
            200,
            json={
                "id": "vision-1",
                "model": "deepseek-flash-mock",
                "choices": [
                    {
                        "message": {"content": "收入上升，单位未显示。"},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {
                    "prompt_tokens": 200,
                    "completion_tokens": 20,
                    "total_tokens": 220,
                },
            },
        )

    result = asyncio.run(
        _with_client(
            handler,
            lambda client: client.analyze_image(image, prompt="读取图表"),
        )
    )

    assert result.text == "收入上升，单位未显示。"
    assert result.usage.total_tokens == 220


async def _structured(
    *,
    content: str,
    finish_reason: str = "stop",
) -> dict[str, Any]:
    def handler(request: httpx.Request) -> httpx.Response:
        body = cast(dict[str, Any], json.loads(request.content))
        assert body["response_format"] == {"type": "json_object"}
        assert "json" in body["messages"][0]["content"].lower()
        return httpx.Response(
            200,
            json={
                "id": "structured-1",
                "model": "deepseek-flash-mock",
                "choices": [
                    {
                        "message": {"content": content},
                        "finish_reason": finish_reason,
                    }
                ],
                "usage": {
                    "prompt_tokens": 100,
                    "completion_tokens": 20,
                    "total_tokens": 120,
                },
            },
        )

    result = await _with_client(
        handler,
        lambda client: client.structured_json(
            system_prompt="Return JSON.",
            user_content="收入增长12.5%。",
            schema={
                "type": "object",
                "additionalProperties": False,
                "required": ["headline", "numbers"],
                "properties": {
                    "headline": {"type": "string"},
                    "numbers": {"type": "array", "items": {"type": "string"}},
                },
            },
        ),
    )
    return cast(dict[str, Any], result.model_dump())


def test_structured_json_is_validated_by_host_schema() -> None:
    result = asyncio.run(
        _structured(
            content='{"headline":"收入增长","numbers":["12.5%"]}',
        )
    )
    assert result["value"]["headline"] == "收入增长"


@pytest.mark.parametrize(
    ("content", "finish_reason", "message"),
    [
        ("", "stop", "empty"),
        ("   ", "stop", "empty"),
        ('{"headline":"x"}', "length", "truncated"),
        ("not-json", "stop", "not valid JSON"),
        ('{"headline":"x","numbers":"bad"}', "stop", "JSON Schema validation"),
    ],
)
def test_structured_json_fails_closed(
    content: str,
    finish_reason: str,
    message: str,
) -> None:
    with pytest.raises(ProviderError, match=message) as captured:
        asyncio.run(_structured(content=content, finish_reason=finish_reason))

    assert captured.value.kind == ProviderErrorKind.INVALID_STRUCTURED_OUTPUT
    assert captured.value.side_effect_state == SideEffectState.SENT_RESULT_KNOWN
    assert captured.value.billing_state == BillingState.UNKNOWN_AMOUNT


def test_429_preserves_retry_after_without_automatic_retry(tmp_path: Path) -> None:
    calls = 0
    image = tmp_path / "page.png"
    image.write_bytes(PNG_BYTES)

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(
            429,
            headers={"Retry-After": "7"},
            json={"error": {"message": "too many requests", "code": "rate_limit"}},
        )

    with pytest.raises(ProviderError) as captured:
        asyncio.run(_with_client(handler, lambda client: client.recognize_document(image)))

    assert calls == 1
    assert captured.value.kind == ProviderErrorKind.RATE_LIMITED
    assert captured.value.retry_after_seconds == 7
    assert captured.value.billing_state == BillingState.KNOWN_ZERO


def test_transport_error_after_send_is_marked_unknown(tmp_path: Path) -> None:
    audio = write_silent_pcm_wav(tmp_path / "finance.wav").path

    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("lost response", request=request)

    with pytest.raises(ProviderError) as captured:
        asyncio.run(_with_client(handler, lambda client: client.transcribe_wav(audio)))

    assert captured.value.side_effect_state == SideEffectState.SENT_RESULT_UNKNOWN
    assert captured.value.billing_state == BillingState.UNKNOWN_AMOUNT
    assert captured.value.retryable


@pytest.mark.parametrize("delay", [None, "7"])
def test_asr_429_keeps_audio_and_does_not_resend(tmp_path: Path, delay: str | None) -> None:
    audio = write_silent_pcm_wav(tmp_path / "pending.wav").path
    original = audio.read_bytes()
    calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        assert request.url.path == "/v1/tools/asr"
        return httpx.Response(
            429,
            headers={"Retry-After": delay} if delay else {},
            json={"error": {"message": "too many requests", "code": "rate_limit"}},
        )

    with pytest.raises(ProviderError) as captured:
        asyncio.run(_with_client(handler, lambda client: client.transcribe_wav(audio)))

    assert calls == 1
    assert captured.value.kind == ProviderErrorKind.RATE_LIMITED
    assert captured.value.status_code == 429
    assert captured.value.retry_after_seconds == (7 if delay else None)
    assert audio.read_bytes() == original
