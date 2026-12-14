from __future__ import annotations

import unittest

from finintel_poc03.errors import (
    auth_error_status,
    classify_http_error,
    live_state_after_error,
    retry_decision,
)
from finintel_poc03.models import ErrorCode, LiveState, Platform, PlatformError
from finintel_poc03.monitoring import (
    DEFAULT_RATE_LIMITS,
    RetryExecutor,
    SlidingWindowRateLimiter,
)


class ErrorClassificationTests(unittest.TestCase):
    def test_status_classification(self) -> None:
        self.assertEqual(classify_http_error(401).code, ErrorCode.AUTH_EXPIRED)
        self.assertEqual(classify_http_error(403).code, ErrorCode.PERMISSION_DENIED)
        self.assertEqual(classify_http_error(429, retry_after_s=7).code, ErrorCode.RATE_LIMITED)
        self.assertEqual(classify_http_error(503).code, ErrorCode.PLATFORM_UNAVAILABLE)
        self.assertEqual(classify_http_error(404).code, ErrorCode.CONTENT_DELETED)
        self.assertEqual(classify_http_error(418).code, ErrorCode.SCHEMA_CHANGED)

    def test_auth_expiry_maps_to_rescan_and_unknown_live_state(self) -> None:
        error = PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "expired",
            retryable=False,
        )
        self.assertEqual(auth_error_status(error), (True, "REQUIRE_RESCAN"))
        self.assertEqual(live_state_after_error(error), LiveState.UNKNOWN)

    def test_permission_denial_requires_review_without_rescan_or_offline(self) -> None:
        error = classify_http_error(403)

        self.assertEqual(error.code, ErrorCode.PERMISSION_DENIED)
        self.assertFalse(error.retryable)
        self.assertEqual(auth_error_status(error), (False, "PERMISSION_REVIEW"))
        self.assertEqual(live_state_after_error(error), LiveState.UNKNOWN)

    def test_retry_after_and_backoff(self) -> None:
        rate_error = PlatformError(
            ErrorCode.RATE_LIMITED,
            "limited",
            retryable=True,
            retry_after_s=7,
        )
        decision = retry_decision(rate_error, attempt=1, max_attempts=3)
        self.assertEqual((decision.should_retry, decision.delay_s), (True, 7))
        terminal = PlatformError(ErrorCode.PERMISSION_DENIED, "no", retryable=False)
        self.assertFalse(retry_decision(terminal, attempt=1, max_attempts=3).should_retry)

    def test_retry_executor_uses_retry_after(self) -> None:
        sleeps: list[float] = []
        error = PlatformError(
            ErrorCode.RATE_LIMITED,
            "limited",
            retryable=True,
            retry_after_s=3,
        )
        attempts = 0

        def operation() -> str:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise error
            return "ok"

        executor = RetryExecutor(
            clock=lambda: 0.0,
            sleeper=sleeps.append,
            max_attempts=2,
        )
        self.assertEqual(executor.execute(operation), "ok")
        self.assertEqual(sleeps, [3])

    def test_platform_rate_limit_is_independent(self) -> None:
        bili = SlidingWindowRateLimiter(DEFAULT_RATE_LIMITS[Platform.BILIBILI])
        douyin = SlidingWindowRateLimiter(DEFAULT_RATE_LIMITS[Platform.DOUYIN])
        bili.record(100)
        douyin.record(100)
        self.assertGreater(bili.delay_for(101), 0)
        self.assertGreater(douyin.delay_for(101), 0)
        self.assertGreater(
            douyin.delay_for(101),
            bili.delay_for(101),
        )


if __name__ == "__main__":
    unittest.main()
