"""Capability-level provider interfaces, routing and deterministic fakes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, Protocol, cast, runtime_checkable

from finintel.ai.errors import (
    FailureStage,
    ProviderCallError,
    ProviderCapabilityUnavailable,
    ProviderNotFound,
    ProviderPOCRequired,
    ProviderPriceUnknown,
)
from finintel.ai.models import (
    ASRRequest,
    ASRResponse,
    ChatRequest,
    ChatResponse,
    EmbeddingRequest,
    EmbeddingResponse,
    FetchRequest,
    FetchResponse,
    FinancialRequest,
    FinancialResponse,
    FinancialRow,
    OCRRequest,
    OCRResponse,
    ProviderCapability,
    ProviderEstimate,
    ProviderUsage,
    RerankRequest,
    RerankResponse,
    SearchRequest,
    SearchResponse,
    VisionRequest,
    VisionResponse,
)
from finintel.ai.resources import DEFAULT_A_SHARE_PROVIDER, ModelRegistryConfig


@runtime_checkable
class ChatProvider(Protocol):
    provider_name: str

    async def complete(self, request: ChatRequest) -> ChatResponse: ...

    def estimate_chat(self, request: ChatRequest) -> ProviderEstimate: ...


@runtime_checkable
class ASRProvider(Protocol):
    provider_name: str

    async def transcribe(self, request: ASRRequest) -> ASRResponse: ...

    def estimate_asr(self, request: ASRRequest) -> ProviderEstimate: ...


@runtime_checkable
class OCRProvider(Protocol):
    provider_name: str

    async def recognize(self, request: OCRRequest) -> OCRResponse: ...

    def estimate_ocr(self, request: OCRRequest) -> ProviderEstimate: ...


@runtime_checkable
class VisionProvider(Protocol):
    provider_name: str

    async def analyze(self, request: VisionRequest) -> VisionResponse: ...

    def estimate_vision(self, request: VisionRequest) -> ProviderEstimate: ...


@runtime_checkable
class EmbeddingProvider(Protocol):
    provider_name: str

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse: ...

    def estimate_embedding(self, request: EmbeddingRequest) -> ProviderEstimate: ...


@runtime_checkable
class RerankProvider(Protocol):
    provider_name: str

    async def rerank(self, request: RerankRequest) -> RerankResponse: ...

    def estimate_rerank(self, request: RerankRequest) -> ProviderEstimate: ...


@runtime_checkable
class SearchProvider(Protocol):
    provider_name: str

    async def search(self, request: SearchRequest) -> SearchResponse: ...

    def estimate_search(self, request: SearchRequest) -> ProviderEstimate: ...


@runtime_checkable
class FetchProvider(Protocol):
    provider_name: str

    async def fetch(self, request: FetchRequest) -> FetchResponse: ...

    def estimate_fetch(self, request: FetchRequest) -> ProviderEstimate: ...


@runtime_checkable
class FinancialProvider(Protocol):
    provider_name: str

    async def query(self, request: FinancialRequest) -> FinancialResponse: ...

    def estimate_financial(self, request: FinancialRequest) -> ProviderEstimate: ...


Provider = (
    ChatProvider
    | ASRProvider
    | OCRProvider
    | VisionProvider
    | EmbeddingProvider
    | RerankProvider
    | SearchProvider
    | FetchProvider
    | FinancialProvider
)


@dataclass(frozen=True, slots=True)
class ProviderRegistration:
    capability: ProviderCapability
    provider_name: str
    model_id: str
    config_version: str
    provider: Provider
    max_concurrency: int = 2
    provider_config_id: str | None = None
    runtime_revision: int | None = None
    credential_revision: int | None = None

    def __post_init__(self) -> None:
        if self.max_concurrency < 1:
            raise ValueError("provider max_concurrency must be positive")


@dataclass(slots=True)
class _RuntimeRegistration:
    registration: ProviderRegistration
    semaphore: asyncio.Semaphore


class ProviderRegistry:
    """Route by capability and model role without silently substituting models."""

    def __init__(self, models: ModelRegistryConfig | None = None) -> None:
        self.models = models
        # Freeze the selection for the lifetime of this registry.
        self._a_share_provider = models.a_share_provider if models else DEFAULT_A_SHARE_PROVIDER
        self._registrations: dict[
            ProviderCapability, dict[tuple[str, str], _RuntimeRegistration]
        ] = {}
        self._defaults: dict[ProviderCapability, tuple[str, str]] = {}
        self._role_routes: dict[str, tuple[ProviderCapability, str, str]] = {}

    def register(
        self,
        registration: ProviderRegistration,
        *,
        default: bool = False,
    ) -> None:
        if registration.capability in {
            ProviderCapability.SEARCH,
            ProviderCapability.FETCH,
            ProviderCapability.FINANCIAL,
        }:
            if registration.provider_name != registration.provider.provider_name:
                raise ValueError("provider name does not match adapter")
            if registration.provider_name == "fake":
                if not isinstance(registration.provider, FakeProvider):
                    raise ValueError("fake is reserved for the offline adapter")
            elif (
                registration.capability in {ProviderCapability.SEARCH, ProviderCapability.FETCH}
                and registration.provider_name != "deepseek"
            ):
                raise ValueError("web search and fetch require DeepSeek")
        if (
            registration.capability == ProviderCapability.FINANCIAL
            and registration.provider_name.strip().lower().replace("-", "_")
            in {"sec", "edgar", "sec_edgar"}
        ):
            raise ProviderCapabilityUnavailable("direct SEC EDGAR integration is disabled")
        if (
            registration.capability == ProviderCapability.FINANCIAL
            and registration.provider_name in {"hithink", "tushare"}
            and registration.provider_name != self._a_share_provider
        ):
            raise ProviderCapabilityUnavailable("A-share provider is not selected")
        key = (registration.provider_name, registration.model_id)
        bucket = self._registrations.setdefault(registration.capability, {})
        if key in bucket:
            raise ValueError(
                f"provider already registered for {registration.capability}: "
                f"{registration.provider_name}/{registration.model_id}"
            )
        bucket[key] = _RuntimeRegistration(
            registration=registration,
            semaphore=asyncio.Semaphore(registration.max_concurrency),
        )
        if default or not bucket.keys() - {key}:
            self._defaults[registration.capability] = key

    def route_role(
        self,
        role: str,
        *,
        capability: ProviderCapability = ProviderCapability.CHAT,
        provider_name: str,
        model_id: str,
    ) -> None:
        key = (provider_name, model_id)
        if key not in self._registrations.get(capability, {}):
            raise ProviderNotFound(f"provider route target is not registered: {key}")
        self._role_routes[role] = (capability, provider_name, model_id)

    def registration_for_role(self, role: str) -> ProviderRegistration:
        try:
            capability, provider_name, model_id = self._role_routes[role]
        except KeyError as error:
            raise ProviderNotFound(f"no provider route for model role: {role}") from error
        return self._get(capability, provider_name, model_id)

    def registration(
        self,
        capability: ProviderCapability,
        *,
        provider_name: str | None = None,
        model_id: str | None = None,
    ) -> ProviderRegistration:
        if provider_name is None and model_id is None:
            try:
                provider_name, model_id = self._defaults[capability]
            except KeyError as error:
                raise ProviderCapabilityUnavailable(
                    f"no provider registered for capability: {capability}"
                ) from error
        elif provider_name is None or model_id is None:
            raise ValueError("provider_name and model_id must be supplied together")
        return self._get(capability, provider_name, model_id)

    async def chat(self, request: ChatRequest, *, role: str) -> ChatResponse:
        registration = self.registration_for_role(role)
        self._assert_capability(registration, ProviderCapability.CHAT)
        provider = registration.provider
        assert isinstance(provider, ChatProvider)
        return await self._call(
            registration,
            lambda: provider.complete(request),
            timeout_seconds=request.timeout_seconds,
        )

    def estimate_chat(self, request: ChatRequest, *, role: str) -> ProviderEstimate:
        registration = self.registration_for_role(role)
        self._assert_capability(registration, ProviderCapability.CHAT)
        provider = registration.provider
        assert isinstance(provider, ChatProvider)
        return provider.estimate_chat(request)

    async def transcribe(
        self, request: ASRRequest, *, provider_name: str | None = None, model_id: str | None = None
    ) -> ASRResponse:
        registration = self.registration(
            ProviderCapability.ASR, provider_name=provider_name, model_id=model_id
        )
        provider = registration.provider
        assert isinstance(provider, ASRProvider)
        return await self._call(
            registration,
            lambda: provider.transcribe(request),
            timeout_seconds=request.timeout_seconds,
        )

    async def recognize(self, request: OCRRequest) -> OCRResponse:
        registration = self.registration(ProviderCapability.OCR)
        provider = registration.provider
        assert isinstance(provider, OCRProvider)
        return await self._call(
            registration,
            lambda: provider.recognize(request),
            timeout_seconds=request.timeout_seconds,
        )

    async def analyze(self, request: VisionRequest) -> VisionResponse:
        registration = self.registration(ProviderCapability.VISION)
        provider = registration.provider
        assert isinstance(provider, VisionProvider)
        return await self._call(
            registration,
            lambda: provider.analyze(request),
            timeout_seconds=request.timeout_seconds,
        )

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        registration = self.registration(ProviderCapability.EMBEDDING)
        provider = registration.provider
        assert isinstance(provider, EmbeddingProvider)
        return await self._call(
            registration,
            lambda: provider.embed(request),
            timeout_seconds=request.timeout_seconds,
        )

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        registration = self.registration(ProviderCapability.RERANK)
        provider = registration.provider
        assert isinstance(provider, RerankProvider)
        return await self._call(
            registration,
            lambda: provider.rerank(request),
            timeout_seconds=request.timeout_seconds,
        )

    async def search(self, request: SearchRequest) -> SearchResponse:
        registration = self.registration(ProviderCapability.SEARCH)
        provider = registration.provider
        assert isinstance(provider, SearchProvider)
        return await self._call(
            registration,
            lambda: provider.search(request),
            timeout_seconds=request.timeout_seconds,
        )

    async def fetch(self, request: FetchRequest) -> FetchResponse:
        registration = self.registration(ProviderCapability.FETCH)
        provider = registration.provider
        assert isinstance(provider, FetchProvider)
        return await self._call(
            registration,
            lambda: provider.fetch(request),
            timeout_seconds=request.timeout_seconds,
        )

    async def financial(
        self,
        request: FinancialRequest,
        *,
        provider_name: str | None = None,
        model_id: str | None = None,
    ) -> FinancialResponse:
        """The executor selects an authorized route, never the model's arguments."""
        registration = self.registration(
            ProviderCapability.FINANCIAL, provider_name=provider_name, model_id=model_id
        )
        if provider_name is None and registration.provider_name != "fake":
            raise ProviderCapabilityUnavailable("financial queries require an explicit provider")
        if registration.provider_name == "hithink" and request.dataset not in {
            "quote",
            "index",
            "financial_report",
            "filings",
        }:
            raise ProviderCapabilityUnavailable("unsupported HiThink dataset")
        provider = registration.provider
        if not isinstance(provider, FinancialProvider):
            raise ProviderCapabilityUnavailable("financial adapter is incomplete")
        return await self._call(
            registration,
            lambda: provider.query(request),
            timeout_seconds=request.timeout_seconds,
        )

    async def _call[T](
        self,
        registration: ProviderRegistration,
        call: Any,
        *,
        timeout_seconds: float,
    ) -> T:
        runtime = self._registrations[registration.capability][
            (registration.provider_name, registration.model_id)
        ]
        try:
            await asyncio.wait_for(runtime.semaphore.acquire(), timeout=timeout_seconds)
        except TimeoutError as error:
            raise ProviderCallError(
                "PROVIDER_TIMEOUT_BEFORE_SEND",
                "provider call timed out before submission",
                stage=FailureStage.BEFORE_SEND,
                retryable=True,
            ) from error
        try:
            async with asyncio.timeout(timeout_seconds):
                return cast(T, await call())
        except TimeoutError as error:
            raise ProviderCallError(
                "PROVIDER_TIMEOUT_AFTER_SEND",
                "provider call timed out after submission",
                stage=FailureStage.AFTER_SEND,
                retryable=True,
                cost_unknown=True,
            ) from error
        finally:
            runtime.semaphore.release()

    def _get(
        self,
        capability: ProviderCapability,
        provider_name: str,
        model_id: str,
    ) -> ProviderRegistration:
        try:
            return self._registrations[capability][(provider_name, model_id)].registration
        except KeyError as error:
            raise ProviderNotFound(
                f"provider is not registered for {capability}: {provider_name}/{model_id}"
            ) from error

    @staticmethod
    def _assert_capability(
        registration: ProviderRegistration,
        expected: ProviderCapability,
    ) -> None:
        if registration.capability != expected:
            raise ProviderCapabilityUnavailable(
                f"provider route has {registration.capability}, expected {expected}"
            )


