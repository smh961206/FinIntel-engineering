"""隔离持久层和外部适配器，运行真实 Agent 循环和工具状态分支。"""

import asyncio
import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, Mock, patch

import pytest

from finintel.ai.budget import BudgetReservation
from finintel.ai.errors import FailureStage, ProviderCallError
from finintel.ai.models import (
    AgentLimits,
    AgentOutcomeKind,
    ProviderEstimate,
    ProviderUsage,
    ToolCallState,
    ToolResultEnvelope,
)
from finintel.ai.runtime import AgentRuntime


@pytest.fixture
def runtime() -> Mock:
    agent = Mock(
        spec=AgentRuntime,
        resources=Mock(),
        prompts=Mock(),
        compiler=Mock(),
        providers=Mock(),
        tools=Mock(),
    )
    agent._execute_tool = AgentRuntime._execute_tool.__get__(agent)
    agent._create_run.return_value = uuid.uuid4()
    agent._create_tool_call.return_value = uuid.uuid4()
    agent.resources.tool.return_value.paid = True
    agent.resources.tool.return_value.timeout_seconds = 1
    agent.compiler.compile.return_value.prompt_version_ids = ()
    agent.prompts.published_snapshot = AsyncMock(
        return_value=Mock(versions=(), template=Mock(code="PT-001"))
    )
    agent.tools.execute = AsyncMock()
    agent.tools.estimate.return_value = ProviderEstimate(
        amount=Decimal("0.02"), currency="CNY", pricing_snapshot={}, simulated=True
    )
    agent.budgets = AsyncMock()
    agent.budgets.reserve.return_value = BudgetReservation(
        uuid.uuid4(), "test", Decimal("0.02"), "CNY", "reserved"
    )
    chat = agent._chat_with_budget.return_value
    chat.reservation_id = None
    chat.cost_unknown = chat.simulated_cost = False
    chat.response.usage = ProviderUsage()
    chat.response.finish_reason = "stop"
    chat.response.content = '{"decision":"tool","tool_name":"quote","arguments":{}}'
    return agent


def run_agent(agent: Mock) -> AgentOutcomeKind:
    request = Mock(
        task_code="PT-001",
        model_role="fast",
        limits=AgentLimits(max_rounds=3, max_tool_calls=2),
        fake_chat_outputs=(),
    )
    with (
        patch("finintel.ai.runtime._tool_context"),
        patch("finintel.ai.runtime._initial_messages", return_value=[]),
    ):
        outcome = asyncio.run(AgentRuntime.run(agent, request, Mock()))
    if outcome.kind == AgentOutcomeKind.UNKNOWN_EXTERNAL:
        assert outcome.trace.cost_unknown
        assert outcome.trace.reservation_ids == (agent.budgets.reserve.return_value.id,)
        expected = (
            (agent._create_tool_call.return_value,) if agent._create_tool_call.await_count else ()
        )
        assert outcome.trace.tool_call_ids == expected
    return outcome.kind


@pytest.mark.parametrize("error", [RuntimeError(), TimeoutError(), None, asyncio.CancelledError()])
def test_unknown_stops_paid_loop(runtime: Mock, error: BaseException | None) -> None:
    runtime.tools.execute.side_effect = error
    runtime.tools.execute.return_value = ToolResultEnvelope(
        status="unknown", tool_name="quote", request_ref="test", data=None, retryable=True
    )
    if isinstance(error, asyncio.CancelledError):
        with pytest.raises(asyncio.CancelledError):
            run_agent(runtime)
    else:
        assert run_agent(runtime) == AgentOutcomeKind.UNKNOWN_EXTERNAL
    runtime._chat_with_budget.assert_awaited_once()
    runtime.tools.execute.assert_awaited_once()
    runtime.budgets.mark_unknown.assert_awaited_once_with(runtime.budgets.reserve.return_value.id)
    runtime.budgets.settle.assert_not_awaited()
    runtime.budgets.release_confirmed_not_sent.assert_not_awaited()
    runtime._finish_tool_call.assert_awaited_once()
    _, state, result = runtime._finish_tool_call.await_args.args
    assert state == ToolCallState.UNKNOWN
    assert not result.retryable


def test_unsent_releases_only(runtime: Mock) -> None:
    runtime.tools.execute.side_effect = ProviderCallError(
        "UNSENT", "unsent", stage=FailureStage.BEFORE_SEND, retryable=True
    )
    assert run_agent(runtime) == AgentOutcomeKind.RETRYABLE_FAILURE
    runtime.budgets.release_confirmed_not_sent.assert_awaited_once_with(
        runtime.budgets.reserve.return_value.id
    )
    runtime.budgets.mark_unknown.assert_not_awaited()
    runtime.budgets.settle.assert_not_awaited()


