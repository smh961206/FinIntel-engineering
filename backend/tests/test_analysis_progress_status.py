import asyncio
from decimal import Decimal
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
    _summary_task,
    read_progress,
    summary_status,
)
from finintel.timeline.summary_view import LOCAL_ASSEMBLY_NOTE, LOCAL_CHAPTER_NOTE
from finintel.timeline.transcript_final import WORKFLOW, TranscriptUnavailable


def _progress() -> LiveAnalysisProgress:
    return LiveAnalysisProgress(
        audio_bps=None,
        transcript_bps=None,
        correction_bps=None,
        timeline_bps=None,
    )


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
            "PARTIAL",
            "整场总结已生成，但覆盖不完整；缺失范围见覆盖率和报告说明。",
        ),
        (
            "SUCCESS",
            True,
            "PARTIAL",
            "整场总结已生成，但覆盖不完整；缺失范围见覆盖率和报告说明。",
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

    _apply_summary_task(view, (task_id, state, None, None), published_partial)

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
    published.first.return_value = (
        str(task_id),
        True,
        [LOCAL_CHAPTER_NOTE, "未受信任的模型备注", LOCAL_ASSEMBLY_NOTE],
    )
    db.execute.side_effect = [[], published]
    with patch(
        "finintel.timeline.progress._summary_task",
        AsyncMock(return_value=(task_id, "PARTIAL_SUCCESS", None, "overview")),
    ):
        view = asyncio.run(read_progress(db, session, content))
    assert view.summary_state == "PARTIAL"
    assert view.task_id == task_id
    assert view.summary_message == LOCAL_CHAPTER_NOTE + LOCAL_ASSEMBLY_NOTE
    query = db.execute.await_args_list[1].args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert f"{WORKFLOW}:{session}" in sql
    assert "live_transcript" in sql
    assert "origin = 'ai'" in sql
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
    _apply_summary_task(view, (task, "PARTIAL_SUCCESS", None, "chapters"), False, str(uuid4()))
    assert view.summary_state == "WAITING"
    published = _progress()
    _apply_summary_task(published, (task, "PARTIAL_SUCCESS", None, "overview"), True, str(task))
    assert published.summary_state == "PARTIAL"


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
    published.first.return_value = (str(task_id), False, [])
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
