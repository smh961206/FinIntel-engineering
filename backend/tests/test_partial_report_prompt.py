from datetime import UTC, datetime
from uuid import uuid4

import pytest

from finintel.timeline.coverage import Coverage, Line
from finintel.timeline.partial_report import (
    LEGACY_PROMPT_CODE,
    PROMPT_CODE,
    _prompt_code,
    _prompt_envelope,
)


def test_partial_report_prompt_code_keeps_frozen_legacy_tasks() -> None:
    assert _prompt_code(f"{PROMPT_CODE}:1.0.0:live-partial-offline-v1") == PROMPT_CODE
    assert _prompt_code(f"{LEGACY_PROMPT_CODE}:1.0.0:live-partial-offline-v1") == LEGACY_PROMPT_CODE
    with pytest.raises(ValueError, match="提示词版本不可用"):
        _prompt_code("PT-999:1.0.0:live-partial-offline-v1")


def test_partial_report_real_review_envelope_is_deterministic_and_bounded() -> None:
    session, content = uuid4(), uuid4()
    lines = tuple(
        Line(
            anchor_id=uuid4(),
            raw_version_id=uuid4(),
            corrected_version_id=uuid4() if index % 2 else None,
            start_ms=index * 1000,
            end_ms=(index + 1) * 1000,
            precision="segment",
            raw_text=f"原文{index}" * 30,
            text=f"校对稿{index}" * 30,
        )
        for index in range(10)
    )
    now = datetime(2026, 12, 24, tzinfo=UTC)
    coverage = Coverage(
        session_id=session,
        content_id=content,
        ended_at=now,
        sealed_at=now,
        duration_ms=10_000,
        audio_ms=10_000,
        transcribed_ms=9_000,
        corrected_ms=8_000,
        audio_bps=10_000,
        transcribed_bps=9_000,
        corrected_bps=8_000,
        partial=True,
        gaps=(),
        lines=lines,
    )
    first, versions = _prompt_envelope(coverage, content_id=content, as_of=now)
    second, repeated = _prompt_envelope(coverage, content_id=content, as_of=now)
    assert first == second
    assert versions == repeated
    assert len(versions) == 15
    assert first.task_code == "PT-027"
    assert len(first.anchors) == 8
    assert len(first.payload["timeline"]) == 8
    assert all(len(anchor.text) <= 500 for anchor in first.anchors)
    assert first.payload["coverage"]["gap_count"] == 0
