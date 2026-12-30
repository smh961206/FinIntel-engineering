"""UI-037/041：按任务中心交付投影搜索，旧关键词不能放宽来源或命中同名标题。"""

from datetime import UTC, datetime
from uuid import uuid4

import pytest
from sqlalchemy import and_, create_engine, select
from sqlalchemy.dialects.postgresql import dialect
from sqlalchemy.engine import Dialect

from finintel import live_health
from finintel.db.models import Task
from finintel.live_health import RECONCILING, RECOVERED, live_task_state
from finintel.runtime.service import TASK_STATE_LABELS, task_search_filter
from finintel.runtime.states import TaskState
from finintel.runtime.task_delivery import center_state, recovered_failure_clause
from finintel.runtime.task_filters import TaskFilters, focus_clauses

PG: type[Dialect] = dialect


@pytest.mark.parametrize(
    "term",
    ["待核验", "结果待核验", "任务结果待核验", "部分完成", "PARTIAL_SUCCESS", "partial_success"],
)
def test_pending_search_matches_only_the_unverified_cohort(term: str) -> None:
    assert TASK_STATE_LABELS["PARTIAL_SUCCESS"] == "待核验"
    clause = task_search_filter(term)
    assert clause is not None
    assert clause.compare(focus_clauses(datetime.now(UTC))["partial"])


@pytest.mark.parametrize("term", ["成功", "完成", "已完成", "SUCCESS", "success"])
def test_completed_search_does_not_also_match_partial_success(term: str) -> None:
    clause = task_search_filter(term)
    assert clause is not None
    assert clause.compare(center_state() == "SUCCESS")


def test_legacy_term_intersects_source_sequence_and_other_terms_before_paging() -> None:
    session = uuid4()
    filters = TaskFilters(live_session_id=session, sequence=0, state=TaskState.PARTIAL_SUCCESS)
    search = task_search_filter("部分完成 #abcd")
    assert search is not None
    sql = str(
        filters.query().where(search).compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )
    assert str(session) in sql
    assert "sequence_no" in sql
    assert "%%abcd%%" in sql
    assert "%%部分完成%%" not in sql
    assert sql.count("jsonb_each(") == 1
    assert "FOR UPDATE" not in sql
    contradictory = task_search_filter("待核验 已完成")
    assert contradictory is not None
    assert contradictory.compare(
        and_(center_state() == "PARTIAL_SUCCESS", center_state() == "SUCCESS")
    )


def test_missing_input_scenario_only_matches_runtime_fixture() -> None:
    clause = task_search_filter("输入缺失")
    assert clause is not None
    sql = str(
        select(Task.id).where(clause).compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )
    assert "runtime.fake" in sql
    assert "fake_mode" in sql
    assert "partial_success" in sql
    assert " LIKE " not in sql
    assert "prompt.test" not in sql


@pytest.mark.parametrize("term", ["已恢复", "历史失败，已恢复", "历史失败已恢复"])
def test_recovered_search_requires_replacement_not_just_a_matching_title(term: str) -> None:
    clause = task_search_filter(term)
    assert clause is not None
    query = select(Task.id).where(clause)
    expected = select(Task.id).where(recovered_failure_clause())
    assert str(query.compile(dialect=PG(), compile_kwargs={"literal_binds": True})) == str(
        expected.compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )


@pytest.mark.parametrize(
    ("query", "name"),
    [
        ("“已恢复”", "已恢复"),
        ('"待核验"', "待核验"),
        ("“部分完成”", "部分完成"),
        ("“输入缺失”", "输入缺失"),
        ("直播已恢复", "直播已恢复"),
        ("完成复盘", "完成复盘"),
    ],
)
def test_ordinary_titles_and_quoted_status_names_are_searchable(query: str, name: str) -> None:
    clause = task_search_filter(query)
    assert clause is not None
    sql = str(
        select(Task.id).where(clause).compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )
    assert "finintel.contents.title" in sql
    assert "finintel.creators.name" in sql
    assert f"%%{name}%%" in sql
    assert "jsonb_each(" not in sql


@pytest.mark.parametrize(
    ("term", "states"),
    [
        ("直播待对账", (RECONCILING,)),
        ("直播已恢复", (RECOVERED,)),
        ("直播历史异常", ("FAILED", "PARTIAL_SUCCESS", RECOVERED)),
        ("直播未恢复失败", ("FAILED", "PARTIAL_SUCCESS")),
    ],
)
def test_live_metric_keeps_delivery_billing_and_recovery_in_one_projection(
    term: str, states: tuple[str, ...]
) -> None:
    session = uuid4()
    scope = TaskFilters(live_session_id=session, kind="live.summary").query()
    search = task_search_filter(term, live_scope=True)
    assert search is not None
    expected = live_task_state() == states[0] if len(states) == 1 else live_task_state().in_(states)
    sql = str(scope.where(search).compile(dialect=PG(), compile_kwargs={"literal_binds": True}))
    assert sql == str(
        scope.where(expected).compile(dialect=PG(), compile_kwargs={"literal_binds": True})
    )
    assert str(session) in sql
    assert "PT-010" in sql
    assert "unknown_external_side_effect" in sql
    assert "usage_reservations" in sql
    assert "FOR UPDATE" not in sql


