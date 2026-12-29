"""处理进度阶段汇总的离线字段提取。"""

import re
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.db.models import Task
from finintel.live_health import issue_from_task, live_task_state

PG_DIALECT: type[Dialect] = postgresql.dialect


def test_issue_from_asr_and_reading_inputs() -> None:
    asr = issue_from_task(
        kind="live_segment.asr",
        task_id=UUID(int=1),
        state="FAILED",
        reason="ASR_INPUT_INVALID",
        manifest={
            "semantic_inputs": {
                "sequence_no": 3,
                "audio": {"start_ms": 12000, "sample_count": 16000},
            }
        },
        segments={},
    )
    assert asr.sequence == 3
    assert asr.start_ms == 12000
    assert asr.end_ms == 13000
    assert asr.scope == "分片 #3 · 00:00:12–00:00:13"
    assert asr.reason == "ASR_INPUT_INVALID"
    assert "asr_retry_available" not in asr.model_dump()
    reading = issue_from_task(
        kind="transcript.reading_layout",
        task_id=UUID(int=2),
        state="FAILED",
        reason="READING_LAYOUT_INPUT_INVALID",
        manifest={"semantic_inputs": {"window": 2}},
        segments={},
    )
    assert reading.sequence == 12
    correction = issue_from_task(
        kind="live_segment.correct",
        task_id=UUID(int=3),
        state="PARTIAL_SUCCESS",
        reason=None,
        manifest={"semantic_inputs": {"segment_id": str(UUID(int=9))}},
        segments={UUID(int=9): (4, 4000, 8000)},
    )
    assert correction.sequence == 4
    assert correction.scope == "分片 #4 · 00:00:04–00:00:08"
    assert "asr_retry_available" not in correction.model_dump()


def test_stage_and_list_reuse_verified_delivery_and_recovery() -> None:
    compiled = select(Task.id, live_task_state()).compile(dialect=PG_DIALECT())
    sql = str(compiled)
    params = list(compiled.params.values())
    assert "FAILED" in params
    assert "RECOVERED" in params
    assert "RECONCILING" in params
    assert "scope_key" in params
    assert "summary_stage" in params
    assert "digest" in params
    assert "base" in params
    assert "source_task_id" in params
    assert "live.summary" in params
    assert "still_empty" in params
    assert "manual_reconciliation_required" in params
    assert "finintel.usage_reservations" in sql
    assert "tasks_1.created_at > finintel.tasks.created_at" in sql
    assert "tasks_1.content_id = finintel.tasks.content_id" in sql


def test_unknown_hold_clause_matches_retry_waiting_reconcile() -> None:
    from finintel.live_health import unknown_hold_clause

    sql = " ".join(
        str(
            select(Task.id)
            .where(unknown_hold_clause())
            .compile(dialect=PG_DIALECT(), compile_kwargs={"literal_binds": True})
        ).split()
    )
    assert "RETRY_WAITING" in sql
    assert "unknown_external_side_effect" in sql


def test_pipeline_backlog_does_not_count_unverified_partial_as_progress() -> None:
    import asyncio
    from datetime import UTC, datetime
    from unittest.mock import AsyncMock, MagicMock

    from finintel.notice_pipeline import _tasks

    db = AsyncMock()
    result = MagicMock()
    result.all.return_value = []
    db.execute.return_value = result
    assert asyncio.run(_tasks(db, datetime.now(UTC))) == []
    query = db.execute.await_args.args[0]
    compiled = query.compile(dialect=PG_DIALECT())
    values = list(compiled.params.values())
    assert ["RUNNING", "SUCCESS"] in values
    assert ["RUNNING", "SUCCESS", "PARTIAL_SUCCESS"] not in values
    assert "still_empty" in values
    assert "result_version_ids" in values
    assert "unknown_external_side_effect" in values
    assert re.search(r"tasks_\d+\.content_id = finintel\.tasks\.content_id", str(compiled))
