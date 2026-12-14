from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol

from .errors import retry_decision
from .models import LiveSnapshot, LiveState, PlatformError


class LiveSessionPhase(StrEnum):
    IDLE = "IDLE"
    ACTIVE = "ACTIVE"
    INTERRUPTED = "INTERRUPTED"


class LiveMonitorAction(StrEnum):
    WAITING = "WAITING"
    LIVE_DETECTED = "LIVE_DETECTED"
    LIVE_OBSERVED = "LIVE_OBSERVED"
    SESSION_RESUMED = "SESSION_RESUMED"
    SESSION_CHANGED = "SESSION_CHANGED"
    OFFLINE_CONFIRMING = "OFFLINE_CONFIRMING"
    SESSION_ENDED = "SESSION_ENDED"
    STATUS_UNKNOWN = "STATUS_UNKNOWN"
    SESSION_INTERRUPTED = "SESSION_INTERRUPTED"


@dataclass(frozen=True)
class LiveMonitorPolicy:
    poll_interval_s: float = 30.0
    offline_confirmation_s: float = 120.0
    retry_base_s: float = 2.0
    retry_max_s: float = 30.0

    def __post_init__(self) -> None:
        values = (
            self.poll_interval_s,
            self.offline_confirmation_s,
            self.retry_base_s,
            self.retry_max_s,
        )
        if any(not math.isfinite(value) or value <= 0 for value in values):
            raise ValueError("live monitor durations must be finite and positive")
        if self.retry_max_s < self.retry_base_s:
            raise ValueError("retry_max_s must be greater than or equal to retry_base_s")


@dataclass(frozen=True)
class LiveSessionTransition:
    action: LiveMonitorAction
    provider_state: LiveState
    phase: LiveSessionPhase
    session_key: str | None
    previous_session_key: str | None = None
    offline_elapsed_s: float = 0.0


def _session_key(snapshot: LiveSnapshot) -> str:
    return (
        snapshot.provider_session_id or snapshot.room_id or snapshot.web_rid or snapshot.account_id
    )


class LiveSessionTracker:
    """Separate platform observations from the recording session lifecycle."""

    def __init__(self, offline_confirmation_s: float = 120.0) -> None:
        if offline_confirmation_s <= 0:
            raise ValueError("offline_confirmation_s must be positive")
        self.offline_confirmation_s = offline_confirmation_s
        self.phase = LiveSessionPhase.IDLE
        self.session_key: str | None = None
        self._offline_since: float | None = None
        self._last_observed_monotonic: float | None = None

    def _advance_clock(self, observed_monotonic: float) -> None:
        if not math.isfinite(observed_monotonic):
            raise ValueError("observed_monotonic must be finite")
        if (
            self._last_observed_monotonic is not None
            and observed_monotonic < self._last_observed_monotonic
        ):
            raise ValueError("live observations must arrive in monotonic order")
        self._last_observed_monotonic = observed_monotonic

    def _start_session(self, key: str) -> None:
        self.session_key = key
        self.phase = LiveSessionPhase.ACTIVE
        self._offline_since = None

    def _observe_unknown(self) -> LiveSessionTransition:
        self._offline_since = None
        if self.session_key is None:
            self.phase = LiveSessionPhase.IDLE
            action = LiveMonitorAction.STATUS_UNKNOWN
        else:
            self.phase = LiveSessionPhase.INTERRUPTED
            action = LiveMonitorAction.SESSION_INTERRUPTED
        return LiveSessionTransition(
            action=action,
            provider_state=LiveState.UNKNOWN,
            phase=self.phase,
            session_key=self.session_key,
        )

    def observe(
        self,
        snapshot: LiveSnapshot,
        *,
        observed_monotonic: float,
    ) -> LiveSessionTransition:
        self._advance_clock(observed_monotonic)
        if snapshot.state == LiveState.LIVE:
            incoming_key = _session_key(snapshot)
            previous_key = self.session_key
            if previous_key is None:
                self._start_session(incoming_key)
                action = LiveMonitorAction.LIVE_DETECTED
            elif incoming_key != previous_key:
                self._start_session(incoming_key)
                action = LiveMonitorAction.SESSION_CHANGED
            else:
                was_interrupted = self.phase == LiveSessionPhase.INTERRUPTED
                self.phase = LiveSessionPhase.ACTIVE
                self._offline_since = None
                action = (
                    LiveMonitorAction.SESSION_RESUMED
                    if was_interrupted
                    else LiveMonitorAction.LIVE_OBSERVED
                )
            return LiveSessionTransition(
                action=action,
                provider_state=snapshot.state,
                phase=self.phase,
                session_key=self.session_key,
                previous_session_key=(previous_key if previous_key != self.session_key else None),
            )

        if snapshot.state == LiveState.UNKNOWN:
            return self._observe_unknown()

        if self.session_key is None:
            self._offline_since = None
            return LiveSessionTransition(
                action=LiveMonitorAction.WAITING,
                provider_state=snapshot.state,
                phase=self.phase,
                session_key=None,
            )
        if self._offline_since is None:
            self._offline_since = observed_monotonic
        elapsed_s = max(0.0, observed_monotonic - self._offline_since)
        if elapsed_s < self.offline_confirmation_s:
            self.phase = LiveSessionPhase.INTERRUPTED
            return LiveSessionTransition(
                action=LiveMonitorAction.OFFLINE_CONFIRMING,
                provider_state=snapshot.state,
                phase=self.phase,
                session_key=self.session_key,
                offline_elapsed_s=elapsed_s,
            )
        ended_key = self.session_key
        self.session_key = None
        self.phase = LiveSessionPhase.IDLE
        self._offline_since = None
        return LiveSessionTransition(
            action=LiveMonitorAction.SESSION_ENDED,
            provider_state=snapshot.state,
            phase=self.phase,
            session_key=None,
            previous_session_key=ended_key,
            offline_elapsed_s=elapsed_s,
        )

    def observe_unknown(self, *, observed_monotonic: float) -> LiveSessionTransition:
        self._advance_clock(observed_monotonic)
        return self._observe_unknown()


