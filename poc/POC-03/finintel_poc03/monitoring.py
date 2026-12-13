from __future__ import annotations

import os
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol, TypeVar

from .errors import retry_decision
from .models import Platform, PlatformError, PublicationPage, StrictModel

T = TypeVar("T")


@dataclass(frozen=True)
class RateLimitPolicy:
    platform: Platform
    max_requests: int
    window_s: float
    min_interval_s: float
    max_concurrency: int


DEFAULT_RATE_LIMITS: dict[Platform, RateLimitPolicy] = {
    Platform.BILIBILI: RateLimitPolicy(Platform.BILIBILI, 10, 60, 2.0, 1),
    Platform.DOUYIN: RateLimitPolicy(Platform.DOUYIN, 6, 60, 5.0, 1),
}


class SlidingWindowRateLimiter:
    def __init__(self, policy: RateLimitPolicy) -> None:
        self.policy = policy
        self._events: deque[float] = deque()
        self._last_request_at: float | None = None

    def _trim(self, now: float) -> None:
        cutoff = now - self.policy.window_s
        while self._events and self._events[0] <= cutoff:
            self._events.popleft()

    def delay_for(self, now: float) -> float:
        self._trim(now)
        delay = 0.0
        if self._last_request_at is not None:
            delay = max(
                delay,
                self._last_request_at + self.policy.min_interval_s - now,
            )
        if len(self._events) >= self.policy.max_requests:
            delay = max(delay, self._events[0] + self.policy.window_s - now)
        return max(delay, 0.0)

    def record(self, now: float) -> None:
        delay = self.delay_for(now)
        if delay > 0:
            raise ValueError(f"rate limit requires waiting {delay:.3f}s")
        self._events.append(now)
        self._last_request_at = now


class RetryExecutor:
    def __init__(
        self,
        *,
        clock: Callable[[], float] = time.monotonic,
        sleeper: Callable[[float], None] = time.sleep,
        max_attempts: int = 4,
    ) -> None:
        self.clock = clock
        self.sleeper = sleeper
        self.max_attempts = max_attempts
        self.sleep_history: list[float] = []

    def execute(self, operation: Callable[[], T]) -> T:
        for attempt in range(1, self.max_attempts + 1):
            try:
                return operation()
            except PlatformError as error:
                decision = retry_decision(
                    error,
                    attempt=attempt,
                    max_attempts=self.max_attempts,
                )
                if not decision.should_retry:
                    raise
                self.sleep_history.append(decision.delay_s)
                self.sleeper(decision.delay_s)
        raise AssertionError("retry loop exhausted without result")


class CursorRecord(StrictModel):
    platform: Platform
    account_id: str
    cursor: str | None = None
    seen_publication_ids: tuple[str, ...] = ()
    schema_version: str = "1"
    committed_at: datetime


class CursorCommitToken(StrictModel):
    token: str
    page_observed_at: datetime


@dataclass(frozen=True)
class PollProposal:
    page: PublicationPage
    new_publication_ids: tuple[str, ...]
    next_seen_ids: tuple[str, ...]
    commit_token: CursorCommitToken


class CursorStore:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)

    def _path(self, platform: Platform, account_id: str) -> Path:
        safe_account = "".join(ch for ch in account_id if ch.isalnum() or ch in "-_")
        return self.root / f"{platform.value}-{safe_account}.cursor.json"

    def load(self, platform: Platform, account_id: str) -> CursorRecord | None:
        path = self._path(platform, account_id)
        if not path.exists():
            return None
        return CursorRecord.model_validate_json(path.read_text(encoding="utf-8"))

    def save(self, record: CursorRecord) -> None:
        path = self._path(record.platform, record.account_id)
        temporary = path.with_suffix(".tmp")
        temporary.write_text(record.model_dump_json(indent=2) + "\n", encoding="utf-8")
        os.replace(temporary, path)


class MonitorCursor:
    """Cursor advances only through an explicit commit after a complete poll."""

    def __init__(
        self,
        store: CursorStore,
        platform: Platform,
        account_id: str,
    ) -> None:
        self.store = store
        self.platform = platform
        self.account_id = account_id
        self._pending_token: str | None = None

    def propose(self, page: PublicationPage) -> PollProposal:
        current = self.store.load(self.platform, self.account_id)
        seen = set(current.seen_publication_ids if current else ())
        page_ids = {item.publication_id for item in page.items}
        new_ids = tuple(
            item.publication_id
            for item in page.items
            if item.publication_id not in seen and not item.pinned
        )
        next_seen = tuple(sorted(seen | page_ids))
        token = CursorCommitToken(
            token=f"{page.platform.value}:{page.observed_at.isoformat()}:{page.next_cursor}",
            page_observed_at=page.observed_at,
        )
        self._pending_token = token.token
        return PollProposal(page, new_ids, next_seen, token)

    def commit(self, proposal: PollProposal) -> CursorRecord:
        if self._pending_token != proposal.commit_token.token:
            raise ValueError("cursor commit token is stale or was not proposed")
        record = CursorRecord(
            platform=self.platform,
            account_id=self.account_id,
            cursor=proposal.page.next_cursor,
            seen_publication_ids=proposal.next_seen_ids,
            schema_version=proposal.page.schema_version,
            committed_at=datetime.now(UTC),
        )
        self.store.save(record)
        self._pending_token = None
        return record

    def establish_baseline(self, page: PublicationPage) -> CursorRecord:
        proposal = self.propose(page)
        return self.commit(proposal)


class TransportCall(Protocol):
    def __call__(self) -> dict[str, Any]: ...
