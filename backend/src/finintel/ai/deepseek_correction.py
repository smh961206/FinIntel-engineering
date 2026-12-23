"""仅供受控实时校对角色使用的 DeepSeek JSON Chat 适配器。"""

import hashlib
from decimal import ROUND_CEILING, Decimal
from typing import Literal

import httpx
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError

from finintel.ai.errors import FailureStage, ProviderCallError, StrictJSONError
from finintel.ai.models import ChatRequest, ChatResponse, ProviderEstimate, ProviderUsage
from finintel.ai.scene_routing import MAX_ROUTE_OUTPUT_TOKENS
from finintel.ai.strict_json import parse_strict_json, strict_dumps
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot

_ENDPOINT = "https://api.deepseek.com/chat/completions"
_MODEL = "deepseek-flash"
_CANDIDATE_SCHEMA = "https://finintel.local/schemas/ai/transcript-term-proposals/1.0.0"


def _normalize_candidate(content: str, schema: dict[str, object]) -> tuple[str, str]:
    """只兼容该校对 Schema 的完整裸候选对象；语义仍由宿主严格校验。"""
    if schema.get("$id") != _CANDIDATE_SCHEMA:
        return content, "unchanged"
    try:
        value = parse_strict_json(content)
    except StrictJSONError:
        return content, "invalid_json"
    if not isinstance(value, dict):
        return content, "invalid_shape"
    if set(value) == {"segment_ref", "proposals"} and Draft202012Validator(schema).is_valid(value):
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


class _Reply(BaseModel):
    model_config = ConfigDict(strict=True, extra="ignore")
    id: str = Field(min_length=1, max_length=256)
    model: str = Field(min_length=1, max_length=256)
    choices: list[_Choice] = Field(min_length=1, max_length=1)
    usage: _Usage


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
        self.client = httpx.AsyncClient(
            transport=transport,
            headers={"Authorization": f"Bearer {api_key.get_secret_value()}"},
            follow_redirects=False,
            trust_env=False,
        )

    async def close(self) -> None:
        await self.client.aclose()

    @property
    def pricing(self) -> dict[str, str]:
        return {
            "price_version": self.price_version,
            "input_per_million": str(self.input_per_million),
            "output_per_million": str(self.output_per_million),
            "policy": "peak_uncached_upper_bound",
        }

    def _cost(self, input_tokens: int, output_tokens: int) -> Decimal:
        return (
            (input_tokens * self.input_per_million + output_tokens * self.output_per_million)
            / 1000000
        ).quantize(Decimal("0.00000001"), rounding=ROUND_CEILING)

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
                        cost_unknown=not rejected,
                    )
                body = bytearray()
                async for chunk in response.aiter_bytes():
                    if len(body) + len(chunk) > 1024 * 1024:
                        raise ValueError("校对响应超限")
                    body.extend(chunk)
                reply = _Reply.model_validate_json(bytes(body))
        except (httpx.ConnectError, httpx.ConnectTimeout) as exc:
            raise ProviderCallError(
                "CORRECTION_CONNECT_FAILED",
                "校对连接失败",
                stage=FailureStage.BEFORE_SEND,
                retryable=True,
            ) from exc
        except (httpx.HTTPError, ValidationError, ValueError) as exc:
            raise ProviderCallError(
                "CORRECTION_RESPONSE_UNKNOWN",
                "校对响应无法确认",
                stage=FailureStage.AFTER_SEND,
                retryable=False,
                cost_unknown=True,
            ) from exc
        cost = self._cost(reply.usage.prompt_tokens, reply.usage.completion_tokens)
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
                requests=1,
            ),
            provider_request_id=reply.id,
            model_version=reply.model,
            finish_reason="tool_call"
            if choice.finish_reason == "tool_calls"
            else choice.finish_reason,
            actual_cost=cost,
            cost_currency="CNY",
            pricing_snapshot={
                **self.pricing,
                "response_shape": shape,
                "response_sha256": hashlib.sha256(raw_content.encode()).hexdigest(),
            },
        )
