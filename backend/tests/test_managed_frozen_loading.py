"""加载已冻结路由的离线验收，运行请求在创建运行记录前截断。"""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai.models import AgentLimits, AgentRequest, ApprovalSet, PromptEnvelope, RunMode
from finintel.ai.runtime import AgentRuntime
from finintel.ai.scene_routing import FrozenRoute, default_route
from finintel.ai.service_policy import freeze_task_route


@pytest.mark.parametrize("change", [None, "session_id", "digest", "base", "summary_stage"])
def test_summary_child_loads_only_its_own_frozen_policy(change: str | None) -> None:
    db = AsyncMock()
    stage = {
        "code": "PT-010",
        "session_id": str(uuid4()),
        "digest": "original",
        "base": str(uuid4()),
        "summary_stage": "detail",
    }
    frozen = FrozenRoute(code="PT-010", revision=7, route=default_route("PT-010")).model_dump(
        mode="json"
    )
    db.get.return_value = MagicMock(
        kind="live.summary",
        state="SUCCESS",
        input_manifest={"semantic_inputs": stage, "chat_policy": frozen},
    )
    child = {**stage, "stage_root": str(uuid4())}
    if change:
        child[change] = str(uuid4())
    manifest: dict[str, object] = {"runtime_handler": "live.analysis", "semantic_inputs": child}
    if change:
        with pytest.raises(ValueError, match="冻结范围不同"):
            asyncio.run(freeze_task_route(db, manifest))
        assert "chat_policy" not in manifest
    else:
        asyncio.run(freeze_task_route(db, manifest))
        assert manifest["chat_policy"] == frozen
    db.scalar.assert_not_awaited()


@pytest.mark.parametrize(
    ("code", "handler", "role"),
    [
        ("PT-025", "live_correct_real", "live_correction"),
        ("PT-026", "transcript.reading_layout", "live_reading_layout"),
    ],
)
@pytest.mark.parametrize("model", ["flash", "pro"])
def test_historical_task_keeps_frozen_model_and_limits(
    monkeypatch: pytest.MonkeyPatch, code: str, handler: str, role: str, model: str
) -> None:
    database, providers = MagicMock(), MagicMock()
    route = {
        **default_route(code).model_dump(),
        "model": model,
        "thinking": True,
        "max_tokens": 4800,
        "timeout_seconds": 111,
        "auto_apply": False,
    }
    manifest = {
        "runtime_handler": handler,
        "chat_policy": {"code": code, "revision": 3, "route": route},
    }
    original = deepcopy(manifest)
    # 如果误读新策略，将切换到另一模型。
    published = database.session.return_value.__aenter__.return_value
    published.scalar = AsyncMock(
        return_value={
            "revision": 9,
            "published_at": None,
            "policy": {"routes": {code: {**route, "model": "flash" if model == "pro" else "pro"}}},
        }
    )
    runtime = AgentRuntime(
        database,
        resources=MagicMock(),
        prompts=MagicMock(),
        providers=providers,
        budgets=MagicMock(),
        tools=MagicMock(),
        validator=MagicMock(),
        compiler=MagicMock(),
    )
    request = AgentRequest(
        task_code=code,
        model_role=role,
        mode=RunMode.PIPELINE,
        envelope=PromptEnvelope(
            task_code=code,
            mode=RunMode.PIPELINE,
            payload={},
            as_of=datetime(2026, 12, 28, tzinfo=UTC),
            knowledge_cutoff=None,
        ),
        limits=AgentLimits(max_rounds=1),
        approvals=ApprovalSet(
            task_allowed_tools=frozenset(),
            user_authorized_tools=frozenset(),
            provider_capabilities=frozenset(),
        ),
    )
    snapshot = MagicMock()
    snapshot.template.code = code
    capture = AsyncMock(side_effect=RuntimeError("已捕获快照"))
    monkeypatch.setattr(runtime, "_create_run", capture)
    with pytest.raises(RuntimeError, match="已捕获快照"):
        asyncio.run(
            runtime.run(request, MagicMock(input_manifest=manifest), frozen_snapshot=snapshot)
        )
    published.scalar.assert_not_awaited()
    providers.registration_for_role.assert_called_once_with(
        role + (".pro" if model == "pro" else "")
    )
    assert capture.await_args is not None
    recorded = capture.await_args.kwargs["provider_snapshot"]
    assert recorded["policy_revision"] == 3
    assert recorded["max_tokens"] == 4800
    assert recorded["timeout_seconds"] == 111
    assert recorded["thinking"] is True
    assert manifest == original
