"""Typed contracts shared by the AI runtime and its adapters."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, model_validator


class FrozenModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class ProviderCapability(StrEnum):
    CHAT = "chat"
    ASR = "asr"
    OCR = "ocr"
    VISION = "vision"
    EMBEDDING = "embedding"
    RERANK = "rerank"
    SEARCH = "search"
    FETCH = "fetch"
    FINANCIAL = "financial"


class RunMode(StrEnum):
    PIPELINE = "pipeline"
    KNOWLEDGE = "knowledge"
    WEB = "web"
    DEEP = "deep"


class AgentRunState(StrEnum):
    RUNNING = "RUNNING"
    VALIDATED = "VALIDATED"
    PARTIAL = "PARTIAL"
    WAITING_BUDGET = "WAITING_BUDGET"
    WAITING_AUTH = "WAITING_AUTH"
    RETRYABLE_FAILURE = "RETRYABLE_FAILURE"
    UNKNOWN_EXTERNAL = "UNKNOWN_EXTERNAL"
    FAILED = "FAILED"
    CANCELLED = "CANCELLED"


class AgentOutcomeKind(StrEnum):
    VALIDATED = "validated"
    PARTIAL = "partial"
    WAITING_BUDGET = "waiting_budget"
    WAITING_AUTH = "waiting_auth"
    RETRYABLE_FAILURE = "retryable_failure"
    UNKNOWN_EXTERNAL = "unknown_external"
    FAILURE = "failure"
    CANCELLED = "cancelled"


class ToolCallState(StrEnum):
    RUNNING = "RUNNING"
    SUCCEEDED = "SUCCEEDED"
    PARTIAL = "PARTIAL"
    DENIED = "DENIED"
    NO_DATA = "NO_DATA"
    RATE_LIMITED = "RATE_LIMITED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


class ChatMessage(FrozenModel):
    role: Literal["system", "user", "assistant", "tool"]
    content: str


class PromptAnchor(FrozenModel):
    ref: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=20_000)
    location: dict[str, Any]


class PromptEvidence(FrozenModel):
    ref: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=20_000)
    metadata: dict[str, Any]


class PromptEntity(FrozenModel):
    ref: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=4000)
    namespace: str = Field(min_length=1, max_length=4000)
    code: str | None = Field(default=None, max_length=128)


class MissingRange(FrozenModel):
    start_ms: int = Field(ge=0)
    end_ms: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=4000)

    @model_validator(mode="after")
    def validate_order(self) -> MissingRange:
        if self.end_ms <= self.start_ms:
            raise ValueError("end_ms must be greater than start_ms")
        return self


class PromptEnvelope(FrozenModel):
    task_code: str = Field(min_length=1, max_length=128)
    mode: RunMode
    as_of: AwareDatetime
    knowledge_cutoff: AwareDatetime | None
    payload: dict[str, Any]
    anchors: tuple[PromptAnchor, ...] = ()
    evidence: tuple[PromptEvidence, ...] = ()
    entities: tuple[PromptEntity, ...] = ()
    glossary: tuple[dict[str, Any], ...] = ()
    creator_context: dict[str, Any] = Field(default_factory=dict)
    user_preferences: dict[str, Any] = Field(default_factory=dict)
    missing_ranges: tuple[MissingRange, ...] = ()

    @model_validator(mode="after")
    def validate_cutoff(self) -> PromptEnvelope:
        if self.knowledge_cutoff is not None and self.knowledge_cutoff > self.as_of:
            raise ValueError("knowledge_cutoff cannot be after as_of")
        return self


class CompiledMessage(FrozenModel):
    role: Literal["system", "user"]
    content: str
    trust: Literal["trusted", "untrusted_data"]


class CompiledPrompt(FrozenModel):
    prompt_version_ids: tuple[uuid.UUID, ...]
    prompt_hashes: tuple[str, ...]
    host_safety_hash: str
    schema_id: str
    schema_hash: str
    output_schema: dict[str, Any]
    compiler_version: Literal["prompt-compiler-v1", "summary-compiler-v2"] = "prompt-compiler-v1"
    messages: tuple[CompiledMessage, ...]

    @model_validator(mode="after")
    def validate_trust_order(self) -> CompiledPrompt:
        if not self.messages or any(message.trust != "trusted" for message in self.messages[:-1]):
            raise ValueError("all trusted instruction messages must precede untrusted data")
        if self.messages[-1].trust != "untrusted_data":
            raise ValueError("compiler must end with an untrusted data message")
        return self


class AgentLimits(FrozenModel):
    max_rounds: int = Field(default=10, ge=1, le=24)
    max_tool_calls: int = Field(default=0, ge=0, le=24)
    max_input_tokens: int = Field(default=12_000, ge=1)
    max_output_tokens: int = Field(default=2500, ge=1)
    max_total_tokens: int = Field(default=50_000, ge=1)
    deadline_seconds: float = Field(default=90, gt=0, le=600)
    max_repairs: Literal[1] = 1


class TokenUsage(FrozenModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)

    @property
    def total(self) -> int:
        return self.input_tokens + self.output_tokens


class ProviderEstimate(FrozenModel):
    amount: Decimal = Field(ge=0)
    currency: str = Field(pattern=r"^[A-Z]{3}$")
    simulated: bool = False
    pricing_snapshot: dict[str, Any]


class ProviderUsage(FrozenModel):
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)
    cache_hit_input_tokens: int | None = Field(default=None, ge=0)
    cache_miss_input_tokens: int | None = Field(default=None, ge=0)
    audio_seconds: Decimal = Field(default=Decimal("0"), ge=0)
    pages: int = Field(default=0, ge=0)
    requests: int = Field(default=0, ge=0)


class ChatRequest(FrozenModel):
    thinking: bool = False
    request_key: str = Field(min_length=1, max_length=200)
    model_id: str = Field(min_length=1, max_length=200)
    messages: tuple[ChatMessage, ...]
    response_schema: dict[str, Any]
    max_output_tokens: int = Field(ge=1)
    timeout_seconds: float = Field(gt=0, le=600)
    metadata: dict[str, Any] = Field(default_factory=dict)


class PromptRequestSnapshot(FrozenModel):
    """一次实际模型请求冻结的消息，不用指令模板或可信指令摘要替代。"""

    schema_version: Literal["prompt-request.v1"] = "prompt-request.v1"
    messages: tuple[ChatMessage, ...]
    messages_hash: str = Field(pattern=r"^[0-9a-f]{64}$")


class ChatResponse(FrozenModel):
    content: str
    usage: ProviderUsage
    provider_request_id: str | None = None
    model_version: str
    finish_reason: Literal["stop", "length", "content_filter", "tool_call"]
    actual_cost: Decimal | None = Field(default=None, ge=0)
    cost_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    cost_quality: Literal["reported", "estimated"] = "reported"
    simulated: bool = False
    pricing_snapshot: dict[str, Any]


class ASRRequest(FrozenModel):
    request_key: str
    audio_ref: str
    media_type: str
    timeout_seconds: float = Field(gt=0, le=600)
    metadata: dict[str, Any] = Field(default_factory=dict)


class ASRAttemptEvidence(FrozenModel):
    """一次已结算 ASR 请求的不可变证据；任务内恢复不抹去首次空响应。"""

    role: Literal["initial", "empty_recovery"]
    preprocessing: Literal["pcm16-v1", "gain-v1"]
    provider_request_id: str
    outcome: Literal["text", "empty"]
    duration_seconds: Decimal
    usage: ProviderUsage
    actual_cost: Decimal
    cost_currency: str
    audio_quality: dict[str, Any] | None = None


class ASRResponse(FrozenModel):
    text: str
    duration_seconds: Decimal
    provider_request_id: str | None = None
    usage: ProviderUsage
    actual_cost: Decimal | None = None
    cost_currency: str | None = None
    simulated: bool = False
    audio_quality: dict[str, Any] | None = None
    attempts: tuple[ASRAttemptEvidence, ...] = ()


class OCRRequest(FrozenModel):
    request_key: str
    image_ref: str
    purpose: str
    timeout_seconds: float = Field(gt=0, le=600)
    metadata: dict[str, Any] = Field(default_factory=dict)


class OCRPage(FrozenModel):
    index: int = Field(ge=0)
    text: str
    finish_reason: str


class OCRResponse(FrozenModel):
    pages: tuple[OCRPage, ...]
    provider_request_id: str | None = None
    usage: ProviderUsage
    actual_cost: Decimal | None = None
    cost_currency: str | None = None
    simulated: bool = False


class VisionRequest(FrozenModel):
    request_key: str
    image_refs: tuple[str, ...]
    instruction: str
    timeout_seconds: float = Field(gt=0, le=600)
    metadata: dict[str, Any] = Field(default_factory=dict)


class VisionResponse(FrozenModel):
    content: str
    provider_request_id: str | None = None
    usage: ProviderUsage
    actual_cost: Decimal | None = None
    cost_currency: str | None = None
    simulated: bool = False


class EmbeddingRequest(FrozenModel):
    request_key: str
    texts: tuple[str, ...]
    model_id: str
    timeout_seconds: float = Field(gt=0, le=600)


class EmbeddingResponse(FrozenModel):
    vectors: tuple[tuple[float, ...], ...]
    dimensions: int = Field(gt=0)
    model_version: str
    provider_request_id: str | None = None
    usage: ProviderUsage
    actual_cost: Decimal | None = None
    cost_currency: str | None = None
    simulated: bool = False


class RerankRequest(FrozenModel):
    request_key: str
    query: str
    documents: tuple[str, ...]
    timeout_seconds: float = Field(gt=0, le=600)


class RerankHit(FrozenModel):
    index: int = Field(ge=0)
    score: float


class RerankResponse(FrozenModel):
    results: tuple[RerankHit, ...]
    provider_request_id: str | None = None
    usage: ProviderUsage
    actual_cost: Decimal | None = None
    cost_currency: str | None = None
    simulated: bool = False


class SearchRequest(FrozenModel):
    request_key: str
    query: str
    provider: str
    from_date: str | None
    to_date: str | None
    limit: int = Field(ge=1, le=20)
    timeout_seconds: float = Field(gt=0, le=600)


class SearchHit(FrozenModel):
    source_ref: str | None = None
    title: str
    url: str
    snippet: str
    published_at: AwareDatetime | None = None


class SearchResponse(FrozenModel):
    results: tuple[SearchHit, ...]
    provider_request_id: str | None = None
    usage: ProviderUsage
    actual_cost: Decimal | None = None
    cost_currency: str | None = None
    simulated: bool = False


class FetchRequest(FrozenModel):
    request_key: str
    source_ref: str
    url: str
    timeout_seconds: float = Field(gt=0, le=600)


class FetchResponse(FrozenModel):
    source_ref: str
    body: str
    content_hash: str
    published_at: AwareDatetime | None = None
    retrieved_at: AwareDatetime
    provider_request_id: str | None = None
    usage: ProviderUsage
    actual_cost: Decimal | None = None
    cost_currency: str | None = None
    simulated: bool = False


class FinancialRequest(FrozenModel):
    request_key: str
    dataset: str
    entity_refs: tuple[str, ...]
    start_date: str
    end_date: str
    metric: str
    timeout_seconds: float = Field(gt=0, le=600)


class FinancialRow(FrozenModel):
    observed_at: datetime
    metric: str
    value: str
    unit: str


class FinancialResponse(FrozenModel):
    dataset_ref: str
    dataset: str
    metric: str
    entity_refs: tuple[str, ...]
    rows: tuple[FinancialRow, ...]
    units: dict[str, str]
    timezone: str
    calendar: str
    adjustment: str
    data_as_of: AwareDatetime | None
    published_at: AwareDatetime | None
    retrieved_at: AwareDatetime
    source_ref: str | None = None
    revision: str | None = None
    provider_request_id: str | None = None
    usage: ProviderUsage
    actual_cost: Decimal | None = None
    cost_currency: str | None = None
    simulated: bool = False


class AgentDecision(FrozenModel):
    decision: Literal["tool", "final", "refuse"]
    tool_name: str | None = Field(default=None, min_length=1, max_length=128)
    arguments: dict[str, Any] | None = None
    output: dict[str, Any] | None = None
    reason: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def validate_shape(self) -> AgentDecision:
        if self.decision == "tool":
            if self.tool_name is None or self.arguments is None:
                raise ValueError("tool decision requires tool_name and arguments")
        elif self.decision == "final":
            if self.output is None:
                raise ValueError("final decision requires output")
        elif self.reason is None:
            raise ValueError("refuse decision requires reason")
        return self


class ApprovalSet(FrozenModel):
    """Externally supplied run scope; the model cannot modify it."""

    task_allowed_tools: frozenset[str]
    planning_tools: frozenset[str] = frozenset()
    user_authorized_tools: frozenset[str]
    provider_capabilities: frozenset[str]


class AgentRequest(FrozenModel):
    task_code: str = Field(pattern=r"^PT-[0-9]{3}$")
    model_role: str
    mode: RunMode
    envelope: PromptEnvelope
    limits: AgentLimits
    approvals: ApprovalSet
    input_version_ids: tuple[uuid.UUID, ...] = ()
    base_version_ref: str | None = Field(default=None, max_length=128)
    program_outcome: (
        Literal[
            "fulfilled",
            "partially_fulfilled",
            "not_fulfilled",
            "condition_not_met",
            "pending",
            "unverifiable",
        ]
        | None
    ) = None
    result_schema: str | None = None
    fake_chat_outputs: tuple[dict[str, Any] | str, ...] = ()
    extra_metadata: dict[str, Any] = Field(default_factory=dict)
    correction_content_cap: tuple[uuid.UUID, Decimal, int] | None = None
    analysis_content_cap: tuple[uuid.UUID, Decimal, int] | None = None
    reading_content_cap: tuple[uuid.UUID, Decimal, int] | None = None

    @model_validator(mode="after")
    def validate_envelope_code(self) -> AgentRequest:
        if self.envelope.task_code != self.task_code:
            raise ValueError("envelope task_code must match request task_code")
        if self.envelope.mode != self.mode:
            raise ValueError("envelope mode must match request mode")
        return self


class ToolResultEnvelope(FrozenModel):
    status: Literal[
        "ok",
        "partial",
        "no_data",
        "denied",
        "rate_limited",
        "error",
        "unknown",
    ]
    tool_name: str
    request_ref: str
    evidence_refs: tuple[str, ...] = ()
    data: dict[str, Any] | None
    limitations: tuple[str, ...] = ()
    retryable: bool


class AgentTrace(FrozenModel):
    agent_run_id: uuid.UUID
    rounds: int = Field(ge=0)
    tool_calls: int = Field(ge=0)
    token_usage: ProviderUsage
    prompt_version_ids: tuple[uuid.UUID, ...]
    reservation_ids: tuple[uuid.UUID, ...]
    tool_call_ids: tuple[uuid.UUID, ...]
    repair_attempts: int = Field(ge=0, le=1)
    simulated_cost: bool
    cost_unknown: bool


class AgentRunOutcome(FrozenModel):
    retry_after_seconds: float | None = None
    kind: AgentOutcomeKind
    trace: AgentTrace
    output: dict[str, Any] | None = None
    schema_id: str | None = None
    reason: str | None = None
    limitations: tuple[str, ...] = ()


__all__ = [
    "ASRAttemptEvidence",
    "ASRRequest",
    "ASRResponse",
    "AgentDecision",
    "AgentLimits",
    "AgentOutcomeKind",
    "AgentRequest",
    "AgentRunOutcome",
    "AgentRunState",
    "AgentTrace",
    "ApprovalSet",
    "ChatMessage",
    "ChatRequest",
    "ChatResponse",
    "CompiledMessage",
    "CompiledPrompt",
    "EmbeddingRequest",
    "EmbeddingResponse",
    "FetchRequest",
    "FetchResponse",
    "FinancialRequest",
    "FinancialResponse",
    "FinancialRow",
    "FrozenModel",
    "MissingRange",
    "OCRPage",
    "OCRRequest",
    "OCRResponse",
    "PromptAnchor",
    "PromptEntity",
    "PromptEnvelope",
    "PromptEvidence",
    "PromptRequestSnapshot",
    "ProviderCapability",
    "ProviderEstimate",
    "ProviderUsage",
    "RerankHit",
    "RerankRequest",
    "RerankResponse",
    "RunMode",
    "SearchHit",
    "SearchRequest",
    "SearchResponse",
    "TokenUsage",
    "ToolCallState",
    "ToolResultEnvelope",
    "VisionRequest",
    "VisionResponse",
]
