"""M1-14 只用合成输入和内存会话，核验付费阶段跨尝试的请求和回执边界。"""

import asyncio
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock, call
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.budget import BudgetError, BudgetLimits, BudgetService
from finintel.ai.errors import FailureStage, ProviderCallError
from finintel.ai.models import AgentOutcomeKind, AgentRunState, ChatResponse, ProviderUsage
from finintel.ai.runtime import AgentRuntime
from finintel.db.models import AgentRun, BudgetPeriod, Task, TaskAttempt, UsageReservation
from finintel.runtime.errors import StaleFence
from finintel.runtime.service import ClaimedAttempt, TaskRuntime
from finintel.runtime.states import AttemptState, TaskControl, TaskState
from finintel.timeline.analysis import Plan
from finintel.timeline.summary_tasks import WORKFLOW, chapter_page
from test_ai_prompts import resources
from test_ai_strict_validation import validator
from test_analysis_round_policy import pilot
from test_summary_stage_recovery import _fixture, _task
from test_transcript_summary_plan import _jobs


def _database() -> tuple[MagicMock, MagicMock]:
    database = MagicMock()
    db = MagicMock(spec=AsyncSession)
    db.begin = AsyncMock()
    database.session_factory.return_value = db
    return database, db


@pytest.mark.parametrize("failure", ["before_send", "after_send", "cancel", "no_cost", "currency"])
def test_request_stops_at_first_uncertain_response(
    failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = _fixture(2)
    coverage = frozen.coverage
    plan = Plan(
        replace(_jobs(coverage)[0], handler="live.analysis"),
        frozen.summary,
        coverage.content_id,
        frozen=frozen,
        node=chapter_page(coverage, coverage.lines),
    )
    request = asyncio.run(plan.request(MagicMock(), MagicMock(), pilot(coverage.session_id)))
    claim = MagicMock(input_manifest=_task(plan, "RUNNING").input_manifest)
    run_id, reservation = uuid4(), uuid4()
    providers = MagicMock()
    registration = providers.registration_for_role.return_value
    registration.provider_name = "deepseek"
    registration.model_id = "fixture"
    providers.estimate_chat.return_value.currency = "CNY"
    providers.estimate_chat.return_value.amount = Decimal("0.1")
    providers.chat = AsyncMock()
    if failure in ("before_send", "after_send"):
        providers.chat.side_effect = ProviderCallError(
            "INTERRUPTED", "合成中断", stage=FailureStage(failure), retryable=True
        )
    elif failure == "cancel":
        providers.chat.side_effect = asyncio.CancelledError
    else:
        # 故意返回无效内容，费用未明时连一次修复轮也不能发出。
        providers.chat.return_value = ChatResponse(
            content="{}",
            usage=ProviderUsage(),
            finish_reason="stop",
            model_version="fixture",
            pricing_snapshot={},
            actual_cost=None if failure == "no_cost" else Decimal("0.01"),
            cost_currency="USD" if failure == "currency" else "CNY",
        )
    budgets = MagicMock(spec=BudgetService)
    budgets.reserve.return_value.id = reservation
    agent = AgentRuntime(
        MagicMock(),
        resources=resources(),
        prompts=MagicMock(),
        providers=providers,
        budgets=budgets,
        tools=MagicMock(),
        validator=validator(),
    )
    monkeypatch.setattr(agent, "_create_run", AsyncMock(return_value=run_id))
    monkeypatch.setattr(agent, "_finish_run", AsyncMock())
    events = MagicMock()
    before_send = AsyncMock()
    events.attach_mock(budgets.mark_submitted, "submitted")
    events.attach_mock(before_send, "fenced")
    events.attach_mock(providers.chat, "chat")
    pending = agent.run(request, claim, frozen_snapshot=frozen.summary, before_send=before_send)
    if failure == "cancel":
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(pending)
    else:
        result = asyncio.run(pending)
        assert result.kind == (
            AgentOutcomeKind.RETRYABLE_FAILURE
            if failure == "before_send"
            else AgentOutcomeKind.UNKNOWN_EXTERNAL
        )
        assert result.trace.cost_unknown == (failure != "before_send")
    providers.chat.assert_awaited_once()
    sent = providers.chat.await_args.args[0]
    assert sent.request_key == f"{run_id}:chat:1"
    budgets.reserve.assert_awaited_once()
    assert budgets.reserve.await_args.kwargs["request_key"] == sent.request_key
    assert events.method_calls == [
        call.submitted(reservation),
        call.fenced(),
        call.chat(sent, role=request.model_role),
    ]
    budgets.settle.assert_not_awaited()
    if failure == "before_send":
        budgets.release_confirmed_not_sent.assert_awaited_once_with(reservation)
        budgets.mark_unknown.assert_not_awaited()
    else:
        budgets.mark_unknown.assert_awaited_once_with(reservation)
        budgets.release_confirmed_not_sent.assert_not_awaited()


@pytest.mark.parametrize("reconciled", [False, True])
def test_late_receipt_cannot_replace_or_double_charge(reconciled: bool) -> None:
    database, db = _database()
    service = BudgetService(database, BudgetLimits(Decimal(10), Decimal(100), "CNY"))
    reservation = UsageReservation(
        id=uuid4(),
        request_key=f"{uuid4()}:chat:1",
        estimated_amount=Decimal("0.20"),
        day_budget_id=uuid4(),
        month_budget_id=uuid4(),
        state="unknown" if reconciled else "submitted",
    )
    day, month = (
        BudgetPeriod(
            id=key, currency="CNY", reserved_amount=Decimal("0.20"), spent_amount=Decimal(1)
        )
        for key in (reservation.day_budget_id, reservation.month_budget_id)
    )

    async def receipt(*, manual: bool, amount: str = "0.12") -> object:
        settle = service.reconcile_unknown if manual else service.settle
        return await settle(
            reservation.id,
            actual_amount=Decimal(amount),
            provider="fixture",
            provider_request_id="receipt-1",
            pricing_snapshot={"v": 1},
            usage={"input_tokens": 8},
            simulated=False,
        )

    db.scalar.side_effect = [reservation, day, month]
    first = asyncio.run(receipt(manual=reconciled))
    db.scalar.side_effect = [reservation, day, first] * 3
    assert asyncio.run(receipt(manual=reconciled)) is first
    if reconciled:
        with pytest.raises(BudgetError, match="conflicting receipt"):
            asyncio.run(receipt(manual=False))
    with pytest.raises(BudgetError, match="conflicting receipt"):
        asyncio.run(receipt(manual=False, amount="0.13"))
    db.add.assert_called_once_with(first)
    assert reservation.state == "settled"
    for period in (day, month):
        assert period.reserved_amount == 0
        assert period.spent_amount == Decimal("1.12")


def test_old_attempt_cannot_overwrite_newer_chapter_or_clear_inflight() -> None:
    database, db = _database()
    runtime = TaskRuntime(database, limits=MagicMock())
    claim = ClaimedAttempt(uuid4(), uuid4(), 1, 1, 1, "old", {}, 1, "batch_analysis")
    task = Task(
        id=claim.task_id,
        state=TaskState.RUNNING,
        control=TaskControl.NONE,
        dispatch_generation=1,
        result_manifest={},
    )
    old = TaskAttempt(id=claim.attempt_id, state=AttemptState.RUNNING, fence=1)
    current = replace(claim, attempt_id=uuid4(), attempt_no=2, fence=2, worker_id="new")
    newer = TaskAttempt(id=current.attempt_id, state=AttemptState.RUNNING, fence=2)
    db.scalar.side_effect = [task, newer, 2, True, task, newer, 2, True, task, old, 2]
    saved: dict[str, object] = {"run_id": str(uuid4()), "output": {"title": "新尝试"}}
    asyncio.run(runtime.begin_workflow_step(current, WORKFLOW, "chapter_page:1"))
    asyncio.run(runtime.save_workflow_checkpoint(current, WORKFLOW, "chapter_page:0", saved))
    with pytest.raises(StaleFence):
        asyncio.run(runtime.save_workflow_checkpoint(claim, WORKFLOW, "chapter_page:0", {}))
    assert task.result_manifest["workflows"][WORKFLOW] == {
        "steps": {"chapter_page:0": saved},
        "inflight": ["chapter_page:1"],
    }
    assert task.result_manifest["side_effect_state"] == "submitted"
    db.rollback.assert_awaited_once()


def _agent(database: MagicMock) -> AgentRuntime:
    return AgentRuntime(
        database,
        resources=MagicMock(),
        prompts=MagicMock(),
        providers=MagicMock(),
        budgets=MagicMock(),
        tools=MagicMock(),
        validator=MagicMock(),
    )


def test_late_finish_preserves_recovery_terminal_state() -> None:
    database, db = _database()
    agent = _agent(database)
    # 租约回收已将 LOST 尝试的 AgentRun 关闭。旧进程收到迟到响应后才走到 _finish_run。
    closed = datetime(2026, 1, 1, tzinfo=UTC)
    run = AgentRun(id=uuid4(), state=AgentRunState.UNKNOWN_EXTERNAL.value, finished_at=closed)
    db.scalar.return_value = run
    asyncio.run(agent._finish_run(run.id, AgentRunState.VALIDATED))
    assert (run.state, run.finished_at) == (AgentRunState.UNKNOWN_EXTERNAL.value, closed)
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("state", [s for s in AgentRunState if s != AgentRunState.RUNNING])
def test_running_agent_finishes_normally_once(state: AgentRunState) -> None:
    database, db = _database()
    run = AgentRun(id=uuid4(), state=AgentRunState.RUNNING.value)
    db.scalar.return_value = run
    agent = _agent(database)
    asyncio.run(agent._finish_run(run.id, state))
    assert run.state == state.value
    closed = run.finished_at
    assert closed is not None
    assert closed.tzinfo is UTC
    asyncio.run(agent._finish_run(run.id, state))
    assert run.finished_at == closed
    db.commit.assert_awaited_once()


@pytest.mark.parametrize("winner", [AgentRunState.VALIDATED, AgentRunState.UNKNOWN_EXTERNAL])
def test_competing_finishes_observe_the_first_locked_result(winner: AgentRunState) -> None:
    # 用两个独立会话模拟行锁，第二个结束请求在第一个提交前到达。
    database, first = _database()
    _, second = _database()
    database.session_factory.side_effect = [first, second]
    run = AgentRun(id=uuid4(), state=AgentRunState.RUNNING.value)
    agent = _agent(database)
    other = (
        AgentRunState.UNKNOWN_EXTERNAL
        if winner == AgentRunState.VALIDATED
        else AgentRunState.VALIDATED
    )

    async def compete() -> None:
        waiting, committed = asyncio.Event(), asyncio.Event()

        async def commit() -> None:
            await waiting.wait()
            committed.set()

        async def read_after_commit(statement: object) -> AgentRun:
            waiting.set()
            await committed.wait()
            assert "FOR UPDATE" in str(statement)
            return run

        first.scalar.return_value = run
        first.commit.side_effect = commit
        second.scalar.side_effect = read_after_commit
        async with asyncio.timeout(2):
            await asyncio.gather(
                agent._finish_run(run.id, winner), agent._finish_run(run.id, other)
            )

    asyncio.run(compete())
    assert run.state == winner.value
    first.commit.assert_awaited_once()
    second.commit.assert_not_awaited()