def test_missing_estimate_blocks_execution(runtime: Mock) -> None:
    runtime.tools.estimate.return_value = None
    assert run_agent(runtime) == AgentOutcomeKind.WAITING_AUTH
    runtime.tools.execute.assert_not_awaited()
    runtime.budgets.reserve.assert_not_awaited()


def test_unknown_model_cost_blocks_followup_and_repair(runtime: Mock) -> None:
    chat = runtime._chat_with_budget.return_value
    chat.cost_unknown = True
    chat.reservation_id = runtime.budgets.reserve.return_value.id
    assert run_agent(runtime) == AgentOutcomeKind.UNKNOWN_EXTERNAL
    runtime._chat_with_budget.assert_awaited_once()
    runtime._create_tool_call.assert_not_awaited()
    runtime.tools.execute.assert_not_awaited()


def test_last_allowed_round_reports_validation_error_without_phantom_repair(
    runtime: Mock,
) -> None:
    chat = runtime._chat_with_budget.return_value
    chat.response.content = "{broken"
    request = Mock(
        task_code="PT-001",
        model_role="fast",
        limits=AgentLimits(max_rounds=1, max_tool_calls=0),
        fake_chat_outputs=(),
    )
    with patch("finintel.ai.runtime._initial_messages", return_value=[]):
        outcome = asyncio.run(AgentRuntime.run(runtime, request, Mock()))

    assert outcome.kind == AgentOutcomeKind.FAILURE
    assert outcome.trace.rounds == 1
    assert outcome.trace.repair_attempts == 0
    assert "agent decision is invalid" in (outcome.reason or "")
    assert "round limit" not in (outcome.reason or "")
    runtime._chat_with_budget.assert_awaited_once()


def test_configured_second_round_repairs_invalid_decision(runtime: Mock) -> None:
    first = runtime._chat_with_budget.return_value
    first.response.content = "{broken"
    second = Mock(
        reservation_id=None,
        cost_unknown=False,
        simulated_cost=False,
        response=Mock(
            usage=ProviderUsage(),
            finish_reason="stop",
            content='{"decision":"final","output":{"ok":true}}',
        ),
    )
    runtime._chat_with_budget.side_effect = [first, second]
    runtime.validator = Mock()
    runtime.validator.validate_output.side_effect = lambda output, **kwargs: output
    runtime.compiler.compile.return_value.schema_id = "fixture"
    request = Mock(
        task_code="PT-001",
        model_role="fast",
        limits=AgentLimits(max_rounds=2, max_tool_calls=0),
        fake_chat_outputs=(),
    )
    with (
        patch("finintel.ai.runtime._initial_messages", return_value=[]),
        patch("finintel.ai.runtime._repair_messages", return_value=[Mock()]) as repair,
    ):
        outcome = asyncio.run(AgentRuntime.run(runtime, request, Mock()))

    assert outcome.kind == AgentOutcomeKind.VALIDATED
    assert outcome.trace.rounds == 2
    assert outcome.trace.repair_attempts == 1
    assert outcome.output == {"ok": True}
    repair.assert_called_once()
    assert runtime._chat_with_budget.await_count == 2


def test_timeline_extra_data_after_repair_rejects_both_outputs(runtime: Mock) -> None:
    runtime.prompts.published_snapshot.return_value.template.code = "PT-003"
    valid = '{"decision":"final","output":{"operations":[{"op":"APPEND"}]}}'
    reservations = (uuid.uuid4(), uuid.uuid4())
    runtime._chat_with_budget.side_effect = [
        Mock(
            reservation_id=reservation,
            cost_unknown=False,
            simulated_cost=True,
            response=Mock(usage=ProviderUsage(), finish_reason="stop", content=content),
        )
        for reservation, content in zip(reservations, [valid[:-1], valid + "}"], strict=True)
    ]
    request = Mock(
        task_code="PT-003",
        model_role="fast",
        limits=AgentLimits(max_rounds=3, max_tool_calls=0, max_repairs=1),
        fake_chat_outputs=(),
    )
    with patch("finintel.ai.runtime._initial_messages", return_value=[]):
        outcome = asyncio.run(AgentRuntime.run(runtime, request, Mock()))
    assert runtime._chat_with_budget.await_count == 2
    repair = runtime._chat_with_budget.await_args_list[1].kwargs["messages"]
    assert repair[-2].content == valid[:-1]
    assert "缺少一个右花括号" in repair[-1].content
    assert outcome.kind == AgentOutcomeKind.FAILURE
    assert "多出一个右花括号" in (outcome.reason or "")
    assert outcome.trace.repair_attempts == 1
    assert outcome.trace.reservation_ids == reservations
    assert outcome.output is None
    runtime._create_tool_call.assert_not_awaited()
