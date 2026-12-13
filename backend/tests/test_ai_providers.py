from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest

from finintel.ai.errors import ProviderCallError
from finintel.ai.models import ChatMessage, ChatRequest, ProviderCapability
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistration,
    ProviderRegistry,
)


def chat_request(*, timeout: float = 1) -> ChatRequest:
    return ChatRequest(
        request_key="request-1",
        model_id="fake-model-v1",
        messages=(ChatMessage(role="user", content="测试"),),
        response_schema={"type": "object"},
        max_output_tokens=100,
        timeout_seconds=timeout,
        metadata={
            "fake_chat_output": {
                "decision": "refuse",
                "reason": "synthetic",
            }
        },
    )


def registry(provider: FakeProvider) -> ProviderRegistry:
    result = ProviderRegistry()
    result.register(
        ProviderRegistration(
            capability=ProviderCapability.CHAT,
            provider_name=provider.provider_name,
            model_id="fake-model-v1",
            config_version="fake-v1",
            provider=provider,
        ),
        default=True,
    )
    result.route_role(
        "fast",
        capability=ProviderCapability.CHAT,
        provider_name="fake",
        model_id="fake-model-v1",
    )
    return result


def test_fake_chat_is_deterministic_and_marks_simulated_cost() -> None:
    provider = FakeProvider(FakeProviderSettings(unit_cost=Decimal("1")))
    first = asyncio.run(registry(provider).chat(chat_request(), role="fast"))
    second = asyncio.run(registry(provider).chat(chat_request(), role="fast"))
    assert first.content == second.content
    assert first.provider_request_id == second.provider_request_id
    assert first.simulated is True
    assert first.pricing_snapshot["real_supplier_spend"] is False


def test_fake_provider_rate_limit_and_before_send_faults_are_structured() -> None:
    provider = FakeProvider(FakeProviderSettings(fault="rate_limited"))
    with pytest.raises(ProviderCallError) as captured:
        asyncio.run(registry(provider).chat(chat_request(), role="fast"))
    assert captured.value.code == "PROVIDER_RATE_LIMITED"
    assert captured.value.stage == "before_send"


def test_fake_provider_timeout_is_after_send_and_cost_unknown() -> None:
    provider = FakeProvider(FakeProviderSettings(latency_seconds=0.2))
    with pytest.raises(ProviderCallError) as captured:
        asyncio.run(registry(provider).chat(chat_request(timeout=0.01), role="fast"))
    assert captured.value.code == "PROVIDER_TIMEOUT_AFTER_SEND"
    assert captured.value.cost_unknown is True
