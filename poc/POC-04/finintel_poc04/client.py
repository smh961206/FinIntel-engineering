"""Async DeepSeek HTTP adapter with explicit failure and billing semantics."""

from __future__ import annotations

import asyncio
import base64
import json
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic import ValidationError as PydanticError

from finintel_poc04.audio import inspect_pcm_wav
from finintel_poc04.models import (
    AsrResult,
    BillingState,
    OcrPage,
    OcrResult,
    OcrUsage,
    ProviderError,
    ProviderErrorKind,
    SideEffectState,
    StructuredResult,
    VisionResult,
)

DEFAULT_BASE_URL = "https://api.deepseek.com"
SUPPORTED_IMAGE_MAGIC = (
    (b"\xff\xd8\xff", "image/jpeg", ".jpg"),
    (b"\x89PNG\r\n\x1a\n", "image/png", ".png"),
    (b"GIF87a", "image/gif", ".gif"),
    (b"GIF89a", "image/gif", ".gif"),
)


class _ResponseModel(BaseModel):
    model_config = ConfigDict(extra="ignore")


class _AsrResponse(_ResponseModel):
    request_id: str = Field(min_length=1)
    text: str
    duration_ms: int = Field(gt=0)


class _OcrPageResponse(_ResponseModel):
    index: int = Field(ge=0)
    text: str
    finish_reason: str = Field(min_length=1)


