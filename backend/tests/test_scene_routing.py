import asyncio
import json
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Literal
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest
from pydantic import SecretStr, ValidationError

from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.models import (
    AgentLimits,
    AgentRequest,
    ApprovalSet,
    PromptEnvelope,
    ProviderCapability,
    ProviderUsage,
    RunMode,
)
from finintel.ai.providers import ProviderRegistration, ProviderRegistry
from finintel.ai.resources import AIResources
from finintel.ai.runtime import AgentRuntime
from finintel.ai.scene_routing import MAX_ROUTE_OUTPUT_TOKENS, SceneRoute, model_scene
from finintel.ai.service_policy import PolicyVersion, ServicePolicy
from finintel.ai.service_runtime import RuntimeServiceValues
from finintel.ai.tools import ToolRegistry
from finintel.ai.validation import OutputValidator
from finintel.db.models import DocumentVersion, TranscriptSegment
from finintel.transcription.real_correction import RealCorrection, build_envelope
from test_ai_prompts import resources, snapshot
from test_real_correction import _pilot


def test_scenes_and_upgrade() -> None:
    manifest = AIResources(Path(__file__).resolve().parents[2]).manifest
    scenes = {t.code: model_scene(t) for t in manifest.templates}
    assert scenes["PT-025"].integration == "pilot"
    assert scenes["PT-022"].defaults.model == "pro"
    assert scenes["PT-012"].vision
    route = scenes["PT-025"].defaults
    assert route.model == "flash"
    assert not route.thinking
    values = {**route.model_dump(), "upgrade_chars": 500}
    for votes in ({}, {"0" * 64: "tie"}, {"0" * 64: "pro", "1" * 64: "flash"}, {"bad": "pro"}):
        with pytest.raises(ValidationError):
            SceneRoute.model_validate({**values, "comparisons": votes})
    eligible = SceneRoute.model_validate({**values, "comparisons": {"0" * 64: "pro"}})
    assert eligible.choose(499) == "flash"
    assert eligible.choose(500) == "pro"
    policy = ServicePolicy(routes={"PT-025": eligible})
    assert ServicePolicy.model_validate_json(policy.model_dump_json()) == policy
    assert "routes" not in ServicePolicy().model_dump()


def test_summary_route_and_provider_allow_provider_maximum_output_limit() -> None:
    assert MAX_ROUTE_OUTPUT_TOKENS == 393216
    route = SceneRoute(
        model="flash",
        thinking=True,
        max_tokens=MAX_ROUTE_OUTPUT_TOKENS,
        timeout_seconds=180,
        upgrade_chars=0,
        comparisons={},
    )
    assert route.max_tokens == 393216
    with pytest.raises(ValidationError):
        SceneRoute.model_validate({**route.model_dump(), "max_tokens": MAX_ROUTE_OUTPUT_TOKENS + 1})
    provider = DeepSeekCorrectionProvider(SecretStr("fixture"), _pilot())
    from finintel.ai.models import ChatMessage, ChatRequest

    request = ChatRequest(
        request_key="summary-max",
        model_id="deepseek-flash",
        messages=(ChatMessage(role="system", content="请返回 JSON。"),),
        response_schema={},
        max_output_tokens=MAX_ROUTE_OUTPUT_TOKENS,
        timeout_seconds=180,
    )
    asyncio.run(provider.close())
    assert provider.estimate_chat(request).currency == "CNY"


