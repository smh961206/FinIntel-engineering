from __future__ import annotations

from dataclasses import dataclass

from .models import ErrorCode, LiveState, PlatformError


def classify_http_error(
    status_code: int,
    *,
    provider_code: str | None = None,
    retry_after_s: float | None = None,
    trace_id: str | None = None,
) -> PlatformError:
    normalized = (provider_code or "").upper()
    if status_code == 401 or normalized in {"AUTH_EXPIRED", "TOKEN_EXPIRED", "-101"}:
        return PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "authorization expired",
            retryable=False,
            trace_id=trace_id,
        )
    if status_code == 403 or normalized in {"PERMISSION_DENIED", "FORBIDDEN"}:
        return PlatformError(
            ErrorCode.PERMISSION_DENIED,
            "permission denied",
            retryable=False,
            trace_id=trace_id,
        )
    if status_code == 429:
        return PlatformError(
            ErrorCode.RATE_LIMITED,
            "platform rate limit",
            retryable=True,
            retry_after_s=retry_after_s,
            trace_id=trace_id,
        )
    if status_code in {404, 410}:
        return PlatformError(
            ErrorCode.CONTENT_DELETED,
            "content is unavailable",
            retryable=False,
            trace_id=trace_id,
        )
    if status_code >= 500:
        return PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            "platform temporarily unavailable",
            retryable=True,
            retry_after_s=retry_after_s,
            trace_id=trace_id,
        )
    if status_code in {408, 425}:
        return PlatformError(
            ErrorCode.NETWORK_ERROR,
            "network request failed",
            retryable=True,
            retry_after_s=retry_after_s,
            trace_id=trace_id,
        )
    return PlatformError(
        ErrorCode.SCHEMA_CHANGED,
        "unexpected platform response",
        retryable=False,
        trace_id=trace_id,
    )


def auth_error_status(error: PlatformError) -> tuple[bool, str]:
    if error.code == ErrorCode.AUTH_EXPIRED:
        return True, "REQUIRE_RESCAN"
    if error.code == ErrorCode.PERMISSION_DENIED:
        return False, "PERMISSION_REVIEW"
    return False, "ERROR_REVIEW"


def live_state_after_error(error: PlatformError) -> LiveState:
    if error.code == ErrorCode.CONTENT_DELETED:
        return LiveState.OFFLINE
    return LiveState.UNKNOWN


@dataclass(frozen=True)
class RetryDecision:
    should_retry: bool
    delay_s: float
    reason: str


def retry_decision(
    error: PlatformError,
    *,
    attempt: int,
    max_attempts: int,
    base_delay_s: float = 1.0,
    max_delay_s: float = 30.0,
) -> RetryDecision:
    if attempt >= max_attempts or not error.retryable:
        return RetryDecision(False, 0.0, "terminal")
    if error.retry_after_s is not None:
        return RetryDecision(
            True,
            min(max(error.retry_after_s, 0.0), max_delay_s),
            "retry_after",
        )
    delay = min(base_delay_s * (2 ** max(attempt - 1, 0)), max_delay_s)
    return RetryDecision(True, delay, "exponential_backoff")