class LiveStatusProvider(Protocol):
    async def get_live_status(
        self,
        account_id: str,
        *,
        room_id: str | None = None,
        web_rid: str | None = None,
    ) -> LiveSnapshot: ...


@dataclass
class LivePollMetrics:
    status_latencies_ms: list[float] = field(default_factory=list)

    def record(self, latency_ms: float) -> None:
        if not math.isfinite(latency_ms) or latency_ms < 0:
            raise ValueError("latency_ms must be finite and non-negative")
        self.status_latencies_ms.append(latency_ms)

    def percentile_ms(self, percentile: float) -> float | None:
        if not 0 < percentile <= 100:
            raise ValueError("percentile must be in (0, 100]")
        if not self.status_latencies_ms:
            return None
        ordered = sorted(self.status_latencies_ms)
        index = max(0, math.ceil(percentile / 100 * len(ordered)) - 1)
        return ordered[index]

    @property
    def p95_ms(self) -> float | None:
        return self.percentile_ms(95)


@dataclass(frozen=True)
class LivePollResult:
    snapshot: LiveSnapshot | None
    transition: LiveSessionTransition
    latency_ms: float
    error: PlatformError | None = None


class LiveMonitorPoller:
    """Poll one account at most once at a time and preserve unknown on failures."""

    def __init__(
        self,
        adapter: LiveStatusProvider,
        *,
        account_id: str,
        room_id: str | None = None,
        web_rid: str | None = None,
        policy: LiveMonitorPolicy | None = None,
        clock: Callable[[], float] = time.monotonic,
        tracker: LiveSessionTracker | None = None,
        metrics: LivePollMetrics | None = None,
    ) -> None:
        self.adapter = adapter
        self.account_id = account_id
        self.room_id = room_id
        self.web_rid = web_rid
        self.policy = policy or LiveMonitorPolicy()
        self.clock = clock
        self.tracker = tracker or LiveSessionTracker(self.policy.offline_confirmation_s)
        self.metrics = metrics or LivePollMetrics()
        self._in_flight = False
        self._error_attempt = 0

    async def poll_once(self) -> LivePollResult:
        if self._in_flight:
            raise RuntimeError("live status poll is already in flight for this account")
        self._in_flight = True
        started = self.clock()
        try:
            try:
                snapshot = await self.adapter.get_live_status(
                    self.account_id,
                    room_id=self.room_id,
                    web_rid=self.web_rid,
                )
            except PlatformError as error:
                completed = self.clock()
                self._error_attempt += 1
                latency_ms = max(0.0, (completed - started) * 1000)
                self.metrics.record(latency_ms)
                transition = self.tracker.observe_unknown(observed_monotonic=completed)
                return LivePollResult(
                    snapshot=None,
                    transition=transition,
                    latency_ms=latency_ms,
                    error=error,
                )
            completed = self.clock()
            self._error_attempt = 0
            latency_ms = max(0.0, (completed - started) * 1000)
            self.metrics.record(latency_ms)
            transition = self.tracker.observe(
                snapshot,
                observed_monotonic=completed,
            )
            return LivePollResult(
                snapshot=snapshot,
                transition=transition,
                latency_ms=latency_ms,
            )
        finally:
            self._in_flight = False

    def next_delay_s(self, result: LivePollResult) -> float:
        if result.error is None:
            return self.policy.poll_interval_s
        decision = retry_decision(
            result.error,
            attempt=self._error_attempt,
            max_attempts=4,
            base_delay_s=self.policy.retry_base_s,
            max_delay_s=self.policy.retry_max_s,
        )
        return max(self.policy.poll_interval_s, decision.delay_s)
