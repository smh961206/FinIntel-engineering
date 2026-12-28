"""仅供受控实时校对角色使用的 DeepSeek JSON Chat 适配器。"""

import hashlib
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from typing import Literal

import httpx
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from finintel.ai.deepseek_asr import _retry_after
from finintel.ai.deepseek_pricing import ChatTokenTariff, calculate_chat_cost
from finintel.ai.errors import FailureStage, ProviderCallError, StrictJSONError
from finintel.ai.models import ChatRequest, ChatResponse, ProviderEstimate, ProviderUsage
from finintel.ai.scene_routing import MAX_ROUTE_OUTPUT_TOKENS
from finintel.ai.strict_json import parse_strict_json, strict_dumps
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot

_ENDPOINT = "https://api.deepseek.com/chat/completions"
_MODEL = "deepseek-flash"
_BARE_OUTPUT_KEYS = {
    "https://finintel.local/schemas/ai/transcript-term-proposals/1.0.0": {
        "segment_ref",
        "proposals",
    },
    "https://finintel.local/schemas/ai/transcript-reading-boundaries/1.0.0": {
        "sentence_end_refs",
        "paragraph_end_refs",
    },
}


def _normalize_candidate(content: str, schema: dict[str, object]) -> tuple[str, str]:
    """仅为校对和分段的完整裸输出补决策外层，引用与语义仍由运行时校验。"""
    keys = _BARE_OUTPUT_KEYS.get(str(schema.get("$id")))
    if keys is None:
        return content, "unchanged"
    try:
        value = parse_strict_json(content)
    except StrictJSONError:
        return content, "invalid_json"
    if not isinstance(value, dict):
        return content, "invalid_shape"
    if set(value) == keys and Draft202012Validator(schema).is_valid(value):
        return strict_dumps({"decision": "final", "output": value}), "wrapped_candidate"
    return content, "decision" if "decision" in value else "invalid_shape"