class _OcrUsageResponse(_ResponseModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class _OcrResponse(_ResponseModel):
    id: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    page_count: int = Field(ge=0)
    pages: list[_OcrPageResponse]
    usage: _OcrUsageResponse


class _ChatMessage(_ResponseModel):
    content: str | list[Any] | None = None
    reasoning_content: str | None = None


class _ChatChoice(_ResponseModel):
    message: _ChatMessage
    finish_reason: str | None = None


class _ChatUsage(_ResponseModel):
    prompt_tokens: int = Field(default=0, ge=0)
    completion_tokens: int = Field(default=0, ge=0)
    total_tokens: int = Field(default=0, ge=0)


class _ChatResponse(_ResponseModel):
    id: str = Field(min_length=1)
    model: str = ""
    choices: list[_ChatChoice] = Field(min_length=1)
    usage: _ChatUsage = Field(default_factory=_ChatUsage)


class DeepSeekClient:
    """No automatic retry and no silent model fallback.

    Callers reserve budget before invoking a method, settle known usage after it
    succeeds, and reconcile any error marked ``SENT_RESULT_UNKNOWN`` before retry.
    """

    def __init__(
        self,
        api_key: SecretStr,
        *,
        base_url: str = DEFAULT_BASE_URL,
        model: str = "deepseek-flash",
        transport: httpx.AsyncBaseTransport | None = None,
        timeout_seconds: float = 60,
    ) -> None:
        parsed = httpx.URL(base_url)
        if parsed.scheme != "https":
            raise ValueError("DeepSeek base URL must use HTTPS")
        if not parsed.host:
            raise ValueError("DeepSeek base URL must include a host")
        if not api_key.get_secret_value():
            raise ValueError("DeepSeek API key cannot be empty")
        self._base_url = str(parsed).rstrip("/")
        self._model = model
        self._client = httpx.AsyncClient(
            base_url=self._base_url,
            headers={"Authorization": f"Bearer {api_key.get_secret_value()}"},
            timeout=httpx.Timeout(timeout_seconds),
            transport=transport,
        )

    async def __aenter__(self) -> DeepSeekClient:
        return self

    async def __aexit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: Any,
    ) -> None:
        await self.close()

    async def close(self) -> None:
        await self._client.aclose()

    async def transcribe_wav(self, path: Path) -> AsrResult:
        inspection = inspect_pcm_wav(path)
        file_bytes = await asyncio.to_thread(path.read_bytes)
        started = time.perf_counter()
        try:
            response = await self._client.post(
                "/v1/tools/asr",
                files={"file": (path.name, file_bytes, "audio/wav")},
                timeout=httpx.Timeout(660),
            )
        except httpx.HTTPError as error:
            raise _transport_error(error) from error
        payload = _decode_json(response)
        _raise_for_status(response, payload)
        try:
            parsed = _AsrResponse.model_validate(payload)
        except PydanticError as error:
            raise _invalid_response("ASR response does not match its contract") from error
        return AsrResult(
            request_id=parsed.request_id,
            text=parsed.text,
            duration_ms=parsed.duration_ms,
            source_sha256=inspection.sha256,
            elapsed_ms=round((time.perf_counter() - started) * 1000),
        )

    async def recognize_document(
        self,
        path: Path,
        *,
        purpose: str = "text_recognition",
    ) -> OcrResult:
        if purpose not in {"text_recognition", "rich_layout_recognition"}:
            raise ValueError("unsupported OCR purpose")
        file_size = await asyncio.to_thread(lambda: path.stat().st_size)
        if file_size > 100 * 1024 * 1024:
            raise ValueError("OCR file exceeds 100 MiB")
        file_bytes = await asyncio.to_thread(path.read_bytes)
        started = time.perf_counter()
        try:
            response = await self._client.post(
                "/v1/tools/ocr",
                data={"purpose": purpose},
                files={"file": (path.name, file_bytes, "application/octet-stream")},
                timeout=httpx.Timeout(180),
            )
        except httpx.HTTPError as error:
            raise _transport_error(error) from error
        payload = _decode_json(response)
        _raise_for_status(response, payload)
        if "error" in payload:
            raise _provider_error_object(
                response.status_code,
                payload["error"],
                retry_after_seconds=_retry_after(response),
                known_zero=True,
            )
        try:
            parsed = _OcrResponse.model_validate(payload)
            if parsed.page_count != len(parsed.pages):
                raise ValueError("OCR page_count does not equal pages length")
            pages = tuple(
                OcrPage(index=page.index, text=page.text, finish_reason=page.finish_reason)
                for page in parsed.pages
            )
            return OcrResult(
                request_id=parsed.id,
                purpose=parsed.purpose,
                pages=pages,
                elapsed_ms=round((time.perf_counter() - started) * 1000),
            )
        except (PydanticError, ValueError) as error:
            raise _invalid_response("OCR response does not match its contract") from error

    async def analyze_image(
        self,
        path: Path,
        *,
        prompt: str,
        detail: str = "original",
        max_tokens: int = 1200,
    ) -> VisionResult:
        if detail not in {"low", "high", "original", "auto"}:
            raise ValueError("unsupported image detail level")
        if not prompt.strip():
            raise ValueError("vision prompt cannot be empty")
        file_size = await asyncio.to_thread(lambda: path.stat().st_size)
        if file_size > 32 * 1024 * 1024:
            raise ValueError("inline image exceeds 32 MiB")
        file_bytes = await asyncio.to_thread(path.read_bytes)
        _mime, payload = _image_data_url(file_bytes)
        started = time.perf_counter()
        body = {
            "model": self._model,
            "messages": [
                {
                    "role": "user",
                    "content": [
                        {"type": "text", "text": prompt},
                        {
                            "type": "image_url",
                            "image_url": {"url": payload, "detail": detail},
                        },
                    ],
                }
            ],
            "max_tokens": max_tokens,
        }
        response, chat = await self._post_chat(body, timeout_seconds=90)
        content = _plain_content(chat)
        return VisionResult(
            request_id=chat.id,
            model_requested=self._model,
            model_returned=chat.model or self._model,
            text=content,
            elapsed_ms=round((time.perf_counter() - started) * 1000),
            usage=_usage(chat, response.status_code),
        )

    async def structured_json(
        self,
        *,
        system_prompt: str,
        user_content: str,
        schema: Mapping[str, Any],
        max_tokens: int = 1200,
    ) -> StructuredResult:
        if "json" not in system_prompt.lower() and "json" not in user_content.lower():
            raise ValueError("DeepSeek JSON output requires a prompt containing 'json'")
        try:
            Draft202012Validator.check_schema(dict(schema))
        except SchemaError as error:
            raise ValueError("invalid JSON Schema 2020-12") from error
        schema_text = json.dumps(schema, ensure_ascii=False, separators=(",", ":"))
        started = time.perf_counter()
        body = {
            "model": self._model,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        f"{system_prompt}\nReturn only one JSON object matching this "
                        f"JSON Schema: {schema_text}"
                    ),
                },
                {"role": "user", "content": user_content},
            ],
            "response_format": {"type": "json_object"},
            "max_tokens": max_tokens,
        }
        response, chat = await self._post_chat(body, timeout_seconds=90)
        choice = chat.choices[0]
        if choice.finish_reason == "length":
            raise ProviderError(
                ProviderErrorKind.INVALID_STRUCTURED_OUTPUT,
                "structured output was truncated",
                retryable=True,
                side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
                status_code=response.status_code,
            )
        content = _plain_content(chat)
        if not content.strip():
            raise ProviderError(
                ProviderErrorKind.INVALID_STRUCTURED_OUTPUT,
                "structured output is empty",
                retryable=True,
                side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
                status_code=response.status_code,
            )
        try:
            value = json.loads(content)
        except json.JSONDecodeError as error:
            raise ProviderError(
                ProviderErrorKind.INVALID_STRUCTURED_OUTPUT,
                "structured output is not valid JSON",
                retryable=True,
                side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
                status_code=response.status_code,
            ) from error
        if not isinstance(value, dict):
            raise ProviderError(
                ProviderErrorKind.INVALID_STRUCTURED_OUTPUT,
                "structured output root must be an object",
                retryable=True,
                side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
                status_code=response.status_code,
            )
        try:
            Draft202012Validator(dict(schema)).validate(value)
        except ValidationError as error:
            raise ProviderError(
                ProviderErrorKind.INVALID_STRUCTURED_OUTPUT,
                "structured output failed JSON Schema validation",
                retryable=True,
                side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
                status_code=response.status_code,
            ) from error
        return StructuredResult(
            request_id=chat.id,
            model_requested=self._model,
            model_returned=chat.model or self._model,
            value=value,
            finish_reason=choice.finish_reason or "stop",
            elapsed_ms=round((time.perf_counter() - started) * 1000),
            usage=_usage(chat, response.status_code),
        )

    async def _post_chat(
        self,
        body: dict[str, object],
        *,
        timeout_seconds: float,
    ) -> tuple[httpx.Response, _ChatResponse]:
        try:
            response = await self._client.post(
                "/chat/completions",
                json=body,
                timeout=httpx.Timeout(timeout_seconds),
            )
        except httpx.HTTPError as error:
            raise _transport_error(error) from error
        payload = _decode_json(response)
        _raise_for_status(response, payload)
        try:
            chat = _ChatResponse.model_validate(payload)
        except PydanticError as error:
            raise _invalid_response("chat response does not match its contract") from error
        return response, chat


