"""Provider-neutral request, response and error contracts for POC-04."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Capability(StrEnum):
    ASR = "asr"
    OCR = "ocr"
    VISION = "vision"
    STRUCTURED_OUTPUT = "structured_output"


class ObservationStatus(StrEnum):
    DOCUMENTED = "documented"
    MOCK_CONTRACT_PASSED = "mock_contract_passed"
    REAL_PROBE_PASSED = "real_probe_passed"
    REAL_QUALITY_PASSED = "real_quality_passed"
    FAILED = "failed"
    NOT_RUN = "not_run"


class SideEffectState(StrEnum):
    NONE = "none"
    NOT_SENT = "not_sent"
    SENT_RESULT_KNOWN = "sent_result_known"
    SENT_RESULT_UNKNOWN = "sent_result_unknown"


class BillingState(StrEnum):
    NOT_SENT = "not_sent"
    KNOWN_ZERO = "known_zero"
    UNKNOWN_AMOUNT = "unknown_amount"


class ProviderErrorKind(StrEnum):
    AUTH = "AUTH"
    BAD_REQUEST = "BAD_REQUEST"
    PAYLOAD_TOO_LARGE = "PAYLOAD_TOO_LARGE"
    RATE_LIMITED = "RATE_LIMITED"
    TIMEOUT = "TIMEOUT"
    SERVICE_UNAVAILABLE = "SERVICE_UNAVAILABLE"
    NETWORK = "NETWORK"
    INVALID_RESPONSE = "INVALID_RESPONSE"
    INVALID_STRUCTURED_OUTPUT = "INVALID_STRUCTURED_OUTPUT"
    RECONCILIATION_REQUIRED = "RECONCILIATION_REQUIRED"
    BUDGET_EXHAUSTED = "BUDGET_EXHAUSTED"


class ProviderError(RuntimeError):
    """Typed provider failure with retry and billing side-effect semantics."""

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
            if side_effect_state == SideEffectState.NOT_SENT
            else BillingState.UNKNOWN_AMOUNT
        )

    def to_dict(self) -> dict[str, object]:
        return {
            "kind": self.kind.value,
            "message": str(self),
            "retryable": self.retryable,
            "side_effect_state": self.side_effect_state.value,
            "status_code": self.status_code,
            "retry_after_seconds": self.retry_after_seconds,
            "billing_state": self.billing_state.value,
        }


class CapabilityObservation(StrictModel):
    capability: Capability
    status: ObservationStatus
    evidence: str
    limitations: tuple[str, ...] = ()


class AsrRequest(StrictModel):
    audio_path: Path
    duration_ms: int = Field(ge=1, le=120_000)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")


class AsrResult(StrictModel):
    request_id: str = Field(min_length=1)
    text: str
    duration_ms: int = Field(ge=1, le=120_000)
    source_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    elapsed_ms: int = Field(ge=0)


class OcrPage(StrictModel):
    index: int = Field(ge=0)
    text: str
    finish_reason: str = Field(min_length=1)

    @property
    def complete(self) -> bool:
        return not self.issues

    @property
    def issues(self) -> tuple[str, ...]:
        reasons = []
        if self.finish_reason != "stop":
            reasons.append("truncated" if self.finish_reason == "length" else "unknown_finish")
        if not any(c.isprintable() and not c.isspace() for c in self.text):
            reasons.append("empty")
        return tuple(reasons)


class OcrResult(StrictModel):
    request_id: str = Field(min_length=1)
    purpose: str = Field(min_length=1)
    pages: tuple[OcrPage, ...]
    elapsed_ms: int = Field(ge=0)

    @model_validator(mode="after")
    def validate_page_indexes(self) -> OcrResult:
        indexes = tuple(page.index for page in self.pages)
        if indexes != tuple(range(len(self.pages))):
            raise ValueError("OCR page indexes must be contiguous and start at zero")
        return self

    @property
    def page_count(self) -> int:
        return len(self.pages)

    @property
    def incomplete_pages(self) -> tuple[int, ...]:
        return tuple(page.index for page in self.pages if not page.complete)

    @property
    def issues(self) -> tuple[str, ...]:
        if not self.pages:
            return ("no_pages",)
        return tuple(f"{page.index}:{issue}" for page in self.pages for issue in page.issues)


class OcrUsage(StrictModel):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)
    total_tokens: int = Field(ge=0)


class VisionResult(StrictModel):
    request_id: str = Field(min_length=1)
    model_requested: str = Field(min_length=1)
    model_returned: str = Field(min_length=1)
    text: str
    elapsed_ms: int = Field(ge=0)
    usage: OcrUsage


class StructuredResult(StrictModel):
    request_id: str = Field(min_length=1)
    model_requested: str = Field(min_length=1)
    model_returned: str = Field(min_length=1)
    value: dict[str, Any]
    finish_reason: str
    elapsed_ms: int = Field(ge=0)
    usage: OcrUsage


def provider_error_to_json(error: ProviderError) -> dict[str, object]:
    return error.to_dict()
