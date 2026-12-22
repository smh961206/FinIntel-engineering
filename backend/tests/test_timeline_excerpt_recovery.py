"""未知费用的实时主题失败仍可本地摘录，且不把待对账任务当成在途积压。"""

from sqlalchemy import select
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.db.models import Task
from finintel.live_health import unfinished_text_task_clause, unknown_hold_clause
from finintel.timeline.recovery import excerpt_bills_ready

PG_DIALECT: type[Dialect] = postgresql.dialect


def test_unknown_analysis_failure_can_excerpt_without_ledger() -> None:
    unknown = [("unknown", None, "UNKNOWN_EXTERNAL", 1, "PT-003")]
    settled = [("settled", "reported", "VALIDATED", 1, "PT-003")]
    assert excerpt_bills_ready(unknown, publication=False)
    assert excerpt_bills_ready(settled, publication=False)
    assert excerpt_bills_ready(settled, publication=True)
    assert not excerpt_bills_ready(unknown, publication=True)
    assert not excerpt_bills_ready([("submitted", None, "RUNNING", 1, "PT-003")], publication=False)
    assert not excerpt_bills_ready([], publication=False)


def test_unknown_holds_are_not_unfinished_text_tasks() -> None:
    hold_sql = " ".join(
        str(
            select(Task.id)
            .where(unknown_hold_clause())
            .compile(dialect=PG_DIALECT(), compile_kwargs={"literal_binds": True})
        ).split()
    )
    unfinished_sql = " ".join(
        str(
            select(Task.id)
            .where(unfinished_text_task_clause())
            .compile(dialect=PG_DIALECT(), compile_kwargs={"literal_binds": True})
        ).split()
    )
    assert "unknown_external_side_effect" in hold_sql
    assert "RETRY_WAITING" in hold_sql
    assert "unknown_external_side_effect" in unfinished_sql
    assert "NOT IN" in unfinished_sql or "not in" in unfinished_sql.lower()