def _decode_json(response: httpx.Response) -> dict[str, Any]:
    try:
        payload = response.json()
    except json.JSONDecodeError as error:
        raise ProviderError(
            ProviderErrorKind.INVALID_RESPONSE,
            "provider returned a non-JSON response",
            retryable=False,
            side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
            status_code=response.status_code,
            billing_state=(
                BillingState.UNKNOWN_AMOUNT if response.is_success else BillingState.KNOWN_ZERO
            ),
        ) from error
    if not isinstance(payload, dict):
        raise ProviderError(
            ProviderErrorKind.INVALID_RESPONSE,
            "provider JSON root is not an object",
            retryable=False,
            side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
            status_code=response.status_code,
            billing_state=(
                BillingState.UNKNOWN_AMOUNT if response.is_success else BillingState.KNOWN_ZERO
            ),
        )
    return payload


def _raise_for_status(response: httpx.Response, payload: Mapping[str, Any]) -> None:
    if 200 <= response.status_code < 300:
        return
    if "error" in payload:
        raise _provider_error_object(
            response.status_code,
            payload["error"],
            retry_after_seconds=_retry_after(response),
        )
    retry_after = _retry_after(response)
    if response.status_code in {408, 429, 503, 504}:
        raise ProviderError(
            ProviderErrorKind.RATE_LIMITED
            if response.status_code == 429
            else ProviderErrorKind.TIMEOUT
            if response.status_code in {408, 504}
            else ProviderErrorKind.SERVICE_UNAVAILABLE,
            f"provider request failed with HTTP {response.status_code}",
            retryable=True,
            side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
            status_code=response.status_code,
            retry_after_seconds=retry_after,
            billing_state=(
                BillingState.KNOWN_ZERO
                if response.status_code == 429
                else BillingState.UNKNOWN_AMOUNT
            ),
        )
    kind = {
        400: ProviderErrorKind.BAD_REQUEST,
        401: ProviderErrorKind.AUTH,
        402: ProviderErrorKind.BUDGET_EXHAUSTED,
        403: ProviderErrorKind.AUTH,
        413: ProviderErrorKind.PAYLOAD_TOO_LARGE,
    }.get(response.status_code, ProviderErrorKind.INVALID_RESPONSE)
    raise ProviderError(
        kind,
        f"provider request failed with HTTP {response.status_code}",
        retryable=False,
        side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
        status_code=response.status_code,
        retry_after_seconds=retry_after,
        billing_state=BillingState.KNOWN_ZERO,
    )


