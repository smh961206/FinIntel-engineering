"""M1-07 任务对账和一次性重发授权。使用合成账本及预算等待，不访问供应商。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentOutcomeKind
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError
from test_worker_charge_resume_stages import _stage

PG: type[Dialect] = postgresql.dialect


@pytest.mark.parametrize(
    "fault",
    [
        "reported",
        "no_approval",
        "different",
        "simulated",
        "older",
        "other_agent",
        "no_audit",
        "missing",
        "sibling",
        "twice",
        "unknown",
        "approved",
        "fresh",
    ],
)
def test_timeline_requires_single_bound_reconciled_approval(
    fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, agent = MagicMock(), MagicMock()
    db = Mock(spec=AsyncSession)
    agent.database.session.return_value.__aenter__.return_value = db
    agent.run = AsyncMock(
        return_value=SimpleNamespace(
            kind=AgentOutcomeKind.WAITING_BUDGET,
            reason="budget_waiting",
            trace=SimpleNamespace(reservation_ids=(), cost_unknown=False),
        )
    )
    handler = _stage("PT-003", ctx, agent, monkeypatch)
    ctx.claim.attempt_no = 3
    task = ctx.runtime.get_task.return_value.task
    ledger = uuid4()
    if fault not in {"fresh", "no_approval"}:
        task.result_manifest["resend_ledger_id"] = str(uuid4() if fault == "different" else ledger)
    rows = [
        (
            "unknown" if fault == "unknown" else "settled",
            ledger,
            "reported" if fault == "reported" else "reconciled",
            fault != "simulated",
            1 if fault == "older" else 2,
            "PT-010" if fault == "other_agent" else "PT-003",
        )
    ]
    if fault in {"missing", "fresh"}:
        rows.clear()
    elif fault == "sibling":
        rows.append(("submitted", uuid4(), "reported", True, 2, "PT-003"))
    elif fault == "twice":
        rows *= 2
    db.execute.side_effect = [[], rows]
    db.scalar.return_value = fault != "no_audit"
    if fault in {"approved", "fresh"}:
        assert asyncio.run(handler.execute(ctx)).state == TaskState.WAITING_BUDGET
        agent.run.assert_awaited_once()
        if fault == "approved":
            audit = db.scalar.await_args.args[0].compile(dialect=PG())
            assert "live.retry_approved" in audit.params.values()
            assert task.id in audit.params.values()
            assert str(ledger) in audit.params.values()
    else:
        with pytest.raises(WorkerExecutionError) as error:
            asyncio.run(handler.execute(ctx))
        assert error.value.code == "ANALYSIS_PRIOR_USAGE"
        assert not error.value.retryable
        agent.run.assert_not_awaited()
    ctx.runtime.record_side_effect_state.assert_not_awaited()
