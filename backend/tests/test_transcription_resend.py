"""M1-03 校对、分段重发许可必须对应本任务唯一一笔已对账的真实费用。"""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentOutcomeKind
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError
from test_worker_charge_resume_stages import _stage


@pytest.mark.parametrize(
    ("code", "blocked"), [("PT-025", "CORRECTION_PRIOR_USAGE"), ("PT-026", "READING_PRIOR_USAGE")]
)
@pytest.mark.parametrize(
    "case",
    [
        "reported",
        "simulated",
        "missing",
        "other",
        "mixed",
        "unapproved",
        "older",
        "foreign",
        "wrong_agent",
        "approved",
    ],
)
def test_reconciled_retry_never_spends_a_reported_or_unrelated_receipt(
    code: str, blocked: str, case: str, monkeypatch: pytest.MonkeyPatch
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
    handler = _stage(code, ctx, agent, monkeypatch)
    ctx.claim.attempt_no = 3
    ledger = uuid4()
    task = ctx.runtime.get_task.return_value.task
    task.result_manifest = {"resend_ledger_id": str(uuid4() if case == "other" else ledger)}
    quality = "reported" if case == "reported" else "reconciled"
    identity = (
        uuid4() if case == "foreign" else task.id,
        1 if case == "older" else 2,
        "PT-003" if case == "wrong_agent" else code,
    )
    rows = [("settled", ledger, quality, case != "simulated", *identity)]
    if case == "missing":
        rows.clear()
    if case == "mixed":
        rows.append(("settled", uuid4(), "reported", True, *identity))
    db.execute.return_value = MagicMock()
    db.execute.return_value.all.return_value = rows
    db.scalar.return_value = case != "unapproved"

    if case == "approved":
        assert asyncio.run(handler.execute(ctx)).state == TaskState.WAITING_BUDGET
        agent.run.assert_awaited_once()
    else:
        with pytest.raises(WorkerExecutionError) as error:
            asyncio.run(handler.execute(ctx))
        assert error.value.code == blocked
        assert error.value.side_effect_state == "unknown"
        assert not error.value.retryable
        agent.run.assert_not_awaited()
    ctx.runtime.record_side_effect_state.assert_not_awaited()
