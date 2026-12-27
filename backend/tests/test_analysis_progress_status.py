import asyncio
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.config.models import AnalysisPilot
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.progress import (
    LiveAnalysisProgress,
    _apply_summary_task,
    _current_summary,
    _summary_task,
    read_progress,
    summary_status,
)
from finintel.timeline.summary_view import (
    LOCAL_ASSEMBLY_NOTE,
    LOCAL_CHAPTER_NOTE,
    LiveTranscriptSummary,
)
from finintel.timeline.transcript_final import WORKFLOW, TranscriptUnavailable
from test_coverage import gap, measure


def _progress() -> LiveAnalysisProgress:
    return LiveAnalysisProgress(
        audio_bps=None,
        transcript_bps=None,
        correction_bps=None,
        timeline_bps=None,
    )


def _report(
    task: UUID, partial: bool, session: UUID | None = None, content: UUID | None = None
) -> LiveTranscriptSummary:
    anchor = uuid4()
    block = {"heading": "标题", "text": "正文", "anchor_ids": [anchor]}
    return LiveTranscriptSummary.model_validate(
        {
            "session_id": session or uuid4(),
            "content_id": content or uuid4(),
            "task_id": task,
            "version": "fixture",
            "partial": partial,
            "simulated": False,
            "title": "整场总结",
            "brief": block,
            "sections": [block],
            "citations": [
                {
                    "anchor_id": anchor,
                    "raw_version_id": uuid4(),
                    "corrected_version_id": None,
                    "start_ms": 0,
                    "end_ms": 1000,
                    "precision": "segment",
                    "raw_text": "正文",
                    "text": "正文",
                }
            ],
            "gaps": [],
            "transcribed_bps": 8700,
            "limitations": [],
        }
    )


def _published_row(
    task: UUID, partial: bool, session: UUID, content: UUID
) -> tuple[dict[str, Any], dict[str, Any], bool]:
    report = _report(task, partial, session, content)
    snapshot = measure(
        [(0, 1000)],
        list(report.citations),
        [gap(1000, 1500)] if partial else [],
        extent=1500 if partial else 1000,
    ).model_copy(update={"session_id": session, "content_id": content})
    view = report.model_copy(
        update={"transcribed_bps": snapshot.transcribed_bps, "gaps": snapshot.gaps}
    )
    return view.model_dump(mode="json"), snapshot.model_dump(mode="json"), False


@pytest.mark.parametrize(
    ("state", "published_partial", "expected", "message"),
    [
        ("RUNNING", None, "PROCESSING", "正在生成分章和整场总结…"),
        ("RUNNING", False, "PROCESSING", "正在生成分章和整场总结…"),
        ("WAITING_BUDGET", None, "WAITING", "等待可用预算。"),
        ("SUCCESS", None, "WAITING", "分章结果已保存，正在等待整场汇编与发布。"),
        (
            "PARTIAL_SUCCESS",
            False,
            "READY",
            "整场总结已生成。",
        ),
        (
            "SUCCESS",
            True,
            "READY",
            "整场总结已生成。",
        ),
        ("SUCCESS", False, "READY", "整场总结已生成。"),
        ("CANCELLED", None, "CANCELLED", "总结任务已取消。"),
    ],
)
def test_summary_state_distinguishes_active_work_from_assembled_report(
    state: str, published_partial: bool | None, expected: str, message: str
) -> None:
    view = _progress()
    task_id = uuid4()

    report = _report(task_id, published_partial) if published_partial is not None else None
    _apply_summary_task(view, (task_id, state, None, None), report)

    assert view.task_id == task_id
    assert view.summary_state == expected
    assert view.summary_message == message
    assert "重建整场主题" not in view.summary_message