def test_live_metrics_keep_keywords_and_leave_ordinary_history_alone() -> None:
    for term in (
        "直播待对账",
        "直播未恢复失败",
        "直播历史异常",
        "直播已恢复",
        "直播积压",
        "直播重试",
    ):
        plain = task_search_filter(term)
        assert plain is not None
        assert f"%%{term}%%" in str(
            select(Task.id)
            .where(plain)
            .compile(dialect=PG(), compile_kwargs={"literal_binds": True})
        )
        combined = task_search_filter(term + " #abc", live_scope=True)
        assert combined is not None
        sql = str(
            select(Task.id)
            .where(combined)
            .compile(dialect=PG(), compile_kwargs={"literal_binds": True})
        )
        assert "%%abc%%" in sql
        assert f"%%{term}%%" not in sql
        if term == "直播积压":
            assert "unknown_external_side_effect" in sql
            assert "!= 'RUNNING'" in sql
        if term == "直播重试":
            assert "OFFSET 1" in sql
            assert "task_attempts.task_id = finintel.tasks.id" in sql


@pytest.mark.parametrize("kind", ["live_segment.asr", "live_segment.correct"])
def test_live_metric_exact_task_ids(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """按两个阶段的真实筛选语句比对 ID。仅替换 PostgreSQL 专用的交付、补救凭据查询。"""
    session, content = uuid4(), uuid4()
    rows = {
        "对账重试": ("RETRY_WAITING", "unknown_external_side_effect"),
        "普通重试": ("RETRY_WAITING", None),
        "对账失败": ("FAILED", "ANALYSIS_PRIOR_USAGE"),
        "对账成功态": ("SUCCESS", None),
        "普通失败": ("FAILED", "INPUT_INVALID"),
        "证据不足": ("PARTIAL_SUCCESS", None),
        "已恢复": ("FAILED", "INPUT_INVALID"),
        "运行": ("RUNNING", None),
        "等待预算": ("WAITING_BUDGET", None),
    }
    ids = {key: uuid4() for key in rows}
    monkeypatch.setattr(live_health, "recovered_failure_clause", lambda: Task.id == ids["已恢复"])
    monkeypatch.setattr(live_health, "delivery_state", lambda task: task.state)
    monkeypatch.setattr(live_health, "verified_exception", lambda task, *flags: task.id.is_(None))
    with create_engine("sqlite://").connect() as db:
        sql = db.exec_driver_sql
        sql("ATTACH DATABASE ':memory:' AS finintel")
        for table in (
            "tasks(id TEXT,content_id TEXT,kind TEXT,state TEXT,"
            "control_reason TEXT,result_manifest TEXT)",
            "settings(id TEXT,key TEXT,value TEXT)",
            "live_sessions(id TEXT,content_id TEXT,state TEXT,ended_at TEXT)",
            "task_attempts(id TEXT,task_id TEXT)",
            "agent_runs(id TEXT,task_attempt_id TEXT)",
            "tool_calls(id TEXT,agent_run_id TEXT)",
            "usage_reservations(tool_call_id TEXT,agent_run_id TEXT,state TEXT)",
        ):
            sql("CREATE TABLE finintel." + table)
        sql(
            "INSERT INTO finintel.live_sessions VALUES (?,?,'CLOSED',NULL)",
            (session.hex, content.hex),
        )
        for key, (state, reason) in rows.items():
            sql(
                "INSERT INTO finintel.tasks VALUES (?,?,?,?,?,'{}')",
                (ids[key].hex, content.hex, kind, state, reason),
            )
        for other, stage in ((uuid4(), kind), (content, "live.summary")):
            sql(
                "INSERT INTO finintel.tasks VALUES (?,?,?,'FAILED',NULL,'{}')",
                (uuid4().hex, other.hex, stage),
            )
        held = ids["对账成功态"].hex
        sql("INSERT INTO finintel.task_attempts VALUES (?,?)", (held, held))
        sql("INSERT INTO finintel.agent_runs VALUES (?,?)", (held, held))
        sql("INSERT INTO finintel.usage_reservations VALUES (NULL,?,'unknown')", (held,))
        for _ in range(3):
            sql(
                "INSERT INTO finintel.task_attempts VALUES (?,?)",
                (uuid4().hex, ids["普通重试"].hex),
            )
        scope = TaskFilters(live_session_id=session, kind=kind).query().with_only_columns(Task.id)
        for term, expected in {
            "直播待对账": {"对账重试", "对账失败", "对账成功态"},
            "直播已恢复": {"已恢复"},
            "直播历史异常": {"普通失败", "证据不足", "已恢复"},
            "直播未恢复失败": {"普通失败", "证据不足"},
            "直播积压": {"普通重试", "等待预算"},
            "直播重试": {"普通重试"},
        }.items():
            clause = task_search_filter(term, live_scope=True)
            assert clause is not None
            assert set(db.scalars(scope.where(clause))) == {ids[key] for key in expected}, term
