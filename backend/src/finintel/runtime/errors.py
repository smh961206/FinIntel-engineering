"""Runtime-specific exceptions mapped to stable API problem codes."""

from __future__ import annotations


class RuntimeErrorBase(Exception):
    """Base class for expected runtime failures."""

    code = "RUNTIME_ERROR"
    http_status = 409
    retryable = False


class TaskNotFound(RuntimeErrorBase):
    code = "TASK_NOT_FOUND"
    http_status = 404


class AttemptNotFound(RuntimeErrorBase):
    code = "ATTEMPT_NOT_FOUND"
    http_status = 404


class InvalidTaskTransition(RuntimeErrorBase):
    code = "INVALID_TASK_TRANSITION"


class InvalidAttemptTransition(RuntimeErrorBase):
    code = "INVALID_ATTEMPT_TRANSITION"


class StaleDispatchGeneration(RuntimeErrorBase):
    code = "STALE_DISPATCH_GENERATION"


class StaleFence(RuntimeErrorBase):
    code = "STALE_FENCE"


class LeaseExpired(RuntimeErrorBase):
    code = "LEASE_EXPIRED"


class TaskControlRevoked(RuntimeErrorBase):
    code = "TASK_CONTROL_REVOKED"


class DependencyNotReady(RuntimeErrorBase):
    code = "DEPENDENCY_NOT_READY"
    retryable = True


class MissingRuntimeConfiguration(RuntimeErrorBase):
    code = "MISSING_RUNTIME_CONFIGURATION"
    http_status = 422


class InvalidTaskInput(RuntimeErrorBase):
    code = "INVALID_TASK_INPUT"
    http_status = 422


class RerunNotAllowed(RuntimeErrorBase):
    code = "RERUN_NOT_ALLOWED"


class IdempotencyConflict(RuntimeErrorBase):
    code = "IDEMPOTENCY_CONFLICT"


class UnknownExternalSideEffect(RuntimeErrorBase):
    code = "UNKNOWN_EXTERNAL_SIDE_EFFECT"


class TaskSuperseded(RuntimeErrorBase):
    """冻结输入已过期。修复轮发送前过期时，前一轮可能已结算。"""

    code = "TASK_SUPERSEDED"

    def __init__(self, reason: str, *, confirmed: bool = False) -> None:
        super().__init__(reason)
        self.confirmed = confirmed


class UnsupportedEventTopic(RuntimeErrorBase):
    code = "UNSUPPORTED_EVENT_TOPIC"
    http_status = 422


__all__ = [
    "AttemptNotFound",
    "DependencyNotReady",
    "IdempotencyConflict",
    "InvalidAttemptTransition",
    "InvalidTaskInput",
    "InvalidTaskTransition",
    "LeaseExpired",
    "MissingRuntimeConfiguration",
    "RerunNotAllowed",
    "RuntimeErrorBase",
    "StaleDispatchGeneration",
    "StaleFence",
    "TaskControlRevoked",
    "TaskNotFound",
    "TaskSuperseded",
    "UnknownExternalSideEffect",
    "UnsupportedEventTopic",
]