def test_summary_task_query_excludes_final_timeline_and_prefers_active_work() -> None:
    active = (uuid4(), "RUNNING", None, "chapters")

    class Result:
        def first(self) -> tuple[UUID, str, None, str]:
            return active

    db = AsyncMock()
    db.execute.return_value = Result()

    assert asyncio.run(_summary_task(db, uuid4())) == active
    assert db.execute.await_count == 1
    statement = db.execute.await_args.args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(statement.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "live.summary" in sql
    assert "'PT-004' THEN 'legacy.final_timeline'" in sql
    assert "'PT-010' THEN 'live.summary'" in sql
    assert "'live.analysis'" in sql
    assert "tasks.state IN" in sql
    assert "unknown_external_side_effect" in sql


def test_summary_progress_reads_only_current_report_and_discloses_local_fallback() -> None:
    session, content, task_id = uuid4(), uuid4(), uuid4()
    db = AsyncMock()
    published = MagicMock()
    raw, coverage, simulated = _published_row(task_id, True, session, content)
    raw["limitations"] = [LOCAL_CHAPTER_NOTE, "未受信任的模型备注", LOCAL_ASSEMBLY_NOTE]
    published.first.return_value = (raw, coverage, simulated)
    db.execute.side_effect = [[], published]
    with patch(
        "finintel.timeline.progress._summary_task",
        AsyncMock(return_value=(task_id, "PARTIAL_SUCCESS", None, "overview")),
    ):
        view = asyncio.run(read_progress(db, session, content))
    assert view.summary_state == "READY"
    assert view.task_id == task_id
    assert view.summary_message == "整场总结已生成。" + LOCAL_CHAPTER_NOTE + LOCAL_ASSEMBLY_NOTE
    query = db.execute.await_args_list[1].args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert f"{WORKFLOW}:{session}" in sql
    assert "live_transcript" in sql
    assert "origin = 'ai'" in sql
    assert "result_version_ids" in sql
    assert "jsonb_build_array" in sql
    assert str(task_id) in sql
    assert "simulated" in sql
    assert "document_versions.document_id = finintel.documents.id" in sql


def test_final_plan_treats_unavailable_transcript_as_terminal_input_gap() -> None:
    session = uuid4()
    stack = MagicMock()
    handler = AnalysisHandler(
        stack,
        AnalysisPilot(session_id=session, limit_cny=Decimal("1"), max_calls=10),
    )
    context = MagicMock()
    db = MagicMock()
    db.scalar = AsyncMock(return_value="CLOSED")
    context.__aenter__ = AsyncMock(return_value=db)
    context.__aexit__ = AsyncMock(return_value=False)
    stack.runtime.database.session.return_value = context

    with (
        patch.object(handler, "allowed", return_value=uuid4()),
        patch.object(handler, "report_snapshots", return_value=(MagicMock(), MagicMock())),
        patch(
            "finintel.timeline.analysis.freeze_report",
            AsyncMock(side_effect=TranscriptUnavailable("缺少可信逐字稿")),
        ),
    ):
        assert asyncio.run(handler.plan(live=False)) is None


def test_new_stage_does_not_claim_previous_published_report() -> None:
    view = _progress()
    task = uuid4()
    _apply_summary_task(view, (task, "PARTIAL_SUCCESS", None, "chapters"), _report(uuid4(), False))
    assert view.summary_state == "WAITING"
    published = _progress()
    _apply_summary_task(published, (task, "PARTIAL_SUCCESS", None, "overview"), _report(task, True))
    assert published.summary_state == "READY"


def test_summary_waiting_on_reconciliation_is_not_an_automatic_retry() -> None:
    view = _progress()
    summary_status(view, "RETRY_WAITING", "unknown_external_side_effect")
    assert view.summary_state == "WAITING"
    assert "不会自动重发" in view.summary_message


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("PENDING", "QUEUE"),
        ("QUEUED", "QUEUE"),
        ("WAITING_AUTH", "AUTH"),
        ("WAITING_BUDGET", "BUDGET"),
        ("WAITING_DEPENDENCY", "DEPENDENCY"),
        ("RETRY_WAITING", "RETRY"),
    ],
)
def test_summary_wait_reasons(state: str, reason: str) -> None:
    view = _progress()
    summary_status(view, state, None)
    assert view.summary_state == "WAITING"
    assert view.summary_wait_reason == reason


def test_hidden_summary_does_not_change_report_status_or_expose_an_old_task() -> None:
    session, content, task_id = uuid4(), uuid4(), uuid4()
    db = AsyncMock()
    published = MagicMock()
    published.first.return_value = _published_row(task_id, False, session, content)
    db.execute.side_effect = [[], published]
    db.scalar.return_value = None
    with patch(
        "finintel.timeline.progress._summary_task",
        AsyncMock(return_value=(task_id, "SUCCESS", None, "detail")),
    ):
        view = asyncio.run(read_progress(db, session, content))
    assert view.summary_state == "READY"
    assert view.task_id is None
    dialect: type[Dialect] = postgresql.dialect
    sql = str(
        db.scalar.await_args.args[0].compile(
            dialect=dialect(), compile_kwargs={"literal_binds": True}
        )
    )
    assert "history.deleted.task." in sql
    assert str(task_id) in sql


