"""报告交付与材料诊断分别判断，最终状态由发布事务提交。"""

import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.runtime.states import TaskState
from finintel.timeline.analysis import AnalysisHandler, Plan
from finintel.timeline.summary_view import LOCAL_ASSEMBLY_NOTE, LOCAL_CHAPTER_NOTE, summary_view
from finintel.timeline.transcript_final import FrozenInput, ReplayReport
from finintel.timeline.whole_session import WholeSessionRunner
from test_coverage import line, measure


@pytest.mark.parametrize(
    ("corrected", "notes", "diagnostic"),
    [
        (True, (), False),
        (False, (), True),
        (True, (LOCAL_CHAPTER_NOTE,), True),
        (True, (LOCAL_ASSEMBLY_NOTE,), True),
    ],
)
def test_published_task_matches_summary_even_with_full_audio(
    monkeypatch: pytest.MonkeyPatch,
    corrected: bool,
    notes: tuple[str, ...],
    diagnostic: bool,
) -> None:
    source = line(0, 1000, corrected=corrected)
    coverage = measure([(0, 1000)], [source], [])
    refs = [str(source.anchor_id)]
    report = ReplayReport(
        input_hash="fixture",
        prompt_versions={},
        coverage=coverage,
        timeline=(),
        coverage_notes=(),
        report={
            "title": "主旨",
            "brief": "摘要",
            "brief_anchor_refs": refs,
            "sections": [{"heading": "主题", "text": "正文", "anchor_refs": refs}],
            "limitations": list(notes),
        },
        limitations=notes,
    )
    view = summary_view(report, session_id=coverage.session_id, content_id=coverage.content_id)
    assert view.partial is diagnostic
    assert view.limitations == notes
    assert view.gaps == coverage.gaps

    handler = AnalysisHandler(MagicMock(), MagicMock())
    context = MagicMock()
    plan = Plan(MagicMock(), MagicMock(), coverage.content_id, reproject=report)
    republished = handler.republish(plan, context)
    assert republished.state == TaskState.SUCCESS
    assert republished.publish is not None

    runner = WholeSessionRunner(handler, context, {"session_id": str(coverage.session_id)})
    runner.frozen = FrozenInput(coverage, MagicMock(), MagicMock(), report.input_hash)
    runner.content = coverage.content_id
    monkeypatch.setattr(runner, "_prepare", AsyncMock())
    monkeypatch.setattr(runner, "_timeline", AsyncMock())
    monkeypatch.setattr(runner, "_summary", AsyncMock(return_value=(report, str(uuid4()))))
    outcome = asyncio.run(runner.execute())
    assert outcome.state == TaskState.SUCCESS
    assert outcome.publish is not None