def test_summary_leaf_keeps_provider_maximum_output_limit() -> None:
    """Flash 叶子可用满供应商最大值，不能再静默压回较小值。"""

    async def run() -> None:
        assets = resources()
        route = SceneRoute(
            model="flash",
            thinking=False,
            max_tokens=MAX_ROUTE_OUTPUT_TOKENS,
            timeout_seconds=180,
            upgrade_chars=0,
            comparisons={},
        )
        policy = PolicyVersion(
            revision=18,
            published_at=None,
            policy=ServicePolicy(routes={"PT-010": route}),
        )
        db = MagicMock()
        db.session.return_value.__aenter__.return_value.scalar = AsyncMock(
            return_value=policy.model_dump(mode="json")
        )
        compiler = MagicMock()
        providers = MagicMock()
        providers.registration_for_role.return_value = MagicMock(provider_name="deepseek")
        runtime = AgentRuntime(
            db,
            resources=assets,
            prompts=MagicMock(),
            providers=providers,
            budgets=MagicMock(),
            tools=MagicMock(),
            validator=MagicMock(),
            compiler=compiler,
        )
        compiled = MagicMock()
        compiled.messages = (MagicMock(content="系统"), MagicMock(content="材料"))
        compiler.compile.return_value = compiled
        request = AgentRequest(
            task_code="PT-010",
            model_role="live_analysis",
            mode=RunMode.PIPELINE,
            envelope=PromptEnvelope(
                task_code="PT-010",
                mode=RunMode.PIPELINE,
                as_of=datetime(2026, 12, 24, tzinfo=UTC),
                knowledge_cutoff=None,
                payload={},
            ),
            limits=AgentLimits(
                max_rounds=1,
                max_output_tokens=MAX_ROUTE_OUTPUT_TOKENS,
                max_total_tokens=2 * (46000 + MAX_ROUTE_OUTPUT_TOKENS),
                deadline_seconds=180,
            ),
            approvals=ApprovalSet(
                task_allowed_tools=frozenset(),
                user_authorized_tools=frozenset(),
                provider_capabilities=frozenset(),
            ),
            analysis_content_cap=(uuid4(), Decimal("1"), 2),
        )
        claim = MagicMock(
            input_manifest={"runtime_handler": "live.analysis", "external_side_effects": True}
        )
        captured: dict[str, object] = {}
        chat = MagicMock(
            reservation_id=None,
            simulated_cost=False,
            cost_unknown=False,
        )
        chat.response.finish_reason = "length"
        chat.response.content = "{"
        chat.response.usage = ProviderUsage()

        async def fake_chat(*, request: AgentRequest, thinking: bool, **_: object) -> object:
            captured.update(
                limits=request.limits.max_output_tokens, role=request.model_role, thinking=thinking
            )
            return chat

        with (
            patch.object(runtime, "_create_run", new=AsyncMock(return_value=uuid4())),
            patch.object(runtime, "_finish_run", new=AsyncMock()),
            patch.object(runtime, "_chat_with_budget", side_effect=fake_chat),
        ):
            await runtime.run(request, claim, frozen_snapshot=snapshot("PT-010"))

        assert captured == {
            "limits": MAX_ROUTE_OUTPUT_TOKENS,
            "role": "live_analysis",
            "thinking": False,
        }

    asyncio.run(run())


