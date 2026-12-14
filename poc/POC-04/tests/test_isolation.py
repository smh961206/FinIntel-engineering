from __future__ import annotations

import asyncio
import os
from pathlib import Path

from finintel_poc04.audio import write_silent_pcm_wav
from finintel_poc04.isolation import (
    RealtimeIsolationHarness,
    build_simulation_chunks,
    default_fake_provider,
)


def _fixtures(root: Path) -> None:
    regular = write_silent_pcm_wav(root / "regular-source.wav")
    tail = write_silent_pcm_wav(root / "tail-source.wav", duration_ms=10_000)
    for chunk in build_simulation_chunks():
        source = tail.path if chunk.duration_ms == 10_000 else regular.path
        kind = "tail" if chunk.duration_ms == 10_000 else "regular"
        os.link(
            source,
            root / f"session-{chunk.session_id}-{kind}-{chunk.sequence}.wav",
        )


def test_five_sessions_keep_recording_independent_and_no_silent_loss(
    tmp_path: Path,
) -> None:
    async def scenario() -> None:
        _fixtures(tmp_path)
        report = await RealtimeIsolationHarness(provider=default_fake_provider()).run(
            build_simulation_chunks(),
            fixture_root=tmp_path,
            budget_wait_keys={(1, 3)},
        )

        assert report.expected_chunks == report.terminal_chunks == 55
        assert report.completed_chunks == 54
        assert report.explicit_missing_chunks == 1
        assert report.silent_lost_chunks == 0
        assert report.max_global_asr_concurrency <= 8
        assert report.max_global_asr_concurrency > 1
        assert report.max_per_session_asr_concurrency == 2
        assert report.recording_completed_while_ai_budget_waiting
        assert report.out_of_order_chunks > 0
        assert report.late_chunks > 0
        assert report.p95_target_met
        assert len(report.session_reports) == 5
        assert all(session.expected_chunks == 11 for session in report.session_reports)
        assert report.session_reports[0].coverage_ms == 310_000
        assert report.session_reports[4].missing_chunks == 1

        budget_chunk = next(
            item for item in report.outcomes if item.session_id == 1 and item.sequence == 3
        )
        assert budget_chunk.budget_waited
        assert budget_chunk.status == "PROCESSED"

    asyncio.run(scenario())
