"""处理进度阶段汇总的离线字段提取。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.db.models import Task
from finintel.live_health import issue_from_task, unrecovered_failure_clause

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
    assert asr.asr_retry_available is True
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
    assert correction.asr_retry_available is False


def test_unrecovered_clause_excludes_later_success_of_same_scope() -> None:
    sql = " ".join(
        str(
            select(Task.id)
            .where(unrecovered_failure_clause())
            .compile(dialect=PG_DIALECT(), compile_kwargs={"literal_binds": True})
        ).split()
    )
    assert "tasks.state = 'FAILED'" in sql
    assert "tasks.state IN ('FAILED', 'PARTIAL_SUCCESS')" not in sql
    assert "IN ('SUCCESS', 'PARTIAL_SUCCESS')" in sql
    assert "scope_key" in sql
    assert "live.summary" in sql
    assert "live.final_timeline" in sql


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