@pytest.mark.parametrize(
    "fault", ["missing", "malformed", "simulated", "session", "content", "citation", "empty"]
)
def test_unreadable_report_is_not_delivery(fault: str) -> None:
    session, content, task = uuid4(), uuid4(), uuid4()
    db = AsyncMock()
    row = MagicMock()
    raw, coverage, simulated = _published_row(task, False, session, content)
    if fault == "malformed":
        raw.pop("brief")
    elif fault == "simulated":
        raw["simulated"] = True
    elif fault in {"session", "content"}:
        # 正文与快照内部自洽，仍须拒绝属于其他场次或内容的完整报告。
        raw[f"{fault}_id"] = coverage[f"{fault}_id"] = str(uuid4())
    elif fault == "citation":
        raw["citations"] = []
    elif fault == "empty":
        raw["sections"] = []
    row.first.return_value = None if fault == "missing" else (raw, coverage, simulated)
    db.execute.return_value = row
    report = asyncio.run(_current_summary(db, session, content, task))
    assert report is None
    view = _progress()
    _apply_summary_task(view, (task, "SUCCESS", None, "published"), report)
    assert view.summary_state == "UNAVAILABLE"


def test_legacy_summary_cannot_claim_an_older_report() -> None:
    view = _progress()
    _apply_summary_task(view, (uuid4(), "SUCCESS", None, None), _report(uuid4(), True))
    assert view.summary_state == "WAITING"


def test_summary_reconciliation_keeps_priority_over_closeout_wait() -> None:
    db = AsyncMock()
    db.execute.return_value = []
    task = uuid4()
    with (
        patch(
            "finintel.timeline.progress._summary_task",
            AsyncMock(
                return_value=(task, "RETRY_WAITING", "unknown_external_side_effect", "detail")
            ),
        ),
        patch("finintel.timeline.progress.closeout_wait", AsyncMock()) as closeout,
    ):
        progress = asyncio.run(read_progress(db, uuid4(), uuid4()))
    closeout.assert_not_awaited()
    assert progress.summary_wait_reason == "RECONCILE"


@pytest.mark.parametrize("verified", [True, False])
def test_audio_clock_requires_all_gaps_and_preserves_registered_coverage(verified: bool) -> None:
    session, content, task = uuid4(), uuid4(), uuid4()
    db = AsyncMock()
    rows = [
        (start, end, track, None, None, None, False, None, None, None, None)
        for start, end, track in (
            (0, 10000, "video"),
            (5001, 9900, "audio"),
            (0, 3000, "audio"),
            (3001, 5000, "audio"),
        )
    ]
    db.execute.return_value = rows
    with (
        patch(
            "finintel.timeline.progress.verified_audio_gaps", AsyncMock(return_value=verified)
        ) as check,
        patch(
            "finintel.timeline.progress._summary_task",
            AsyncMock(return_value=(task, "SUCCESS", None, "published")),
        ),
        patch(
            "finintel.timeline.progress._current_summary",
            AsyncMock(return_value=_report(task, True, session, content)),
        ),
    ):
        view = asyncio.run(read_progress(db, session, content))
    gaps = [(3000, 3001), (5000, 5001), (9900, 10000)]
    check.assert_awaited_once_with(db, session, gaps, 10000)
    assert view.audio_bps == 9898
    assert view.audio_gap_count == (0 if verified else 3)
    assert [(gap.start_ms, gap.end_ms) for gap in view.audio_gaps] == ([] if verified else gaps)
    assert view.summary_state == "READY"
    assert ("时钟" in view.summary_message) is verified


@pytest.mark.parametrize(
    ("older", "latest", "expected"),
    [
        ("FAILED", "chapters", "FAILED"),
        ("PARTIAL_SUCCESS", "overview", "FAILED"),
        ("RECOVERED", "chapters", "SUCCESS"),
        ("RECONCILING", "published", "RETRY_WAITING"),
        ("RECOVERED", "published", "SUCCESS"),
    ],
)
def test_parallel_summary_keeps_unresolved_work(older: str, latest: str, expected: str) -> None:
    db = AsyncMock()
    active = MagicMock()
    active.first.return_value = None
    original, newer = uuid4(), uuid4()
    db.execute.side_effect = [
        active,
        [(newer, "SUCCESS", None, latest), (original, older, "INVALID_ANALYSIS", "chapters")],
    ]
    selected = asyncio.run(_summary_task(db, uuid4()))
    assert selected is not None
    assert selected[1] == expected
    assert selected[0] == (newer if expected == "SUCCESS" else original)
    if expected == "RETRY_WAITING":
        assert selected[2] == "unknown_external_side_effect"