@dataclass(frozen=True, slots=True)
class FakeProviderSettings:
    unit_cost: Decimal = Decimal("0.01")
    currency: str = "CNY"
    latency_seconds: float = 0.0
    fault: str | None = None
    unknown_price: bool = False
    unknown_actual_cost: bool = False
    max_concurrency: int = 8


class FakeProvider:
    """Deterministic local provider with explicit fault and cost simulation."""

    provider_name = "fake"

    def __init__(self, settings: FakeProviderSettings | None = None) -> None:
        self.settings = settings or FakeProviderSettings()
        if self.settings.unit_cost < 0:
            raise ValueError("fake unit cost cannot be negative")
        if not self.settings.currency.isalpha() or len(self.settings.currency) != 3:
            raise ValueError("fake currency must be a three-letter code")

    def estimate_chat(self, request: ChatRequest) -> ProviderEstimate:
        if self.settings.unknown_price:
            raise ProviderPriceUnknown("fake provider price is intentionally unknown")
        estimated_input = sum(len(message.content) + 1 for message in request.messages)
        units = Decimal(estimated_input + request.max_output_tokens)
        amount = self.settings.unit_cost * units / Decimal("1000")
        return ProviderEstimate(
            amount=amount,
            currency=self.settings.currency,
            simulated=True,
            pricing_snapshot={
                "provider": "fake",
                "pricing_version": "fake-v1",
                "unit_cost_per_1k": str(self.settings.unit_cost),
                "estimated_units": str(units),
                "billing_mode": "fake_simulated",
                "real_supplier_spend": False,
            },
        )

    async def complete(self, request: ChatRequest) -> ChatResponse:
        await self._fault_or_delay(request.timeout_seconds)
        raw = request.metadata.get("fake_chat_output")
        if raw is None:
            output: dict[str, Any] | str = {
                "decision": "refuse",
                "reason": "fake provider requires an explicit deterministic output",
            }
        elif isinstance(raw, str | dict):
            output = raw
        else:
            raise ProviderCallError(
                "FAKE_FIXTURE_INVALID",
                "fake_chat_output must be an object or string",
                stage=FailureStage.BEFORE_SEND,
                retryable=False,
            )
        content = (
            output
            if isinstance(output, str)
            else json.dumps(
                output,
                ensure_ascii=False,
                separators=(",", ":"),
                allow_nan=False,
            )
        )
        input_tokens = max(
            1,
            sum(len(message.content.encode()) for message in request.messages) // 4,
        )
        output_tokens = max(1, len(content.encode()) // 4)
        amount = self.settings.unit_cost * Decimal(input_tokens + output_tokens) / Decimal("1000")
        return ChatResponse(
            content=content,
            usage=ProviderUsage(input_tokens=input_tokens, output_tokens=output_tokens),
            provider_request_id=self._request_id(request.request_key),
            model_version=f"{request.model_id}@fake-v1",
            finish_reason="stop",
            actual_cost=None if self.settings.unknown_actual_cost else amount,
            cost_currency=None if self.settings.unknown_actual_cost else self.settings.currency,
            simulated=True,
            pricing_snapshot={
                "provider": "fake",
                "pricing_version": "fake-v1",
                "billing_mode": "fake_simulated",
                "real_supplier_spend": False,
            },
        )

    def estimate_asr(self, request: ASRRequest) -> ProviderEstimate:
        if self.settings.unknown_price:
            raise ProviderPriceUnknown("fake provider price is intentionally unknown")
        return ProviderEstimate(
            amount=self.settings.unit_cost,
            currency=self.settings.currency,
            simulated=True,
            pricing_snapshot={
                "provider": "fake",
                "pricing_version": "fake-v1",
                "unit_cost_per_request": str(self.settings.unit_cost),
                "billing_mode": "fake_simulated",
                "real_supplier_spend": False,
            },
        )

    async def transcribe(self, request: ASRRequest) -> ASRResponse:
        await self._fault_or_delay(request.timeout_seconds)
        text = str(request.metadata.get("fake_text", "确定性转写"))
        samples = request.metadata.get("sample_count")
        if samples is not None:
            if type(samples) is not int or samples <= 0:
                raise ValueError("音频样本数无效")
            duration = Decimal(samples) / 16000
        else:
            duration = Decimal(str(request.metadata.get("fake_duration_seconds", "30")))
        return ASRResponse(
            text=text,
            duration_seconds=duration,
            provider_request_id=self._request_id(request.request_key),
            usage=ProviderUsage(audio_seconds=duration, requests=1),
            actual_cost=self.settings.unit_cost,
            cost_currency=self.settings.currency,
            simulated=True,
        )

    async def recognize(self, request: OCRRequest) -> OCRResponse:
        await self._fault_or_delay(request.timeout_seconds)
        from finintel.ai.models import OCRPage

        text = str(request.metadata.get("fake_text", "确定性OCR"))
        return OCRResponse(
            pages=(OCRPage(index=0, text=text, finish_reason="stop"),),
            provider_request_id=self._request_id(request.request_key),
            usage=ProviderUsage(pages=1, requests=1),
            actual_cost=self.settings.unit_cost,
            cost_currency=self.settings.currency,
            simulated=True,
        )

    async def analyze(self, request: VisionRequest) -> VisionResponse:
        await self._fault_or_delay(request.timeout_seconds)
        return VisionResponse(
            content=str(request.metadata.get("fake_text", "确定性视觉结果")),
            provider_request_id=self._request_id(request.request_key),
            usage=ProviderUsage(requests=1),
            actual_cost=self.settings.unit_cost,
            cost_currency=self.settings.currency,
            simulated=True,
        )

    async def embed(self, request: EmbeddingRequest) -> EmbeddingResponse:
        await self._fault_or_delay(request.timeout_seconds)
        dimensions = 8
        vectors = tuple(self._fake_vector(text, dimensions) for text in request.texts)
        return EmbeddingResponse(
            vectors=vectors,
            dimensions=dimensions,
            model_version=f"{request.model_id}@fake-v1",
            provider_request_id=self._request_id(request.request_key),
            usage=ProviderUsage(input_tokens=sum(len(text) for text in request.texts)),
            actual_cost=self.settings.unit_cost,
            cost_currency=self.settings.currency,
            simulated=True,
        )

    async def rerank(self, request: RerankRequest) -> RerankResponse:
        await self._fault_or_delay(request.timeout_seconds)
        from finintel.ai.models import RerankHit

        query_terms = set(request.query)
        hits = [
            RerankHit(index=index, score=float(len(query_terms & set(document))))
            for index, document in enumerate(request.documents)
        ]
        hits.sort(key=lambda hit: (-hit.score, hit.index))
        return RerankResponse(
            results=tuple(hits),
            provider_request_id=self._request_id(request.request_key),
            usage=ProviderUsage(requests=1),
            actual_cost=self.settings.unit_cost,
            cost_currency=self.settings.currency,
            simulated=True,
        )

    async def search(self, request: SearchRequest) -> SearchResponse:
        await self._fault_or_delay(request.timeout_seconds)
        from finintel.ai.models import SearchHit

        return SearchResponse(
            results=tuple(
                SearchHit(
                    source_ref=f"fake-source-{index}",
                    title=f"Fake search result {index}",
                    url=f"https://example.invalid/{index}",
                    snippet=request.query,
                    published_at=None,
                )
                for index in range(1, min(request.limit, 2) + 1)
            ),
            provider_request_id=self._request_id(request.request_key),
            usage=ProviderUsage(requests=1),
            actual_cost=self.settings.unit_cost,
            cost_currency=self.settings.currency,
            simulated=True,
        )

    async def fetch(self, request: FetchRequest) -> FetchResponse:
        await self._fault_or_delay(request.timeout_seconds)
        body = "确定性网页正文"
        return FetchResponse(
            source_ref=request.source_ref,
            body=body,
            content_hash=hashlib.sha256(body.encode()).hexdigest(),
            published_at=None,
            retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
            provider_request_id=self._request_id(request.request_key),
            usage=ProviderUsage(requests=1),
            actual_cost=self.settings.unit_cost,
            cost_currency=self.settings.currency,
            simulated=True,
        )

    async def query(self, request: FinancialRequest) -> FinancialResponse:
        await self._fault_or_delay(request.timeout_seconds)
        observed = datetime.combine(date.fromisoformat(request.end_date), datetime.min.time(), UTC)
        return FinancialResponse(
            dataset_ref=f"fake-dataset-{request.request_key}",
            dataset=request.dataset,
            metric=request.metric,
            entity_refs=request.entity_refs,
            rows=(
                FinancialRow(
                    observed_at=observed,
                    metric=request.metric,
                    value="100.00",
                    unit="index_point",
                ),
            ),
            units={request.metric: "index_point"},
            timezone="UTC",
            calendar="exchange",
            adjustment="none",
            data_as_of=observed,
            published_at=observed,
            retrieved_at=datetime(2026, 1, 1, tzinfo=UTC),
            source_ref="fake-financial-source",
            revision="fake-v1",
            provider_request_id=self._request_id(request.request_key),
            usage=ProviderUsage(requests=1),
            actual_cost=self.settings.unit_cost,
            cost_currency=self.settings.currency,
            simulated=True,
        )

    async def _fault_or_delay(self, timeout_seconds: float) -> None:
        fault = self.settings.fault
        if fault == "rate_limited":
            raise ProviderCallError(
                "PROVIDER_RATE_LIMITED",
                "fake provider rate limit",
                stage=FailureStage.BEFORE_SEND,
                retryable=True,
                retry_after_seconds=1,
            )
        if fault == "unauthorized":
            raise ProviderCallError(
                "PROVIDER_UNAUTHORIZED",
                "fake provider authorization failure",
                stage=FailureStage.BEFORE_SEND,
                retryable=False,
            )
        if fault == "timeout_before_send":
            raise ProviderCallError(
                "PROVIDER_TIMEOUT_BEFORE_SEND",
                "fake timeout before send",
                stage=FailureStage.BEFORE_SEND,
                retryable=True,
            )
        if fault == "timeout_after_send":
            raise ProviderCallError(
                "PROVIDER_TIMEOUT_AFTER_SEND",
                "fake timeout after send",
                stage=FailureStage.AFTER_SEND,
                retryable=True,
                cost_unknown=True,
            )
        if fault == "unknown_after_send":
            raise ProviderCallError(
                "PROVIDER_RESPONSE_LOST",
                "fake response lost after send",
                stage=FailureStage.AFTER_SEND,
                retryable=True,
                cost_unknown=True,
            )
        if self.settings.latency_seconds > timeout_seconds:
            await asyncio.sleep(self.settings.latency_seconds)
            return
        if self.settings.latency_seconds > 0:
            await asyncio.sleep(self.settings.latency_seconds)

    def _request_id(self, request_key: str) -> str:
        digest = hashlib.sha256(f"{self.provider_name}:{request_key}".encode()).hexdigest()
        return f"fake-{digest[:24]}"

    @staticmethod
    def _fake_vector(text: str, dimensions: int) -> tuple[float, ...]:
        digest = hashlib.sha256(text.encode()).digest()
        values: list[float] = []
        for index in range(dimensions):
            raw = int.from_bytes(digest[index : index + 2], "big")
            values.append((raw / 65535) * 2 - 1)
        norm = math.sqrt(sum(value * value for value in values)) or 1
        return tuple(value / norm for value in values)


class DeepSeekProvider:
    """POC-04 gate; no unverified endpoint behavior is inferred here."""

    provider_name = "deepseek"

    def __init__(self, *, poc04_evidence_ref: str | None = None) -> None:
        if poc04_evidence_ref is None:
            raise ProviderPOCRequired(
                "DeepSeek cannot be enabled before the authorized POC-04 evidence gate"
            )
        self.poc04_evidence_ref = poc04_evidence_ref

    async def complete(self, request: ChatRequest) -> ChatResponse:
        raise ProviderPOCRequired("DeepSeek transport is outside M0-06 offline scope")

    def estimate_chat(self, request: ChatRequest) -> ProviderEstimate:
        raise ProviderPriceUnknown("DeepSeek pricing requires the POC-04 pricing snapshot")


def register_fake_provider(
    registry: ProviderRegistry,
    *,
    provider: FakeProvider | None = None,
    model_id: str = "fake-model-v1",
    roles: tuple[str, ...] = ("fast", "vision", "research"),
    provider_config_id: str | None = None,
) -> FakeProvider:
    instance = provider or FakeProvider()
    for capability in ProviderCapability:
        registry.register(
            ProviderRegistration(
                capability=capability,
                provider_name=instance.provider_name,
                model_id=model_id,
                config_version="fake-config-v1",
                provider=instance,
                max_concurrency=instance.settings.max_concurrency,
                provider_config_id=provider_config_id,
            ),
            default=True,
        )
    for role in roles:
        registry.route_role(
            role,
            capability=ProviderCapability.CHAT,
            provider_name=instance.provider_name,
            model_id=model_id,
        )
    return instance


__all__ = [
    "ASRProvider",
    "ChatProvider",
    "DeepSeekProvider",
    "EmbeddingProvider",
    "FakeProvider",
    "FakeProviderSettings",
    "FetchProvider",
    "FinancialProvider",
    "OCRProvider",
    "ProviderRegistration",
    "ProviderRegistry",
    "RerankProvider",
    "SearchProvider",
    "VisionProvider",
    "register_fake_provider",
]