class _Message(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    content: str | None


class _Choice(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    message: _Message
    finish_reason: Literal["stop", "length", "content_filter", "tool_calls"]


class _Usage(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    prompt_tokens: int = Field(ge=0)
    completion_tokens: int = Field(ge=0)
    prompt_cache_hit_tokens: int | None = Field(default=None, ge=0)
    prompt_cache_miss_tokens: int | None = Field(default=None, ge=0)


class _Reply(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    id: str = Field(min_length=1, max_length=256)
    model: str = Field(min_length=1, max_length=256)
    choices: list[_Choice] = Field(min_length=1, max_length=1)
    usage: _Usage


def response_error_code(error: Exception) -> str:
    if isinstance(error, httpx.ReadTimeout):
        return "CHAT_READ_TIMEOUT"
    if isinstance(error, httpx.WriteTimeout):
        return "CHAT_WRITE_TIMEOUT"
    if isinstance(error, httpx.RemoteProtocolError):
        return "CHAT_PROTOCOL_ERROR"
    if isinstance(error, httpx.NetworkError):
        return "CHAT_NETWORK_ERROR"
    if isinstance(error, ValidationError):
        return (
            "CHAT_INVALID_JSON"
            if any(e["type"] == "json_invalid" for e in error.errors(include_input=False))
            else "CHAT_INVALID_SCHEMA"
        )
    return "CORRECTION_RESPONSE_UNKNOWN"


class DeepSeekCorrectionProvider:
    provider_name = "deepseek"
    model_id = _MODEL

    def __init__(
        self,
        api_key: SecretStr,
        pilot: CorrectionPilot | ReadingLayoutPilot,
        *,
        endpoint: str = _ENDPOINT,
        model_id: str = _MODEL,
        transport: httpx.AsyncBaseTransport | None = None,
        tariff: ChatTokenTariff | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not api_key.get_secret_value():
            raise ValueError("缺少校对凭据")
        if endpoint != _ENDPOINT or model_id not in (_MODEL, "deepseek-v4-pro"):
            raise ValueError("聊天接口或模型未经批准")
        self.endpoint = endpoint
        self.model_id = model_id
        if (
            pilot.price_version is None
            or pilot.input_per_million is None
            or pilot.output_per_million is None
        ):
            raise ValueError("缺少管理中心已加载的 聊天价格")
        self.pilot = pilot
        self.price_version = pilot.price_version
        self.input_per_million = pilot.input_per_million
        self.output_per_million = pilot.output_per_million
        if tariff is not None and (
            tariff.peak.cache_miss_input_per_million != self.input_per_million
            or tariff.peak.output_per_million != self.output_per_million
        ):
            raise ValueError("聊天上限价必须等于分时价目的高峰未命中输入价与输出价")
        self.tariff = tariff
        self.clock = clock or (lambda: datetime.now(UTC))
        self.client = httpx.AsyncClient(
            transport=transport,
            headers={"Authorization": f"Bearer {api_key.get_secret_value()}"},
            follow_redirects=False,
            trust_env=False,
        )

    async def close(self) -> None:
        await self.client.aclose()

    @property
    def pricing(self) -> dict[str, object]:
        pricing: dict[str, object] = {
            "price_version": self.price_version,
            "input_per_million": str(self.input_per_million),
            "output_per_million": str(self.output_per_million),
            "policy": (
                "enclosing_band_with_cache_v1"
                if self.tariff is not None
                else "peak_uncached_upper_bound"
            ),
        }
        if self.tariff is not None:
            pricing["tariff"] = self.tariff.model_dump(mode="json")
        return pricing

    def _cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        return (
            (input_tokens * self.input_per_million + output_tokens * self.output_per_million)
            / 1000000
        ).quantize(Decimal("0.00000001"), rounding=ROUND_CEILING)

    def _clock_utc(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("计价时钟必须返回带时区时间")
        return value.astimezone(UTC)

    def estimate_chat(self, request: ChatRequest) -> ProviderEstimate:
        if request.model_id != self.model_id or request.max_output_tokens > MAX_ROUTE_OUTPUT_TOKENS:
            raise ProviderCallError(
                "CORRECTION_INPUT_INVALID",
                "校对模型或输出限额无效",
                stage=FailureStage.BEFORE_SEND,
                retryable=False,
            )
        # 保守使用 UTF-8 字节数加每条消息的协议开销，按无缓存高峰价预留。
        input_upper_bound = 256 + sum(
            len(message.content.encode()) + 64 for message in request.messages
        )
        return ProviderEstimate(
            amount=self._cost(input_upper_bound, request.max_output_tokens),
            currency="CNY",
            pricing_snapshot=self.pricing,
        )

    async def complete(self, request: ChatRequest) -> ChatResponse:
        estimate = self.estimate_chat(request)
        payload = {
            "model": self.model_id,
            "messages": [{"role": item.role, "content": item.content} for item in request.messages],
            "thinking": {"type": "enabled" if request.thinking else "disabled"},
            "response_format": {"type": "json_object"},
            "max_tokens": request.max_output_tokens,
            "stream": False,
        }
        sent_at = self._clock_utc() if self.tariff is not None else None
        received_at: datetime | None = None
        try:
            async with self.client.stream(
                "POST", self.endpoint, json=payload, timeout=request.timeout_seconds
            ) as response:
                if not response.is_success:
                    rejected = response.status_code in {400, 401, 402, 403, 413, 429}
                    raise ProviderCallError(
                        "CORRECTION_HTTP_REJECTED" if rejected else "CORRECTION_HTTP_UNKNOWN",
                        "校对服务返回异常状态",
                        stage=FailureStage.BEFORE_SEND if rejected else FailureStage.AFTER_SEND,
                        retryable=response.status_code == 429,
                        retry_after_seconds=_retry_after(response.headers.get("Retry-After"))
                        if response.status_code == 429
                        else None,
                        cost_unknown=not rejected,
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > 1024 * 1024:
                        raise ProviderCallError(
                            "CHAT_BODY_LIMIT",
                            "响应超限",
                            stage=FailureStage.AFTER_SEND,
                            retryable=False,
                            cost_unknown=True,
                        )
                    body.extend(chunk)
                reply = _Reply.model_validate_json(bytes(body))
                if self.tariff is not None:
                    received_at = self._clock_utc()
        except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout) as exc:
            raise ProviderCallError(
                "CHAT_POOL_TIMEOUT"
                if isinstance(exc, httpx.PoolTimeout)
                else "CHAT_CONNECT_TIMEOUT"
                if isinstance(exc, httpx.ConnectTimeout)
                else "CORRECTION_CONNECT_FAILED",
                "校对连接失败",
                stage=FailureStage.BEFORE_SEND,
                retryable=not isinstance(exc, httpx.PoolTimeout),
            ) from exc
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            raise ProviderCallError(
                response_error_code(exc),
                "校对响应无法确认",
                stage=FailureStage.AFTER_SEND,
                retryable=False,
                cost_unknown=True,
            ) from exc
        pricing_snapshot: dict[str, object]
        cost_quality: Literal["reported", "estimated"]
        if self.tariff is not None:
            assert sent_at is not None
            assert received_at is not None
            priced = calculate_chat_cost(
                self.tariff,
                input_tokens=reply.usage.prompt_tokens,
                output_tokens=reply.usage.completion_tokens,
                cache_hit_input_tokens=reply.usage.prompt_cache_hit_tokens,
                cache_miss_input_tokens=reply.usage.prompt_cache_miss_tokens,
                sent_at=sent_at,
                received_at=received_at,
            )
            cost = priced.amount
            cost_quality = priced.quality
            pricing_snapshot = {
                **self.pricing,
                "time_band": priced.band,
                "cache_basis": priced.cache_basis,
                "cost_quality": priced.quality,
                "billable_cache_hit_input_tokens": priced.cache_hit_input_tokens,
                "billable_cache_miss_input_tokens": priced.cache_miss_input_tokens,
                "sent_at": sent_at.isoformat(),
                "received_at": received_at.isoformat(),
            }
        else:
            cost = self._cost(reply.usage.prompt_tokens, reply.usage.completion_tokens)
            cost_quality = "estimated"
            pricing_snapshot = {**self.pricing, "cost_quality": cost_quality}
        if cost > estimate.amount:
            raise ProviderCallError(
                "CORRECTION_USAGE_UNKNOWN",
                "校对费用超过预留",
                stage=FailureStage.AFTER_SEND,
                retryable=False,
                cost_unknown=True,
            )
        choice = reply.choices[0]
        raw_content = choice.message.content or ""
        content, shape = _normalize_candidate(raw_content, request.response_schema)
        return ChatResponse(
            content=content,
            usage=ProviderUsage(
                input_tokens=reply.usage.prompt_tokens,
                output_tokens=reply.usage.completion_tokens,
                cache_hit_input_tokens=reply.usage.prompt_cache_hit_tokens,
                cache_miss_input_tokens=reply.usage.prompt_cache_miss_tokens,
                requests=1,
            ),
            provider_request_id=reply.id,
            model_version=reply.model,
            finish_reason="tool_call"
            if choice.finish_reason == "tool_calls"
            else choice.finish_reason,
            actual_cost=cost,
            cost_currency="CNY",
            cost_quality=cost_quality,
            pricing_snapshot={
                **pricing_snapshot,
                "response_shape": shape,
                "response_sha256": hashlib.sha256(raw_content.encode()).hexdigest(),
            },
        )
