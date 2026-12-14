"""Provider-neutral AI request, response and failure contracts."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from finintel.db.base import JsonObject


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Capability(StrEnum):
    CHAT = "chat"
    ASR = "asr"
    OCR = "ocr"
    VISION = "vision"
    EMBEDDING = "embedding"
    SEARCH = "search"
    FETCH = "fetch"
    FINANCIAL = "financial"
    RERANK = "rerank"


class SideEffectState(StrEnum):
    NOT_SENT = "not_sent"
    SENT_RESULT_KNOWN = "sent_result_known"
    SENT_RESULT_UNKNOWN = "sent_result_unknown"


class BillingState(StrEnum):
    NOT_SENT = "not_sent"
    KNOWN = "known"
    UNKNOWN = "unknown"


class ProviderErrorKind(StrEnum):
    AUTH_EXPIRED = "AUTH_EXPIRED"
    PERMISSION_DENIED = "PERMISSION_DENIED"
    BAD_REQUEST = "BAD_REQUEST"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    NETWORK = "NETWORK"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    INVALID_STRUCTURED_OUTPUT = "INVALID_STRUCTURED_OUTPUT"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"


class ProviderError(RuntimeError):
    """A fail-closed provider failure with external side-effect semantics."""

    def __init__(
        self,
        kind: ProviderErrorKind,
        message: str,
        *,
        retryable: bool,
        side_effect_state: SideEffectState,
        status_code: int | None = None,
        retry_after_seconds: float | None = None,
        billing_state: BillingState | None = None,
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.retryable = retryable
        self.side_effect_state = side_effect_state
        self.status_code = status_code
        self.retry_after_seconds = retry_after_seconds
        self.billing_state = billing_state or (
            BillingState.NOT_SENT
            if side_effect_state is SideEffectState.NOT_SENT
            else BillingState.UNKNOWN
        )

    def safe_details(self) -> dict[str, object]:
        """Return diagnostics without prompts, payloads, credentials or URLs."""
        return {
            "kind": self.kind.value,
            "retryable": self.retryable,
            "side_effect_state": self.side_effect_state.value,
            "status_code": self.status_code,
            "retry_after_seconds": self.retry_after_seconds,
            "billing_state": self.billing_state.value,
        }


class ProviderRequest(StrictModel):
    request_key: str = Field(min_length=1, max_length=128)
    capability: Capability
    model_id: str = Field(min_length=1, max_length=200)
    payload: JsonObject
    max_output_tokens: int = Field(default=0, ge=0, le=1_000_000)


class ProviderUsage(StrictModel):
    native_amount: Decimal = Field(ge=0, max_digits=24, decimal_places=8)
    native_currency: str = Field(pattern=r"^[A-Z]{3}$")
    budget_amount: Decimal = Field(ge=0, max_digits=24, decimal_places=8)
    budget_currency: str = Field(pattern=r"^[A-Z]{3}$")
    fx_rate: Decimal = Field(default=Decimal("1"), gt=0, max_digits=24, decimal_places=12)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    audio_ms: int = Field(default=0, ge=0)
    images: int = Field(default=0, ge=0)

    def metrics(self) -> dict[str, Any]:
        return {
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "audio_ms": self.audio_ms,
            "images": self.images,
        }


class ProviderResponse(StrictModel):
    provider_request_id: str = Field(min_length=1, max_length=256)
    model_requested: str = Field(min_length=1, max_length=200)
    model_returned: str = Field(min_length=1, max_length=200)
    output: JsonObject
    usage: ProviderUsage


__all__ = [
    "BillingState",
    "Capability",
    "ProviderError",
    "ProviderErrorKind",
    "ProviderRequest",
    "ProviderResponse",
    "ProviderUsage",
    "SideEffectState",
    "StrictModel",
]