@pytest.mark.parametrize(
    ("code", "base_role", "handler", "model", "thinking", "max_tokens", "timeout"),
    [
        ("PT-003", "live_analysis", "live.analysis", "pro", False, 12001, 95),
        ("PT-004", "live_analysis", "live.analysis", "flash", True, 13002, 105),
        (
            "PT-010",
            "live_analysis",
            "live.analysis",
            "flash",
            True,
            MAX_ROUTE_OUTPUT_TOKENS,
            180,
        ),
        ("PT-025", "live_correction", "live_correct_real", "pro", True, 14003, 55),
        (
            "PT-026",
            "live_reading_layout",
            "transcript.reading_layout",
            "flash",
            False,
            15004,
            65,
        ),
        ("PT-027", "live_analysis", "live.partial_report", "pro", True, 16005, 115),
    ],
)
def test_every_prompt_scene_reads_published_model_settings(
    code: str,
    base_role: str,
    handler: str,
    model: Literal["flash", "pro"],
    thinking: bool,
    max_tokens: int,
    timeout: int,
) -> None:
    """正式调用的模型、thinking、输出上限和超时只取已发布场景设置。"""

    async def run() -> None:
        assets = resources()
        route = SceneRoute(
            model=model,
            thinking=thinking,
            max_tokens=max_tokens,
            timeout_seconds=timeout,
            upgrade_chars=0,
            comparisons={},
        )
        policy = PolicyVersion(
            revision=19,
            published_at=None,
            policy=ServicePolicy(routes={code: route}),
        )
        db = MagicMock()
        db.session.return_value.__aenter__.return_value.scalar = AsyncMock(
            return_value=policy.model_dump(mode="json")
        )
        compiler = MagicMock()
        compiler.compile.return_value.messages = (
            MagicMock(content="系统"),
            MagicMock(content="材料"),
        )
        providers = MagicMock()
        providers.registration_for_role.return_value = MagicMock(provider_name="deepseek")
        runtime = AgentRuntime(
            db,
            resources=assets,
            prompts=MagicMock(),
            providers=providers,
            budgets=MagicMock(),
            tools=MagicMock(),
            validator=MagicMock(),
            compiler=compiler,
        )
        request = AgentRequest(
            task_code=code,
            model_role=base_role,
            mode=RunMode.PIPELINE,
            envelope=PromptEnvelope(
                task_code=code,
                mode=RunMode.PIPELINE,
                as_of=datetime(2026, 12, 24, tzinfo=UTC),
                knowledge_cutoff=None,
                payload={},
            ),
            # 故意放小值；运行时必须改用已发布路由，而不是取两者较小值。
            limits=AgentLimits(
                max_rounds=2,
                max_input_tokens=12000,
                max_output_tokens=321,
                max_total_tokens=40000,
                deadline_seconds=11,
            ),
            approvals=ApprovalSet(
                task_allowed_tools=frozenset(),
                user_authorized_tools=frozenset(),
                provider_capabilities=frozenset(),
            ),
            analysis_content_cap=(uuid4(), Decimal("1"), 2),
        )
        claim = MagicMock(
            input_manifest={"runtime_handler": handler, "external_side_effects": True}
        )
        captured: dict[str, object] = {}
        chat = MagicMock(reservation_id=None, simulated_cost=False, cost_unknown=False)
        chat.response.finish_reason = "length"
        chat.response.content = "{"
        chat.response.usage = ProviderUsage()

        async def fake_chat(
            *, request: AgentRequest, thinking: bool, routed_scene: bool, **_: object
        ) -> object:
            captured.update(
                limits=request.limits,
                role=request.model_role,
                thinking=thinking,
                routed_scene=routed_scene,
            )
            return chat

        with (
            patch.object(runtime, "_create_run", new=AsyncMock(return_value=uuid4())),
            patch.object(runtime, "_finish_run", new=AsyncMock()),
            patch.object(runtime, "_chat_with_budget", side_effect=fake_chat),
        ):
            await runtime.run(request, claim, frozen_snapshot=snapshot(code))

        limits = captured["limits"]
        assert isinstance(limits, AgentLimits)
        assert limits.max_output_tokens == max_tokens
        assert limits.deadline_seconds == timeout
        assert limits.max_total_tokens == max(40000, 2 * (12000 + max_tokens))
        assert captured["role"] == (f"{base_role}.pro" if model == "pro" else base_role)
        assert captured["thinking"] is thinking
        assert captured["routed_scene"] is True

    asyncio.run(run())


def test_pro_independent_price() -> None:
    values = RuntimeServiceValues.model_validate(
        dict(
            model_id="deepseek-v4-pro",
            endpoint="https://api.deepseek.com/chat/completions",
            price_version="test",
            input_per_million="5",
            output_per_million="12",
        )
    )
    assert values.service_key == "deepseek.pro"
    with pytest.raises(ValidationError):
        RuntimeServiceValues.model_validate({**values.model_dump(), "input_per_million": None})


