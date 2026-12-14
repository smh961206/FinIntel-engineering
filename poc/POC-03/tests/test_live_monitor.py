from __future__ import annotations

import asyncio
import unittest
from datetime import UTC, datetime

from finintel_poc03.live_monitor import (
    LiveMonitorAction,
    LiveMonitorPolicy,
    LiveMonitorPoller,
    LivePollMetrics,
    LiveSessionPhase,
    LiveSessionTracker,
)
from finintel_poc03.models import (
    ErrorCode,
    LiveSnapshot,
    LiveState,
    Platform,
    PlatformError,
)


def _snapshot(
    state: LiveState,
    *,
    account_id: str = "douyin-account",
    web_rid: str | None = None,
    provider_session_id: str | None = None,
) -> LiveSnapshot:
    return LiveSnapshot(
        platform=Platform.DOUYIN,
        account_id=account_id,
        web_rid=web_rid,
        state=state,
        observed_at=datetime(2026, 12, 14, 8, 0, tzinfo=UTC),
        started_at=(datetime(2026, 12, 14, 7, 58, tzinfo=UTC) if state == LiveState.LIVE else None),
        provider_session_id=provider_session_id,
        evidence_kind="OFFLINE_FIXTURE",
    )


class LiveSnapshotTests(unittest.TestCase):
    def test_douyin_uid_first_live_status_may_precede_web_rid_binding(self) -> None:
        snapshot = _snapshot(
            LiveState.LIVE,
            provider_session_id="provider-room-1",
        )

        self.assertIsNone(snapshot.web_rid)
        self.assertEqual(snapshot.provider_session_id, "provider-room-1")

    def test_douyin_offline_status_may_omit_web_rid(self) -> None:
        snapshot = _snapshot(LiveState.OFFLINE)

        self.assertIsNone(snapshot.web_rid)


class LiveSessionTrackerTests(unittest.TestCase):
    def test_unknown_does_not_end_active_session(self) -> None:
        tracker = LiveSessionTracker(offline_confirmation_s=120)
        tracker.observe(
            _snapshot(LiveState.LIVE, provider_session_id="session-a"),
            observed_monotonic=0,
        )

        transition = tracker.observe(
            _snapshot(LiveState.UNKNOWN),
            observed_monotonic=30,
        )

        self.assertEqual(transition.action, LiveMonitorAction.SESSION_INTERRUPTED)
        self.assertEqual(transition.phase, LiveSessionPhase.INTERRUPTED)
        self.assertEqual(transition.session_key, "session-a")

    def test_offline_confirmation_requires_continuous_successful_observations(self) -> None:
        tracker = LiveSessionTracker(offline_confirmation_s=120)
        tracker.observe(
            _snapshot(LiveState.LIVE, provider_session_id="session-a"),
            observed_monotonic=0,
        )

        first = tracker.observe(_snapshot(LiveState.OFFLINE), observed_monotonic=10)
        almost = tracker.observe(_snapshot(LiveState.OFFLINE), observed_monotonic=129)
        interrupted = tracker.observe(_snapshot(LiveState.UNKNOWN), observed_monotonic=130)
        restarted = tracker.observe(_snapshot(LiveState.OFFLINE), observed_monotonic=131)
        ended = tracker.observe(_snapshot(LiveState.OFFLINE), observed_monotonic=251)

        self.assertEqual(first.action, LiveMonitorAction.OFFLINE_CONFIRMING)
        self.assertEqual(almost.action, LiveMonitorAction.OFFLINE_CONFIRMING)
        self.assertEqual(interrupted.action, LiveMonitorAction.SESSION_INTERRUPTED)
        self.assertEqual(restarted.offline_elapsed_s, 0)
        self.assertEqual(ended.action, LiveMonitorAction.SESSION_ENDED)
        self.assertEqual(ended.previous_session_key, "session-a")
        self.assertIsNone(ended.session_key)

    def test_provider_session_change_is_not_merged(self) -> None:
        tracker = LiveSessionTracker()
        tracker.observe(
            _snapshot(
                LiveState.LIVE,
                web_rid="same-long-term-web-rid",
                provider_session_id="session-a",
            ),
            observed_monotonic=0,
        )

        transition = tracker.observe(
            _snapshot(
                LiveState.LIVE,
                web_rid="same-long-term-web-rid",
                provider_session_id="session-b",
            ),
            observed_monotonic=30,
        )

        self.assertEqual(transition.action, LiveMonitorAction.SESSION_CHANGED)
        self.assertEqual(transition.previous_session_key, "session-a")
        self.assertEqual(transition.session_key, "session-b")

    def test_short_offline_then_live_resumes_same_session(self) -> None:
        tracker = LiveSessionTracker(offline_confirmation_s=120)
        tracker.observe(
            _snapshot(LiveState.LIVE, provider_session_id="session-a"),
            observed_monotonic=0,
        )
        tracker.observe(_snapshot(LiveState.OFFLINE), observed_monotonic=30)

        transition = tracker.observe(
            _snapshot(LiveState.LIVE, provider_session_id="session-a"),
            observed_monotonic=60,
        )

        self.assertEqual(transition.action, LiveMonitorAction.SESSION_RESUMED)
        self.assertEqual(transition.session_key, "session-a")

    def test_late_observation_is_rejected(self) -> None:
        tracker = LiveSessionTracker()
        tracker.observe(_snapshot(LiveState.OFFLINE), observed_monotonic=10)

        with self.assertRaisesRegex(ValueError, "monotonic order"):
            tracker.observe(
                _snapshot(LiveState.LIVE, provider_session_id="session-a"),
                observed_monotonic=9,
            )


