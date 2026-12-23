"""直播业务阶段分类与筛选 SQL 的离线验证。"""

from datetime import UTC, datetime, timedelta
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.db.models import Task
from finintel.live_health import _recovered, _summarize_stage_health
from finintel.task_stages import STAGE_LABELS, STAGE_ORDER, task_stage, task_stages_clause

PG_DIALECT: type[Dialect] = postgresql.dialect


def manifest(code: str) -> dict[str, object]:
    return {"semantic_inputs": {"code": code}}


def postgres(query: object) -> str:
    return " ".join(
        str(
            query.compile(dialect=PG_DIALECT(), compile_kwargs={"literal_binds": True})  # type: ignore[attr-defined]
        ).split()
    )


def test_stage_catalog_is_five_prompts_plus_transcription() -> None:
    assert STAGE_ORDER == (
        "live_segment.asr",
        "live_segment.correct",
        "transcript.reading_layout",
        "live.topics",
        "live.final_timeline",
        "live.summary",
    )
    assert tuple(STAGE_LABELS.values()) == (
        "直播转写",
        "逐字稿校对",
        "语义分段",
        "实时主题时间轴",
        "最终时间轴",
        "下播整场总结",
    )


def test_task_stage_splits_final_timeline_from_summary_without_changing_kind() -> None:
    assert task_stage("live_segment.asr", {}) == "live_segment.asr"
    assert task_stage("live_segment.correct", {}) == "live_segment.correct"
    assert task_stage("transcript.reading_layout", {}) == "transcript.reading_layout"
    assert task_stage("live.topics", manifest("PT-003")) == "live.topics"
    assert task_stage("live.summary", manifest("PT-004")) == "live.final_timeline"
    assert task_stage("live.summary", manifest("PT-010")) == "live.summary"
    assert task_stage("live.summary", {}) == "live.summary"
    assert task_stage("live.analysis", manifest("PT-003")) == "live.topics"
    assert task_stage("live.analysis", manifest("PT-004")) == "live.final_timeline"
    assert task_stage("live.analysis", manifest("PT-010")) == "live.summary"
    assert task_stage("timeline.delta", {}) == "live.topics"
    assert task_stage("prompt.test.rebuild", {}) == "prompt.test.rebuild"


def test_task_type_filter_classifies_summary_tasks_by_input_code() -> None:
    clause = task_stages_clause(
        ["live_segment.asr", "live.topics", "live.final_timeline", "live.summary"]
    )
    assert clause is not None
    sql = postgres(select(Task.id).where(clause))
    assert "finintel.tasks.kind IN ('live_segment.asr')" in sql
    assert "'PT-004'" in sql
    assert "'live.final_timeline'" in sql
    assert "'timeline.delta'" in sql
    assert "'live.analysis'" in sql


def test_recovered_failure_is_scoped_to_the_same_business_stage() -> None:
    created = datetime(2026, 12, 23, tzinfo=UTC)
    later = created + timedelta(minutes=1)
    assert _recovered("live.summary", created, "session", [("live.summary", later, "session")])
    assert not _recovered(
        "live.final_timeline", created, "session", [("live.summary", later, "session")]
    )


def test_stage_health_splits_shared_summary_kind_and_does_not_cross_recover() -> None:
    created = datetime(2026, 12, 23, tzinfo=UTC)
    final_manifest = {"scope_key": "session", "semantic_inputs": {"code": "PT-004"}}
    summary_manifest = {"scope_key": "session", "semantic_inputs": {"code": "PT-010"}}
    rows = [
        (
            "live.summary",
            "SUCCESS",
            UUID(int=2),
            created + timedelta(minutes=1),
            created + timedelta(minutes=1),
            None,
            summary_manifest,
            1,
        ),
        (
            "live.summary",
            "FAILED",
            UUID(int=1),
            created,
            created,
            "ANALYSIS_FAILED",
            final_manifest,
            1,
        ),
    ]
    health = _summarize_stage_health(rows, {})
    assert [(row.kind, row.stage) for row in health] == [
        ("live.final_timeline", "最终时间轴"),
        ("live.summary", "下播整场总结"),
    ]
    assert health[0].state == "FAILED"
    assert health[0].unrecovered_failures == 1
    assert health[1].state == "SUCCESS"
    assert health[1].unrecovered_failures == 0
