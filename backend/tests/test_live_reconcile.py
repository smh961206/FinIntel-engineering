"""直播人工对账范围及写入前复查。仅构造 SQL 和模拟账本调用。"""

import asyncio
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel import live_reconcile
from finintel.ai.budget import BudgetService
from finintel.live_reconcile import UnknownCall, pending_unknown, reconcile_unknown_calls


def test_batch_excludes_submitted_and_only_explicit_lost_calls_are_eligible() -> None:
    database = MagicMock()
    session = AsyncMock()
    database.session.return_value.__aenter__.return_value = session
    session.execute.return_value = MagicMock()
    session.execute.return_value.all.return_value = []
    assert asyncio.run(pending_unknown(database, [])) == []
    session.execute.assert_not_awaited()
    task_id = uuid4()
    dialect: type[Dialect] = postgresql.dialect
    for selection in (None, [task_id]):
        asyncio.run(pending_unknown(database, selection))
        query = session.execute.await_args.args[0]
        sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
        assert "usage_reservations.state = 'unknown'" in sql
        assert "tasks.kind IN" in sql
        assert "'live.summary'" in sql
        assert "'ai.fake'" not in sql
        assert "live_sessions.content_id = finintel.tasks.content_id" in sql
        assert "provider_configs.provider != 'fake'" in sql
        assert "task_attempts.ended_at IS NOT NULL" in sql
        if selection is None:
            assert "'submitted'" not in sql
        else:
            assert str(task_id) in sql
            assert "state = 'submitted' AND finintel.task_attempts.state = 'LOST'" in sql
            assert "agent_runs.state = 'UNKNOWN_EXTERNAL'" in sql
            assert "agent_runs.finished_at IS NOT NULL" in sql


@pytest.mark.parametrize("explicit", [True, False])
@pytest.mark.parametrize("scenario", ["changed", "sibling", "confirmed"])
def test_recheck_original_scope_and_do_not_retry_with_pending_sibling(
    monkeypatch: pytest.MonkeyPatch, explicit: bool, scenario: str
) -> None:
    call = UnknownCall(
        task_id=uuid4(),
        task_kind="live.summary",
        task_state="RETRY_WAITING",
        reservation_id=uuid4(),
        reservation_state="submitted" if explicit else "unknown",
        estimated_amount="0.10",
        currency="CNY",
        provider="fixture",
        model_id="fixture",
    )
    task_ids = [call.task_id] if explicit else None
    pending = AsyncMock(side_effect=[[call], [] if scenario == "changed" else [call]])
    monkeypatch.setattr(live_reconcile, "pending_unknown", pending)
    settle = AsyncMock(return_value=MagicMock(id=uuid4()))
    monkeypatch.setattr(BudgetService, "reconcile_unknown", settle)
    database = MagicMock()
    database.session_factory.begin.return_value.__aenter__.return_value = MagicMock()
    session = AsyncMock()
    session.scalar.return_value = uuid4() if scenario == "sibling" else None
    database.session.return_value.__aenter__.return_value = session
    runtime = AsyncMock()
    results = asyncio.run(
        reconcile_unknown_calls(
            database, runtime, task_ids=task_ids, evidence="离线核验", approve_retry=True
        )
    )
    pending.assert_awaited_with(database, task_ids, reservation_id=call.reservation_id)
    if scenario == "changed":
        settle.assert_not_awaited()
        assert results == []
    else:
        settle.assert_awaited_once()
        assert results[0].requeued == (scenario == "confirmed")
    if scenario == "confirmed":
        runtime.approve_reconciled_retry.assert_awaited_once()
    else:
        runtime.approve_reconciled_retry.assert_not_awaited()
