from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest

from finintel.ai.errors import ToolDenied, ToolInputInvalid, ToolNotRegistered
from finintel.ai.models import ApprovalSet, RunMode
from finintel.ai.resources import AIResources
from finintel.ai.tools import ToolRegistry, ToolRunContext

ROOT = Path(__file__).resolve().parents[2]


def context(
    *,
    mode: RunMode,
    task_tools: set[str],
    user_tools: set[str],
    capabilities: set[str],
) -> ToolRunContext:
    return ToolRunContext(
        agent_run_id=uuid.uuid4(),
        tool_call_id=uuid.uuid4(),
        mode=mode,
        approvals=ApprovalSet(
            task_allowed_tools=frozenset(task_tools),
            user_authorized_tools=frozenset(user_tools),
            provider_capabilities=frozenset(capabilities),
        ),
        anchor_refs=frozenset({"a1"}),
        entity_refs=frozenset({"stock-1"}),
        data_refs=frozenset({"a1", "a2"}),
        ref_values={"a1": "100", "a2": "110", "stock-1": "示例股份"},
    )


def test_knowledge_mode_cannot_execute_web_or_financial_tool() -> None:
    tools = ToolRegistry(AIResources(ROOT))
    with pytest.raises(ToolDenied, match="mode knowledge"):
        tools.authorize(
            name="search_web",
            arguments={"query": "测试", "provider": "auto", "from": None, "to": None, "limit": 5},
            context=context(
                mode=RunMode.KNOWLEDGE,
                task_tools={"search_web"},
                user_tools={"search_web"},
                capabilities={"search"},
            ),
            budget_available=True,
        )


def test_user_and_provider_permissions_are_intersected() -> None:
    tools = ToolRegistry(AIResources(ROOT))
    execution_context = context(
        mode=RunMode.WEB,
        task_tools={"search_web"},
        user_tools=set(),
        capabilities={"search"},
    )
    with pytest.raises(ToolDenied, match="user"):
        tools.authorize(
            name="search_web",
            arguments={"query": "测试", "provider": "auto", "from": None, "to": None, "limit": 5},
            context=execution_context,
            budget_available=True,
        )


def test_tool_schema_and_reference_scope_fail_closed() -> None:
    tools = ToolRegistry(AIResources(ROOT))
    execution_context = context(
        mode=RunMode.DEEP,
        task_tools={"calculate"},
        user_tools={"calculate"},
        capabilities={"compute"},
    )
    with pytest.raises(ToolInputInvalid, match="frozen scope"):
        tools.authorize(
            name="calculate",
            arguments={
                "operation": "sum",
                "input_refs": ["not-allowed"],
                "options": {"baseline": None, "method": None, "rule_ref": None},
            },
            context=execution_context,
            budget_available=True,
        )
    with pytest.raises(ToolNotRegistered):
        tools.authorize(
            name="exec_shell",
            arguments={},
            context=execution_context,
            budget_available=True,
        )


def test_fake_calculate_is_local_and_decimal_deterministic() -> None:
    tools = ToolRegistry(AIResources(ROOT))
    execution_context = context(
        mode=RunMode.DEEP,
        task_tools={"calculate"},
        user_tools={"calculate"},
        capabilities={"compute"},
    )
    arguments = {
        "operation": "sum",
        "input_refs": ["a1", "a2"],
        "options": {"baseline": None, "method": "arithmetic", "rule_ref": None},
    }
    tools.authorize(
        name="calculate",
        arguments=arguments,
        context=execution_context,
        budget_available=True,
    )
    result = asyncio.run(
        tools.execute(name="calculate", arguments=arguments, context=execution_context)
    )
    assert result.status == "ok"
    assert result.data is not None
    assert result.data["value"] == "210"


@pytest.mark.parametrize("provider", ["auto", "deepseek", "brave"])
def test_search_provider_contract(provider: str) -> None:
    tools = ToolRegistry(AIResources(ROOT))
    scope = context(
        mode=RunMode.WEB,
        task_tools={"search_web"},
        user_tools={"search_web"},
        capabilities={"search"},
    )
    arguments: dict[str, object] = {
        "query": "示例政策",
        "provider": provider,
        "from": None,
        "to": None,
        "limit": 5,
    }
    if provider == "brave":
        with pytest.raises(ToolInputInvalid):
            tools.validate_arguments(name="search_web", arguments=arguments, context=scope)
    else:
        tools.validate_arguments(name="search_web", arguments=arguments, context=scope)
