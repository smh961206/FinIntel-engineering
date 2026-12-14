"""Five-session recording/ASR isolation harness for FLOW-04 and CAP-05."""

from __future__ import annotations

import asyncio
import math
import time
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from finintel_poc04.audio import inspect_pcm_wav
from finintel_poc04.client import wait_for_retry
from finintel_poc04.models import (
    AsrResult,
    ProviderError,
    ProviderErrorKind,
    SideEffectState,
)


class ChunkState(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: int = Field(ge=1, le=5)
    sequence: int = Field(ge=0)
    start_ms: int = Field(ge=0)
    duration_ms: int = Field(gt=0)
    produced_after_ms: int = Field(ge=0)


class ChunkOutcome(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: int = Field(ge=1, le=5)
    sequence: int = Field(ge=0)
    start_ms: int = Field(ge=0)
    duration_ms: int = Field(gt=0)
    status: str
    attempts: int = Field(ge=0)
    latency_ms: int = Field(ge=0)
    text: str | None = None
    failure_reason: str | None = None
    budget_waited: bool = False


class SessionReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    session_id: int = Field(ge=1, le=5)
    expected_chunks: int = Field(ge=0)
    completed_chunks: int = Field(ge=0)
    missing_chunks: int = Field(ge=0)
    coverage_ms: int = Field(ge=0)
    gaps_ms: tuple[tuple[int, int], ...]
    max_provider_concurrency: int = Field(ge=0)


class IsolationReport(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    mode: str = "mock_only"
    sessions: int = Field(ge=1)
    expected_chunks: int = Field(ge=0)
    terminal_chunks: int = Field(ge=0)
    completed_chunks: int = Field(ge=0)
    explicit_missing_chunks: int = Field(ge=0)
    silent_lost_chunks: int = Field(ge=0)
    max_global_asr_concurrency: int = Field(ge=0)
    max_per_session_asr_concurrency: int = Field(ge=0)
    recording_completed_while_ai_budget_waiting: bool
    out_of_order_chunks: int = Field(ge=0)
    late_chunks: int = Field(ge=0)
    p50_latency_ms: int = Field(ge=0)
    p95_latency_ms: int = Field(ge=0)
    p95_target_ms: int = Field(gt=0)
    p95_target_met: bool
    session_reports: tuple[SessionReport, ...]
    outcomes: tuple[ChunkOutcome, ...]


class RealtimeTranscriber(Protocol):
    async def transcribe(self, wav_path: Path) -> AsrResult: ...


@dataclass(frozen=True, slots=True)
class SimulationPolicy:
    sessions: int = 5
    regular_chunks: int = 10
    regular_chunk_ms: int = 30_000
    tail_chunk_ms: int = 10_000
    global_asr_concurrency: int = 8
    per_session_asr_concurrency: int = 2
    producer_gap_ms: int = 2
    retry_limit: int = 2
    p95_target_ms: int = 90_000


class FakeAsrProvider:
    def __init__(
        self,
        *,
        latencies_ms: dict[tuple[int, int], int],
        fail_once: set[tuple[int, int]] | None = None,
        nonretryable: set[tuple[int, int]] | None = None,
    ) -> None:
        self._latencies = latencies_ms
        self._fail_once = set(fail_once or ())
        self._nonretryable = set(nonretryable or ())
        self._attempts: dict[tuple[int, int], int] = defaultdict(int)
        self._lock = asyncio.Lock()

    async def transcribe(self, wav_path: Path) -> AsrResult:
        key = _parse_fixture_key(wav_path)
        async with self._lock:
            self._attempts[key] += 1
            attempt = self._attempts[key]
        await asyncio.sleep(self._latencies.get(key, 10) / 1000)
        inspection = inspect_pcm_wav(wav_path)
        if key in self._nonretryable:
            raise ProviderError(
                ProviderErrorKind.BAD_REQUEST,
                "synthetic non-retryable ASR failure",
                retryable=False,
                side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
                status_code=400,
            )
        if key in self._fail_once and attempt == 1:
            raise ProviderError(
                ProviderErrorKind.TIMEOUT,
                "synthetic ASR timeout after response header",
                retryable=True,
                side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
                status_code=504,
            )
        return AsrResult(
            request_id=f"fake-{key[0]}-{key[1]}",
            text=f"模拟转写：第{key[0]}场第{key[1]}片",
            duration_ms=inspection.duration_ms,
            source_sha256=inspection.sha256,
            elapsed_ms=self._latencies.get(key, 10),
        )


class RealtimeIsolationHarness:
    def __init__(
        self,
        *,
        provider: RealtimeTranscriber,
        policy: SimulationPolicy | None = None,
    ) -> None:
        self.provider = provider
        self.policy = policy or SimulationPolicy()

    async def run(
        self,
        chunks: Sequence[ChunkState],
        *,
        fixture_root: Path,
        budget_wait_keys: set[tuple[int, int]] | None = None,
    ) -> IsolationReport:
        if len(chunks) != self.policy.sessions * (self.policy.regular_chunks + 1):
            raise ValueError("fixture chunk count does not match the simulation policy")
        budget_wait_keys = set(budget_wait_keys or ())
        global_semaphore = asyncio.Semaphore(self.policy.global_asr_concurrency)
        session_semaphores = {
            session: asyncio.Semaphore(self.policy.per_session_asr_concurrency)
            for session in range(1, self.policy.sessions + 1)
        }
        counters_lock = asyncio.Lock()
        active_global = 0
        active_by_session: dict[int, int] = defaultdict(int)
        max_global = 0
        max_by_session: dict[int, int] = defaultdict(int)
        all_recordings_complete = asyncio.Event()
        budget_release = asyncio.Event()
        budget_wait_started = asyncio.Event()
        latest_completed_by_session: dict[int, int] = defaultdict(lambda: -1)
        late_chunks: set[tuple[int, int]] = set()
        out_of_order_chunks: set[tuple[int, int]] = set()

        async def process(chunk: ChunkState, produced_at: float) -> ChunkOutcome:
            nonlocal active_global, max_global
            key = (chunk.session_id, chunk.sequence)
            budget_waited = False
            if key in budget_wait_keys:
                budget_wait_started.set()
                await budget_release.wait()
                budget_waited = True
            attempts = 0
            failure_reason: str | None = None
            text: str | None = None
            while attempts <= self.policy.retry_limit:
                attempts += 1
                try:
                    async with (
                        session_semaphores[chunk.session_id],
                        global_semaphore,
                    ):
                        async with counters_lock:
                            active_global += 1
                            active_by_session[chunk.session_id] += 1
                            max_global = max(max_global, active_global)
                            max_by_session[chunk.session_id] = max(
                                max_by_session[chunk.session_id],
                                active_by_session[chunk.session_id],
                            )
                        try:
                            result = await self.provider.transcribe(
                                fixture_root / _fixture_name(chunk)
                            )
                        finally:
                            async with counters_lock:
                                active_global -= 1
                                active_by_session[chunk.session_id] -= 1
                    text = result.text
                    failure_reason = None
                    break
                except ProviderError as error:
                    failure_reason = error.kind.value
                    if (
                        not error.retryable
                        or error.side_effect_state == SideEffectState.SENT_RESULT_UNKNOWN
                        or attempts > self.policy.retry_limit
                    ):
                        break
                    await wait_for_retry(error, attempts - 1)
            async with counters_lock:
                previous = latest_completed_by_session[chunk.session_id]
                if previous > chunk.sequence:
                    late_chunks.add(key)
                if previous >= 0 and previous != chunk.sequence - 1:
                    out_of_order_chunks.add(key)
                latest_completed_by_session[chunk.session_id] = max(
                    previous,
                    chunk.sequence,
                )
            return ChunkOutcome(
                session_id=chunk.session_id,
                sequence=chunk.sequence,
                start_ms=chunk.start_ms,
                duration_ms=chunk.duration_ms,
                status="PROCESSED" if text is not None else "MISSING",
                attempts=attempts,
                latency_ms=round((time.monotonic() - produced_at) * 1000),
                text=text,
                failure_reason=failure_reason,
                budget_waited=budget_waited,
            )

        async def produce_session(session_id: int) -> None:
            for chunk in (item for item in chunks if item.session_id == session_id):
                await asyncio.sleep(chunk.produced_after_ms / 1000)
                produced_at = time.monotonic()
                produced_tasks.append(asyncio.create_task(process(chunk, produced_at)))

        produced_tasks: list[asyncio.Task[ChunkOutcome]] = []
        producers = [
            asyncio.create_task(produce_session(session_id))
            for session_id in range(1, self.policy.sessions + 1)
        ]
        await asyncio.gather(*producers)
        all_recordings_complete.set()
        completed_while_budget_waiting = budget_wait_started.is_set()
        budget_release.set()
        outcomes = await asyncio.gather(*produced_tasks)
        completed_while_budget_waiting = (
            completed_while_budget_waiting and all_recordings_complete.is_set()
        )

        latencies = sorted(outcome.latency_ms for outcome in outcomes)
        session_reports = tuple(
            _session_report(
                session_id,
                tuple(outcome for outcome in outcomes if outcome.session_id == session_id),
                max_by_session[session_id],
            )
            for session_id in range(1, self.policy.sessions + 1)
        )
        p95 = _nearest_rank(latencies, 0.95)
        return IsolationReport(
            sessions=self.policy.sessions,
            expected_chunks=len(chunks),
            terminal_chunks=len(outcomes),
            completed_chunks=sum(outcome.status == "PROCESSED" for outcome in outcomes),
            explicit_missing_chunks=sum(outcome.status == "MISSING" for outcome in outcomes),
            silent_lost_chunks=max(0, len(chunks) - len(outcomes)),
            max_global_asr_concurrency=max_global,
            max_per_session_asr_concurrency=max(max_by_session.values(), default=0),
            recording_completed_while_ai_budget_waiting=completed_while_budget_waiting,
            out_of_order_chunks=len(out_of_order_chunks),
            late_chunks=len(late_chunks),
            p50_latency_ms=_nearest_rank(latencies, 0.50),
            p95_latency_ms=p95,
            p95_target_ms=self.policy.p95_target_ms,
            p95_target_met=p95 <= self.policy.p95_target_ms,
            session_reports=session_reports,
            outcomes=tuple(sorted(outcomes, key=lambda item: (item.session_id, item.sequence))),
        )


def build_simulation_chunks(policy: SimulationPolicy | None = None) -> tuple[ChunkState, ...]:
    selected = policy or SimulationPolicy()
    chunks: list[ChunkState] = []
    for session_id in range(1, selected.sessions + 1):
        start_ms = 0
        for sequence in range(selected.regular_chunks + 1):
            duration_ms = (
                selected.tail_chunk_ms
                if sequence == selected.regular_chunks
                else selected.regular_chunk_ms
            )
            wait_ms = selected.producer_gap_ms
            if session_id == 4 and sequence == 4:
                wait_ms = 20
            chunks.append(
                ChunkState(
                    session_id=session_id,
                    sequence=sequence,
                    start_ms=start_ms,
                    duration_ms=duration_ms,
                    produced_after_ms=wait_ms,
                )
            )
            start_ms += duration_ms
    return tuple(chunks)


def default_fake_provider() -> FakeAsrProvider:
    latencies = {
        (session_id, sequence): 25 + ((session_id + sequence) % 4) * 5
        for session_id in range(1, 6)
        for sequence in range(11)
    }
    latencies[(4, 4)] = 250
    return FakeAsrProvider(
        latencies_ms=latencies,
        fail_once={(2, 3)},
        nonretryable={(5, 7)},
    )


def _fixture_name(chunk: ChunkState) -> str:
    kind = "tail" if chunk.duration_ms == 10_000 else "regular"
    return f"session-{chunk.session_id}-{kind}-{chunk.sequence}.wav"


def _parse_fixture_key(path: Path) -> tuple[int, int]:
    parts = path.stem.split("-")
    if len(parts) < 4 or parts[0] != "session":
        raise ValueError(f"unrecognized simulation fixture: {path.name}")
    return int(parts[1]), int(parts[3])


def _session_report(
    session_id: int,
    outcomes: tuple[ChunkOutcome, ...],
    max_concurrency: int,
) -> SessionReport:
    ordered = sorted(outcomes, key=lambda outcome: outcome.sequence)
    gaps: list[tuple[int, int]] = []
    cursor = 0
    coverage_ms = 0
    for outcome in ordered:
        if outcome.status != "PROCESSED":
            continue
        if outcome.start_ms > cursor:
            gaps.append((cursor, outcome.start_ms))
        coverage_ms += outcome.duration_ms
        cursor = max(cursor, outcome.start_ms + outcome.duration_ms)
    return SessionReport(
        session_id=session_id,
        expected_chunks=len(outcomes),
        completed_chunks=sum(outcome.status == "PROCESSED" for outcome in outcomes),
        missing_chunks=sum(outcome.status == "MISSING" for outcome in outcomes),
        coverage_ms=coverage_ms,
        gaps_ms=tuple(gaps),
        max_provider_concurrency=max_concurrency,
    )


def _nearest_rank(values: Sequence[int], percentile: float) -> int:
    if not values:
        return 0
    rank = max(1, math.ceil(percentile * len(values)))
    return values[rank - 1]