def _provider_error_object(
    status_code: int,
    value: object,
    *,
    retry_after_seconds: float | None = None,
    known_zero: bool = False,
) -> ProviderError:
    message = "provider returned an error object"
    code = ""
    if isinstance(value, Mapping):
        raw_message = value.get("message")
        raw_code = value.get("code")
        if isinstance(raw_message, str):
            message = raw_message
        if isinstance(raw_code, str):
            code = raw_code
    lowered = f"{message} {code}".lower()
    temporary = any(
        token in lowered
        for token in (
            "temporarily unavailable",
            "service is temporarily unavailable",
            "internal server error",
            "please try again later",
        )
    )
    timeout = "timeout" in lowered or status_code == 504
    kind = {
        401: ProviderErrorKind.AUTH,
        402: ProviderErrorKind.BUDGET_EXHAUSTED,
        403: ProviderErrorKind.AUTH,
        408: ProviderErrorKind.TIMEOUT,
        413: ProviderErrorKind.PAYLOAD_TOO_LARGE,
        429: ProviderErrorKind.RATE_LIMITED,
        503: ProviderErrorKind.SERVICE_UNAVAILABLE,
        504: ProviderErrorKind.TIMEOUT,
    }.get(status_code)
    if kind is None:
        kind = (
            ProviderErrorKind.TIMEOUT
            if timeout
            else ProviderErrorKind.SERVICE_UNAVAILABLE
            if temporary
            else ProviderErrorKind.INVALID_RESPONSE
        )
    return ProviderError(
        kind,
        message,
        retryable=timeout or temporary or status_code in {408, 429, 503, 504},
        side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
        status_code=status_code,
        retry_after_seconds=(
            retry_after_seconds
            if retry_after_seconds is not None
            else _retry_after_from_value(value)
        ),
        billing_state=(
            BillingState.KNOWN_ZERO
            if known_zero or status_code in {400, 401, 402, 403, 413, 429}
            else BillingState.UNKNOWN_AMOUNT
        ),
    )


def _retry_after_from_value(value: object) -> float | None:
    if not isinstance(value, Mapping):
        return None
    nested = value.get("retry_after")
    if isinstance(nested, int | float):
        return max(0.0, float(nested))
    return None


def _transport_error(error: httpx.HTTPError) -> ProviderError:
    if isinstance(error, (httpx.ConnectError, httpx.ConnectTimeout)):
        side_effect = SideEffectState.NOT_SENT
        retryable = True
    else:
        side_effect = SideEffectState.SENT_RESULT_UNKNOWN
        retryable = True
    return ProviderError(
        ProviderErrorKind.TIMEOUT
        if isinstance(error, httpx.TimeoutException)
        else ProviderErrorKind.NETWORK,
        f"provider transport failed: {type(error).__name__}",
        retryable=retryable,
        side_effect_state=side_effect,
        billing_state=(
            BillingState.KNOWN_ZERO
            if side_effect == SideEffectState.NOT_SENT
            else BillingState.UNKNOWN_AMOUNT
        ),
    )


def _invalid_response(message: str) -> ProviderError:
    return ProviderError(
        ProviderErrorKind.INVALID_RESPONSE,
        message,
        retryable=False,
        side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
    )


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("Retry-After")
    if raw is None:
        return None
    try:
        value = float(raw)
    except ValueError:
        return None
    return max(0.0, value)


def _plain_content(chat: _ChatResponse) -> str:
    content = chat.choices[0].message.content
    if not isinstance(content, str):
        raise _invalid_response("chat content must be a string for this capability")
    return content


def _usage(chat: _ChatResponse, status_code: int) -> OcrUsage:
    del status_code
    return OcrUsage(
        input_tokens=chat.usage.prompt_tokens,
        output_tokens=chat.usage.completion_tokens,
        total_tokens=chat.usage.total_tokens,
    )


def _image_data_url(file_bytes: bytes) -> tuple[str, str]:
    prefix = file_bytes[:16]
    mime: str | None = None
    for signature, candidate_mime, _suffix in SUPPORTED_IMAGE_MAGIC:
        if prefix.startswith(signature):
            mime = candidate_mime
            break
    if prefix.startswith(b"RIFF") and prefix[8:12] == b"WEBP":
        mime = "image/webp"
    if mime is None:
        raise ValueError("image format must be JPEG, PNG, GIF or WebP by file content")
    encoded = base64.b64encode(file_bytes).decode("ascii")
    return mime, f"data:{mime};base64,{encoded}"


async def wait_for_retry(error: ProviderError, attempt: int) -> None:
    """Only call for errors that are safe and explicitly retryable."""

    if not error.retryable or error.side_effect_state == SideEffectState.SENT_RESULT_UNKNOWN:
        raise TypeError("error is not safe for automatic retry")
    delay = error.retry_after_seconds
    if delay is None:
        delay = min(0.05 * (2**attempt), 2.0)
    await asyncio.sleep(delay)
