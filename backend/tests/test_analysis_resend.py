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


@pytest.mark.parametrize("state", ["reserved", "submitted", "unknown", "released", "settled"])
def test_manual_preview_checks_all_prior_attempts_even_without_checkpoints(state: str) -> None:
    from sqlalchemy import create_engine

    from finintel.ai.scene_routing import FrozenRoute, default_route
    from finintel.db.models import Task
    from finintel.runtime.errors import RerunNotAllowed
    from finintel.timeline.manual import regeneration_resume
    from test_summary_delivery import _publication

    publisher, head, report, chapter = _publication("SUCCESS", "overview")
    report = report.model_copy(update={"prompt_versions": {"PT-010": []}})
    policy = FrozenRoute(code="PT-010", revision=1, route=default_route("PT-010")).model_dump(
        mode="json"
    )
    prior = Task(
        id=uuid4(),
        state="FAILED",
        kind="live.summary",
        result_manifest={},
        input_manifest={
            "manual_live": {"stage": "summary"},
            "chat_policy": policy,
            "semantic_inputs": {
                "code": "PT-010",
                "session_id": str(report.coverage.session_id),
                "digest": report.input_hash,
                "chapter_task_id": str(chapter.id),
                "summary_stage": "regenerate",
                "report": str(head.id),
            },
        },
    )
    db = AsyncMock(spec=AsyncSession)
    db.scalars.return_value = [prior]
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        conn.exec_driver_sql("ATTACH DATABASE ':memory:' AS finintel")
        conn.exec_driver_sql("CREATE TABLE finintel.task_attempts (id TEXT, task_id TEXT)")
        conn.exec_driver_sql("CREATE TABLE finintel.agent_runs (id TEXT, task_attempt_id TEXT)")
        conn.exec_driver_sql(
            "CREATE TABLE finintel.usage_reservations (id TEXT, agent_run_id TEXT, state TEXT)"
        )
        conn.exec_driver_sql(
            "INSERT INTO finintel.task_attempts VALUES ('old',?),('new',?),('other',?)",
            (prior.id.hex, prior.id.hex, uuid4().hex),
        )
        conn.exec_driver_sql(
            "INSERT INTO finintel.agent_runs VALUES ('a','old'),('b','new'),('c','other')"
        )
        conn.exec_driver_sql(
            "INSERT INTO finintel.usage_reservations VALUES "
            "('1','a',?),('2','b','released'),('3','c','unknown')",
            (state,),
        )
        db.scalar.side_effect = conn.scalar
        preview = regeneration_resume(db, head, publisher, chapter, report, policy=policy)
        if state in {"released", "settled"}:
            meta, steps = asyncio.run(preview)
            assert meta["retry_after"] == str(prior.id)
            assert not steps
            assert "resend_ledger_id" not in meta
        else:
            with pytest.raises(RerunNotAllowed, match="先核对费用"):
                asyncio.run(preview)
    engine.dispose()
