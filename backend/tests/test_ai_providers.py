from __future__ import annotations

import asyncio
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import pytest
from pydantic import ValidationError

from finintel.ai.errors import ProviderCallError, ProviderCapabilityUnavailable, ProviderNotFound
from finintel.ai.models import ChatMessage, ChatRequest, FinancialRequest, ProviderCapability
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    FetchProvider,
    FinancialProvider,
    ProviderRegistration,
    ProviderRegistry,
    SearchProvider,
    register_fake_provider,
)
from finintel.ai.resources import AIResources, ModelRegistryConfig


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


def test_chat_queue_timeout_is_before_send() -> None:
    provider = FakeProvider(FakeProviderSettings(latency_seconds=0.3))
    routes = ProviderRegistry()
    routes.register(
        ProviderRegistration(
            capability=ProviderCapability.CHAT,
            provider_name=provider.provider_name,
            model_id="fake-model-v1",
            config_version="fake-v1",
            provider=provider,
            max_concurrency=1,
        ),
        default=True,
    )
    routes.route_role(
        "fast",
        capability=ProviderCapability.CHAT,
        provider_name="fake",
        model_id="fake-model-v1",
    )

    async def run() -> None:
        first = asyncio.create_task(routes.chat(chat_request(timeout=1), role="fast"))
        await asyncio.sleep(0.05)
        with pytest.raises(ProviderCallError) as captured:
            await routes.chat(chat_request(timeout=0.05), role="fast")
        assert captured.value.code == "PROVIDER_TIMEOUT_BEFORE_SEND"
        assert captured.value.stage == "before_send"
        await first

    asyncio.run(run())


@pytest.mark.parametrize("capability", [ProviderCapability.SEARCH, ProviderCapability.FETCH])
def test_web_registry_only_accepts_deepseek_or_offline_fake(capability: ProviderCapability) -> None:
    routes = ProviderRegistry()
    for name in ("brave", "http", "hithink", "fake", "deepseek"):
        adapter = Mock(
            spec=SearchProvider if capability == ProviderCapability.SEARCH else FetchProvider
        )
        adapter.provider_name = name
        entry = ProviderRegistration(capability, name, "v1", "config", adapter)
        if name == "deepseek":
            routes.register(entry)
            assert routes.registration(capability) is entry
        else:
            with pytest.raises(ValueError, match=r"require DeepSeek|reserved for the offline"):
                routes.register(entry)
    with pytest.raises(ValueError, match="does not match"):
        routes.register(
            ProviderRegistration(capability, "deepseek", "v2", "config", FakeProvider())
        )
    offline = ProviderRegistry()
    register_fake_provider(offline)
    assert offline.registration(capability).provider_name == "fake"


@pytest.mark.parametrize("dataset", ["quote", "index", "financial_report", "filings"])
def test_hithink_is_explicit_and_never_falls_back(dataset: str) -> None:
    routes = ProviderRegistry(source_config("hithink"))
    adapter = financial_adapter("hithink")
    routes.register(adapter)
    request = FinancialRequest(
        request_key="fixture",
        dataset=dataset,
        entity_refs=("stock-1",),
        start_date="2026-01-05",
        end_date="2026-01-05",
        metric="example",
        timeout_seconds=1,
    )
    with pytest.raises(ProviderCapabilityUnavailable, match="explicit"):
        asyncio.run(routes.financial(request))
    with pytest.raises(ProviderNotFound):
        asyncio.run(routes.financial(request, provider_name="hithink", model_id="missing"))
    with pytest.raises(ProviderCapabilityUnavailable, match="unsupported"):
        asyncio.run(
            routes.financial(
                request.model_copy(update={"dataset": "margin"}),
                provider_name="hithink",
                model_id="v1",
            )
        )
    result = asyncio.run(routes.financial(request, provider_name="hithink", model_id="v1"))
    assert result.simulated
    assert isinstance(adapter.provider, FinancialProvider)
    assert isinstance(adapter.provider.query, AsyncMock)
    adapter.provider.query.assert_awaited_once_with(request)


def source_config(selection: object) -> ModelRegistryConfig:
    config = AIResources(Path(__file__).resolve().parents[2]).models.model_dump()
    return ModelRegistryConfig.model_validate({**config, "a_share_provider": selection})


def financial_adapter(name: str) -> ProviderRegistration:
    adapter = Mock(spec=FinancialProvider)
    adapter.provider_name = name
    adapter.query = AsyncMock(side_effect=FakeProvider().query)
    return ProviderRegistration(ProviderCapability.FINANCIAL, name, "v1", "config", adapter)


@pytest.mark.parametrize("selection", ["tushare", "hithink"])
def test_a_share_selection_is_exclusive(selection: str) -> None:
    config = source_config(selection)
    routes = ProviderRegistry(config)
    config.a_share_provider = "tushare" if selection == "hithink" else "hithink"
    for name in ("hithink", "tushare", "longbridge"):
        entry = financial_adapter(name)
        if name in {"hithink", "tushare"} and name != selection:
            with pytest.raises(ProviderCapabilityUnavailable, match="not selected"):
                routes.register(entry, default=True)
            with pytest.raises(ProviderNotFound):
                routes.registration(ProviderCapability.FINANCIAL, provider_name=name, model_id="v1")
        else:
            routes.register(entry)
            assert (
                routes.registration(ProviderCapability.FINANCIAL, provider_name=name, model_id="v1")
                is entry
            )


@pytest.mark.parametrize(
    "selection", [["hithink", "tushare"], "hithink,tushare", "auto", "disabled", "", None]
)
def test_invalid_a_share_selection_fails_closed(selection: object) -> None:
    with pytest.raises(ValidationError, match="a_share_provider"):
        source_config(selection)


def test_missing_selection_defaults_to_hithink_only() -> None:
    legacy = source_config("tushare").model_dump(exclude={"a_share_provider"})
    for config in (None, ModelRegistryConfig.model_validate(legacy)):
        routes = ProviderRegistry(config)
        routes.register(financial_adapter("hithink"))
        with pytest.raises(ProviderCapabilityUnavailable, match="not selected"):
            routes.register(financial_adapter("tushare"))


@pytest.mark.parametrize("name", ["sec", "edgar", "sec_edgar", "SEC-EDGAR"])
def test_removed_edgar_cannot_be_registered_as_financial_provider(name: str) -> None:
    routes = ProviderRegistry()
    longbridge = financial_adapter("longbridge")
    routes.register(longbridge)
    with pytest.raises(ProviderCapabilityUnavailable, match="SEC EDGAR"):
        routes.register(financial_adapter(name), default=True)
    assert routes.registration(ProviderCapability.FINANCIAL) is longbridge
    with pytest.raises(ProviderNotFound):
        routes.registration(ProviderCapability.FINANCIAL, provider_name=name, model_id="v1")
