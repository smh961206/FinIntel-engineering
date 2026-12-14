"""Capability-based provider registry and deterministic Fake implementation."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import Decimal
from typing import Protocol

from finintel.ai.models import (
    Capability,
    ProviderRequest,
    ProviderResponse,
    ProviderUsage,
    StrictModel,
)


class Provider(Protocol):
    name: str
    capabilities: frozenset[Capability]

    def estimate(self, request: ProviderRequest) -> Decimal: ...

    async def invoke(self, request: ProviderRequest) -> ProviderResponse: ...


@dataclass(frozen=True, slots=True)
class ProviderRegistration:
    name: str
    capabilities: frozenset[Capability]
    models: frozenset[str] = frozenset()


class FakeMode(StrictModel):
    synchronous_failure: bool = False
    unknown_result: bool = False


class FakeProvider:
    """Deterministic provider used by tests and offline runtime only."""

    name = "fake"
    capabilities = frozenset(
        {
            Capability.CHAT,
            Capability.ASR,
            Capability.OCR,
            Capability.VISION,
            Capability.SEARCH,
            Capability.FETCH,
        }
    )

    def __init__(
        self,
        *,
        estimate_amount: Decimal = Decimal("0.10"),
        actual_amount: Decimal | None = None,
        currency: str = "CNY",
        failure: str | None = None,
    ) -> None:
        if estimate_amount <= 0:
            raise ValueError("estimate must be positive")
        actual = estimate_amount if actual_amount is None else actual_amount
        if actual < 0:
            raise ValueError("actual amount cannot be negative")
        if len(currency) != 3 or not currency.isupper():
            raise ValueError("currency must be a three-letter uppercase code")
        if failure not in {None, "not_sent", "unknown"}:
            raise ValueError("fake failure must be not_sent, unknown or None")
        self._estimate = estimate_amount
        self._actual = actual
        self._currency = currency
        self._failure = failure
        self.calls: list[str] = []

    def estimate(self, request: ProviderRequest) -> Decimal:
        self._require_capability(request.capability)
        return self._estimate

    async def invoke(self, request: ProviderRequest) -> ProviderResponse:
        self._require_capability(request.capability)
        self.calls.append(request.request_key)
        if self._failure is not None:
            from finintel.ai.models import (
                ProviderError,
                ProviderErrorKind,
                SideEffectState,
            )

            raise ProviderError(
                ProviderErrorKind.NETWORK,
                "deterministic Fake provider failure",
                retryable=False,
                side_effect_state=(
                    SideEffectState.NOT_SENT
                    if self._failure == "not_sent"
                    else SideEffectState.SENT_RESULT_UNKNOWN
                ),
            )
        return ProviderResponse(
            provider_request_id=f"fake-{request.request_key}",
            model_requested=request.model_id,
            model_returned=request.model_id,
            output={"request_key": request.request_key, "status": "ok"},
            usage=ProviderUsage(
                native_amount=self._actual,
                native_currency=self._currency,
                budget_amount=self._actual,
                budget_currency=self._currency,
                input_tokens=10,
                output_tokens=5,
            ),
        )

    def _require_capability(self, capability: Capability) -> None:
        if capability not in self.capabilities:
            raise ValueError(f"Fake provider does not support {capability.value}")


class ProviderRegistry:
    """Explicit capability registry; there is no implicit model fallback."""

    def __init__(self, providers: Iterable[Provider] = ()) -> None:
        self._providers: dict[str, Provider] = {}
        for provider in providers:
            self.register(provider)

    def register(self, provider: Provider) -> None:
        if not provider.name.strip():
            raise ValueError("provider name is required")
        if provider.name in self._providers:
            raise ValueError(f"provider already registered: {provider.name}")
        if len(provider.capabilities) != len(set(provider.capabilities)):
            raise ValueError("provider capabilities must be unique")
        self._providers[provider.name] = provider

    def get(self, name: str, capability: Capability) -> Provider:
        try:
            provider = self._providers[name]
        except KeyError as error:
            raise LookupError(f"unknown provider: {name}") from error
        if capability not in provider.capabilities:
            raise LookupError(f"provider {name} does not support capability {capability.value}")
        return provider

    def capabilities(self, name: str) -> frozenset[Capability]:
        try:
            return self._providers[name].capabilities
        except KeyError as error:
            raise LookupError(f"unknown provider: {name}") from error


__all__ = [
    "FakeMode",
    "FakeProvider",
    "Provider",
    "ProviderRegistration",
    "ProviderRegistry",
]
