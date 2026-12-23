import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import uuid4

from finintel.config.models import AnalysisPilot
from finintel.runtime.service import TaskDraft
from finintel.timeline.analysis import Plan
from finintel.timeline.coverage import Coverage, Line
from finintel.timeline.edition import compact_envelope
from finintel.timeline.hierarchy import SummaryNode
from finintel.timeline.transcript_final import (
    WORKFLOW,
    FrozenInput,
    analysis_envelope,
    summary_payload,
)
from test_ai_prompts import snapshot


def _line(raw: str, final: str, start: int) -> Line:
    return Line(
        anchor_id=uuid4(),
        raw_version_id=uuid4(),
        corrected_version_id=uuid4() if raw != final else None,
        start_ms=start,
        end_ms=start + 999,
        precision="SEGMENT",
        raw_text=raw,
        text=final,
    )


def _coverage(lines: tuple[Line, ...]) -> Coverage:
    now = datetime(2026, 12, 23, tzinfo=UTC)
    return Coverage(
        session_id=uuid4(),
        content_id=uuid4(),
        ended_at=now,
        sealed_at=now,
        duration_ms=2000,
        audio_ms=2000,
        transcribed_ms=2000,
        corrected_ms=1000,
        audio_bps=10000,
        transcribed_bps=10000,
        corrected_bps=5000,
        partial=False,
        gaps=(),
        lines=lines,
    )


def test_final_summary_receives_adopted_transcript_in_media_order() -> None:
    first = _line("原始错字", "校对后的最终稿", 0)
    second = _line("没有校对稿", "没有校对稿", 1000)
    coverage = _coverage((first, second))

    payload = summary_payload(coverage, ({"entries": [], "coverage_notes": []},), coverage.lines)

    assert payload["final_transcript"] == [
        {"ref": str(first.anchor_id), "text": "校对后的最终稿"},
        {"ref": str(second.anchor_id), "text": "没有校对稿"},
    ]
    assert payload["final_transcript"][0]["text"] != first.raw_text


def test_compact_final_summary_remaps_transcript_without_losing_final_text() -> None:
    first = _line("原始错字", "校对后的最终稿", 0)
    second = _line("原始二稿", "最终二稿", 1000)
    coverage = _coverage((first, second))
    payload = summary_payload(coverage, ({"entries": [], "coverage_notes": []},), coverage.lines)

    compact = compact_envelope(
        analysis_envelope(snapshot("PT-010"), coverage, coverage.lines, payload)
    )

    assert compact.payload["final_transcript"] == [
        {"ref": "s1", "text": "校对后的最终稿"},
        {"ref": "s2", "text": "最终二稿"},
    ]
    assert [item.text for item in compact.anchors] == ["原始错字", "原始二稿"]


def test_final_summary_request_contains_complete_adopted_transcript() -> None:
    line = _line("原始错字", "校对后的最终稿", 0)
    coverage = _coverage((line,))
    rebuild = snapshot("PT-004")
    summary = snapshot("PT-010")
    frozen = FrozenInput(coverage, rebuild, summary, "fixture")
    payload = summary_payload(
        coverage,
        ({"entries": [], "coverage_notes": []},),
        coverage.lines,
    )
    payload.update(edition="综述", corrections={str(line.anchor_id): line.text})
    plan = Plan(
        TaskDraft(
            kind="live.summary",
            queue="batch_analysis",
            workflow_key=WORKFLOW,
            workflow_version="1",
            scope_key=str(coverage.session_id),
            node_id="PT-010",
            semantic_inputs={"code": "PT-010"},
            config_signature="fixture",
            external_side_effects=True,
        ),
        summary,
        coverage.content_id,
        frozen=frozen,
        node=SummaryNode(coverage.lines, payload, True),
    )

    request = asyncio.run(
        plan.request(
            MagicMock(),
            MagicMock(),
            AnalysisPilot(
                session_id=coverage.session_id,
                limit_cny=Decimal("1"),
                max_calls=10,
            ),
        )
    )

    assert request.envelope.payload["final_transcript"] == [{"ref": "s1", "text": "校对后的最终稿"}]