@pytest.mark.parametrize(
    ("manual", "expected"), [(False, "deepseek-v4-pro"), (True, "deepseek-flash")]
)
def test_correction_dispatch(manual: bool, expected: str) -> None:
    async def run() -> None:
        assets = resources()
        tools = ToolRegistry(assets)
        segment = TranscriptSegment(id=uuid4(), part_no=1, start_ms=0, end_ms=30000)
        raw = DocumentVersion(id=uuid4(), body="现在关注融资融券。")
        spec = RealCorrection(
            session_id=uuid4(),
            content_id=uuid4(),
            segment_id=segment.id,
            raw_version_id=raw.id,
            anchor_id=uuid4(),
            seed_hash="fixture",
        )
        envelope = build_envelope(segment, raw, spec, {}, (), ())
        request = AgentRequest(
            task_code="PT-025",
            model_role="live_correction",
            mode=RunMode.PIPELINE,
            envelope=envelope,
            limits=AgentLimits(max_rounds=1, max_output_tokens=1600),
            approvals=ApprovalSet(
                task_allowed_tools=frozenset(),
                user_authorized_tools=frozenset(),
                provider_capabilities=frozenset(),
            ),
        )
        route = SceneRoute(
            model="flash",
            thinking=True,
            max_tokens=2000,
            timeout_seconds=300,
            upgrade_chars=1,
            comparisons={"1" * 64: "pro"},
        )
        policy = PolicyVersion(
            revision=5, published_at=None, policy=ServicePolicy(routes={"PT-025": route})
        )
        db = MagicMock()
        db.session.return_value.__aenter__.return_value.scalar = AsyncMock(
            return_value=policy.model_dump(mode="json")
        )
        budget = AsyncMock()
        budget.reserve.return_value.id = uuid4()
        providers = ProviderRegistry()
        calls = []

        def chat(req: httpx.Request) -> httpx.Response:
            body = json.loads(req.content)
            calls.append(body["model"])
            assert body["thinking"] == {"type": "enabled"}
            # 设置是权威值：既可以低于调用方默认值，也可以高于它。
            assert body["max_tokens"] == 2000
            assert req.extensions["timeout"]["read"] == 300
            data = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
            output = {"segment_ref": data["payload"]["segment_refs"][0], "proposals": []}
            return httpx.Response(
                200,
                json={
                    "id": "fixture",
                    "model": expected,
                    "choices": [
                        {"message": {"content": json.dumps(output)}, "finish_reason": "stop"}
                    ],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 6},
                },
            )

        provider = DeepSeekCorrectionProvider(
            SecretStr("fixture"), _pilot(), model_id=expected, transport=httpx.MockTransport(chat)
        )
        try:
            providers.register(
                ProviderRegistration(
                    capability=ProviderCapability.CHAT,
                    provider_name="deepseek",
                    model_id=expected,
                    config_version="v1",
                    provider=provider,
                )
            )
            providers.route_role(
                "live_correction" if manual else "live_correction.pro",
                provider_name="deepseek",
                model_id=expected,
            )
            runtime = AgentRuntime(
                db,
                resources=assets,
                prompts=MagicMock(),
                providers=providers,
                budgets=budget,
                tools=tools,
                validator=OutputValidator(assets, tools),
            )
            claim = MagicMock(
                input_manifest={
                    "runtime_handler": "prompt.review" if manual else "live_correct_real"
                }
            )
            with (
                patch.object(runtime, "_create_run", return_value=uuid4()) as create,
                patch.object(runtime, "_finish_run"),
            ):
                result = await runtime.run(request, claim, frozen_snapshot=snapshot("PT-025"))
                frozen = create.call_args.kwargs["provider_snapshot"]
                assert frozen["model_id"] == expected
                assert frozen["policy_revision"] == 5
                assert frozen["thinking"]
                assert result.output is not None, result.reason
                assert calls == [expected]
                budget.settle.assert_awaited_once()
        finally:
            await provider.close()

    asyncio.run(run())
