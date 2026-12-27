"""在积压和新到任务共用执行器时，核对同任务历史预留与人工重发批准。"""

import asyncio
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.transcription.checkpoint import receipt
from finintel.transcription.lost import recover_asr_effect


@pytest.mark.parametrize(
    "case",
    [
        "new",
        "released",
        "reserved",
        "submitted",
        "unknown",
        "missing",
        "estimated",
        "reconciled_only",
        "approved",
        "mixed",
        "wrong_source",
        "older",
        "wrong_task",
        "wrong_attempt",
        "fake",
        "lost_submitted",
    ],
)
def test_asr_prior_reservations_are_not_invisible_without_reported_usage(case: str) -> None:
    db = MagicMock(spec=AsyncSession)
    fake = case == "fake"
    provider = "fake" if fake else "deepseek"
    spec = {"signature": f"pcm16-v1:{provider}:fixture"}
    task = Task(id=uuid4(), input_manifest={"semantic_inputs": spec}, result_manifest={})
    current = TaskAttempt(
        id=uuid4(),
        task_id=task.id,
        attempt_no=3 if case == "older" else 2,
        fence=2,
        dispatch_generation=2,
    )
    old = TaskAttempt(
        id=uuid4(),
        task_id=uuid4() if case == "wrong_task" else task.id,
        attempt_no=1,
        fence=1,
        dispatch_generation=1,
    )
    recovering = case == "lost_submitted"
    attempt = current if recovering else old
    run = AgentRun(
        id=uuid4(),
        task_attempt_id=uuid4() if case == "wrong_attempt" else attempt.id,
        agent_kind="asr",
        input_manifest=spec,
        model_snapshot={"signature": spec["signature"], "simulated": fake},
    )
    state = case if case in ("reserved", "submitted", "unknown", "released") else "settled"
    reservation = UsageReservation(
        id=uuid4(), agent_run_id=run.id, state="submitted" if recovering else state
    )
    ledger = None
    if reservation.state == "settled" and case != "missing":
        ledger = UsageLedger(
            id=uuid4(),
            reservation_id=reservation.id,
            provider=provider,
            quality="estimated" if case == "estimated" else "reconciled",
            usage={"simulated": fake, "real_supplier_spend": not fake and case != "wrong_source"},
        )
    rows = [] if case == "new" else [(attempt, run, reservation, ledger)]
    if case == "mixed":
        rows.append(
            (old, run, UsageReservation(id=uuid4(), agent_run_id=run.id, state="unknown"), None)
        )
    result = Mock()
    result.all.return_value = rows
    db.execute.return_value = result
    db.scalar.return_value = case in (
        "approved",
        "mixed",
        "wrong_source",
        "older",
        "wrong_task",
        "wrong_attempt",
    )
    operation = receipt(db, task, current, recovering=recovering)
    if case in ("new", "released", "approved", "fake", "lost_submitted"):
        assert asyncio.run(operation) is None
    else:
        with pytest.raises(ValueError, match=r"识别|对账"):
            asyncio.run(operation)
    # 旧内连接会在 SQL 层漏掉没有账单的预留；同时确保只查当前任务。
    dialect: type[Dialect] = postgresql.dialect
    sql = db.execute.await_args.args[0].compile(dialect=dialect())
    assert "LEFT OUTER JOIN finintel.usage_ledger" in str(sql)
    assert task.id in sql.params.values()
    if case in ("approved", "reconciled_only"):
        assert ledger
        approval = db.scalar.await_args.args[0].compile(dialect=dialect())
        assert task.id in approval.params.values()
        assert str(ledger.id) in approval.params.values()
        assert "live.retry_approved" in approval.params.values()


def test_lost_submission_and_new_arrival_have_independent_cost_guards() -> None:
    spec = {"signature": "pcm16-v1:deepseek:fixture"}
    manifest = {"runtime_handler": "live_asr", "semantic_inputs": spec}
    old = Task(
        id=uuid4(),
        dispatch_generation=1,
        input_manifest=manifest,
        result_manifest={"side_effect_state": "submitted"},
    )
    attempt = TaskAttempt(id=uuid4(), task_id=old.id, dispatch_generation=1)
    run = AgentRun(
        id=uuid4(),
        task_attempt_id=attempt.id,
        agent_kind="asr",
        state="RUNNING",
        input_manifest=spec,
        model_snapshot={"signature": spec["signature"], "simulated": False},
    )
    pending = UsageReservation(id=uuid4(), agent_run_id=run.id, state="submitted")
    db = MagicMock(spec=AsyncSession)
    db.execute.return_value = Mock()
    db.execute.return_value.all.return_value = [(attempt, run, pending, None)]
    runs, reservations = Mock(), Mock()
    runs.all.return_value, reservations.all.return_value = [run], [pending]
    db.scalars.side_effect = [runs, reservations]
    fresh = Task(id=uuid4(), dispatch_generation=1, input_manifest=manifest, result_manifest={})
    new_attempt = TaskAttempt(id=uuid4(), task_id=fresh.id, dispatch_generation=1)
    new_db = MagicMock(spec=AsyncSession)
    new_db.execute.return_value = Mock()
    new_db.execute.return_value.all.return_value = []

    async def simultaneous() -> None:
        effect, prior = await asyncio.gather(
            recover_asr_effect(db, old, attempt), receipt(new_db, fresh, new_attempt)
        )
        assert effect == "unknown"
        assert prior is None
        assert pending.state == "unknown"
        assert run.state == "UNKNOWN_EXTERNAL"
        retry = TaskAttempt(id=uuid4(), task_id=old.id, dispatch_generation=2)
        with pytest.raises(ValueError, match="未决预留"):
            await receipt(db, old, retry)

    asyncio.run(simultaneous())
