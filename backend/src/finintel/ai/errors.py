"""Stable AI runtime failures.

The exceptions deliberately carry no provider payloads or credentials.  Callers
persist only structured codes and bounded diagnostics.
"""

from __future__ import annotations

from enum import StrEnum

from finintel.runtime.errors import RuntimeErrorBase


class FailureStage(StrEnum):
    BEFORE_SEND = "before_send"
    AFTER_SEND = "after_send"


class AIError(RuntimeErrorBase):
    code = "AI_RUNTIME_ERROR"
    retryable = False


class PromptNotFound(AIError):
    code = "PROMPT_NOT_FOUND"
    http_status = 404


class PromptNotPublished(AIError):
    code = "PROMPT_NOT_PUBLISHED"


class PromptVariableError(AIError):
    code = "PROMPT_VARIABLE_INVALID"
    http_status = 422


class PromptTemplateUnsafe(AIError):
    code = "PROMPT_TEMPLATE_UNSAFE"
    http_status = 422


class StrictJSONError(AIError):
    code = "STRICT_JSON_INVALID"
    http_status = 422


class SchemaValidationError(AIError):
    code = "OUTPUT_SCHEMA_INVALID"
    http_status = 422


class SemanticValidationError(AIError):
    code = "OUTPUT_SEMANTIC_INVALID"
    http_status = 422


class ProviderNotFound(AIError):
    code = "PROVIDER_NOT_FOUND"


class ProviderCapabilityUnavailable(AIError):
    code = "PROVIDER_CAPABILITY_UNAVAILABLE"
    retryable = True


class ProviderPOCRequired(AIError):
    code = "PROVIDER_POC_REQUIRED"


class ProviderPriceUnknown(AIError):
    code = "PROVIDER_PRICE_UNKNOWN"


class ProviderCallError(AIError):
    def __init__(
        self,
        code: str,
        message: str,
        *,
        stage: FailureStage,
        retryable: bool,
        cost_unknown: bool = False,
        retry_after_seconds: float | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.stage = stage
        self.retryable = retryable
        self.cost_unknown = cost_unknown
        self.retry_after_seconds = retry_after_seconds


class BudgetAdmissionRejected(AIError):
    code = "BUDGET_WAITING"
    retryable = True


class ToolDenied(AIError):
    code = "TOOL_DENIED"
    http_status = 403


class ToolNotRegistered(ToolDenied):
    code = "TOOL_NOT_REGISTERED"


class ToolInputInvalid(AIError):
    code = "TOOL_INPUT_INVALID"
    http_status = 422


class ToolCapabilityUnavailable(AIError):
    code = "TOOL_CAPABILITY_UNAVAILABLE"
    retryable = True


class ToolBudgetRejected(AIError):
    code = "TOOL_BUDGET_WAITING"
    retryable = True


class AgentLimitExceeded(AIError):
    code = "AGENT_LIMIT_EXCEEDED"


class AgentCancelled(AIError):
    code = "AGENT_CANCELLED"


class AgentUnknownExternalEffect(AIError):
    code = "AGENT_UNKNOWN_EXTERNAL_EFFECT"
    retryable = True


class StaleResult(AIError):
    code = "STALE_AI_RESULT"


class ResultVersionConflict(AIError):
    code = "RESULT_VERSION_CONFLICT"


__all__ = [
    "AIError",
    "AgentCancelled",
    "AgentLimitExceeded",
    "AgentUnknownExternalEffect",
    "BudgetAdmissionRejected",
    "FailureStage",
    "PromptNotFound",
    "PromptNotPublished",
    "PromptTemplateUnsafe",
    "PromptVariableError",
    "ProviderCallError",
    "ProviderCapabilityUnavailable",
    "ProviderNotFound",
    "ProviderPOCRequired",
    "ProviderPriceUnknown",
    "ResultVersionConflict",
    "SchemaValidationError",
    "SemanticValidationError",
    "StaleResult",
    "StrictJSONError",
    "ToolBudgetRejected",
    "ToolCapabilityUnavailable",
    "ToolDenied",
    "ToolInputInvalid",
    "ToolNotRegistered",
]