class _SequenceAdapter:
    def __init__(self, responses: list[LiveSnapshot | PlatformError]) -> None:
        self.responses = responses
        self.calls: list[dict[str, object]] = []

    async def get_live_status(
        self,
        account_id: str,
        *,
        room_id: str | None = None,
        web_rid: str | None = None,
    ) -> LiveSnapshot:
        self.calls.append(
            {
                "account_id": account_id,
                "room_id": room_id,
                "web_rid": web_rid,
            }
        )
        response = self.responses.pop(0)
        if isinstance(response, PlatformError):
            raise response
        return response


class LiveMonitorPollerTests(unittest.TestCase):
    def test_default_poll_interval_is_30_seconds(self) -> None:
        self.assertEqual(LiveMonitorPolicy().poll_interval_s, 30)

    def test_platform_errors_map_to_unknown_and_keep_poll_interval(self) -> None:
        adapter = _SequenceAdapter(
            [
                PlatformError(
                    ErrorCode.AUTH_EXPIRED,
                    "expired",
                    retryable=False,
                )
            ]
        )
        times = iter((10.0, 10.1))
        poller = LiveMonitorPoller(
            adapter,
            account_id="account-1",
            clock=lambda: next(times),
        )

        result = asyncio.run(poller.poll_once())

        self.assertEqual(result.transition.provider_state, LiveState.UNKNOWN)
        self.assertEqual(result.transition.action, LiveMonitorAction.STATUS_UNKNOWN)
        self.assertEqual(poller.tracker.phase, LiveSessionPhase.IDLE)
        self.assertGreaterEqual(poller.next_delay_s(result), 30)

    def test_retry_after_can_extend_the_regular_poll_interval(self) -> None:
        adapter = _SequenceAdapter(
            [
                PlatformError(
                    ErrorCode.RATE_LIMITED,
                    "limited",
                    retryable=True,
                    retry_after_s=45,
                )
            ]
        )
        times = iter((0.0, 0.1))
        poller = LiveMonitorPoller(
            adapter,
            account_id="account-1",
            policy=LiveMonitorPolicy(retry_max_s=60),
            clock=lambda: next(times),
        )

        result = asyncio.run(poller.poll_once())

        self.assertEqual(poller.next_delay_s(result), 45)

    def test_single_account_has_at_most_one_poll_in_flight(self) -> None:
        class BlockingAdapter:
            def __init__(self) -> None:
                self.started = asyncio.Event()
                self.release = asyncio.Event()

            async def get_live_status(
                self,
                account_id: str,
                *,
                room_id: str | None = None,
                web_rid: str | None = None,
            ) -> LiveSnapshot:
                self.started.set()
                await self.release.wait()
                return _snapshot(LiveState.OFFLINE)

        async def scenario() -> None:
            adapter = BlockingAdapter()
            times = iter((0.0, 0.05))
            poller = LiveMonitorPoller(
                adapter,
                account_id="account-1",
                clock=lambda: next(times),
            )
            first = asyncio.create_task(poller.poll_once())
            await adapter.started.wait()
            with self.assertRaisesRegex(RuntimeError, "already in flight"):
                await poller.poll_once()
            adapter.release.set()
            await first

        asyncio.run(scenario())

    def test_metrics_use_nearest_rank_p95(self) -> None:
        metrics = LivePollMetrics()
        for latency in range(1, 101):
            metrics.record(float(latency))

        self.assertEqual(metrics.p95_ms, 95.0)


if __name__ == "__main__":
    unittest.main()
