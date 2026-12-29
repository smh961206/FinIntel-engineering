"""费用分组展开时防止按每笔调用重复汇总账本，小样本只测返回值无法覆盖。"""

import asyncio
from datetime import date
from unittest.mock import MagicMock

from sqlalchemy.dialects.postgresql.psycopg import PGDialectAsync_psycopg
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.service_admin import UsageFilters, usage_page

PG_DIALECT: type[Dialect] = PGDialectAsync_psycopg


def test_usage_filters_follow_ledger_join_for_totals_groups_and_both_pages() -> None:
    db = MagicMock(spec=AsyncSession)
    rows = MagicMock()
    rows.mappings.return_value.all.return_value = []
    rows.scalar_one.return_value = 0
    db.execute.return_value = rows
    filters = UsageFilters(
        stage="live_segment.asr",
        purpose="business",
        state="settled",
        currency="CNY",
        date_from=date(2026, 12, 23),
        date_to=date(2026, 12, 29),
        group_by="day",
        limit=6,
    )
    asyncio.run(usage_page(db, filters))
    filters.cursor = "2026-12-24T00:00:00Z|00000000-0000-0000-0000-000000000001"
    asyncio.run(usage_page(db, filters))
    assert db.execute.await_count == 5
    for call in db.execute.await_args_list:
        sql = str(
            call.args[0].compile(dialect=PG_DIALECT(), compile_kwargs={"literal_binds": True})
        )
        scope, boundary, filtered = sql.partition("OFFSET 0) AS usage_scope")
        assert boundary
        assert "usage_ledger" in scope
        assert "usage_reservations.created_at >=" in scope
        assert "usage_scope.task_stage = 'live_segment.asr'" in filtered
        assert "usage_scope.purpose = 'business'" in filtered
        assert "usage_reservations" not in filtered
