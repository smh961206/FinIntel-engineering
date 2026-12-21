"""Compose the offline M0-06 AI stack without real provider access."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.handler import AgentTaskHandler
from finintel.ai.models import ProviderCapability
from finintel.ai.prompts import PromptCompiler, PromptVersionService
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistration,
    ProviderRegistry,
)
from finintel.ai.resources import AIResources
from finintel.ai.results import AgentResultPublisher
from finintel.ai.runtime import AgentRuntime
from finintel.ai.service_policy import read_policy
from finintel.ai.tools import FakeToolAdapterImpl, ToolRegistry
from finintel.ai.validation import OutputValidator
from finintel.db.models import ProviderConfig
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork


@dataclass(frozen=True, slots=True)
class AIStack:
    resources: AIResources
    providers: ProviderRegistry
    prompts: PromptVersionService
    budgets: BudgetService
    tools: ToolRegistry
    validator: OutputValidator
    runtime: AgentRuntime
    publisher: AgentResultPublisher
    handler: AgentTaskHandler


FAKE_BUDGET_LIMITS = BudgetLimits(Decimal("5.00"), Decimal("20.00"), "CNY")


async def build_fake_ai_stack(
    database: Database,
    *,
    repo_root: Path,
    budget_limits: BudgetLimits,
    fake_provider: FakeProvider | None = None,
    fake_tool_adapter: FakeToolAdapterImpl | None = None,
    model_id: str = "fake-model-v1",
) -> AIStack:
    resources = AIResources(repo_root)
    provider = fake_provider or FakeProvider(FakeProviderSettings())
    config_ids = await _ensure_fake_configs(database, model_id=model_id)
    async with database.session() as db:
        source = (await read_policy(db)).policy.a_share_provider
    if source:
        resources.models = resources.models.model_copy(update={"a_share_provider": source})
    providers = ProviderRegistry(resources.models)
    for capability in ProviderCapability:
        providers.register(
            ProviderRegistration(
                capability=capability,
                provider_name=provider.provider_name,
                model_id=model_id,
                config_version="fake-config-v1",
                provider=provider,
                max_concurrency=provider.settings.max_concurrency,
                provider_config_id=str(config_ids[capability]),
            ),
            default=True,
        )
    for role in ("fast", "vision", "research"):
        providers.route_role(
            role,
            capability=ProviderCapability.CHAT,
            provider_name=provider.provider_name,
            model_id=model_id,
        )
    prompts = PromptVersionService(database, resources)
    budgets = BudgetService(database, budget_limits)
    tools = ToolRegistry(resources, fake_tool_adapter or FakeToolAdapterImpl())
    validator = OutputValidator(resources, tools)
    compiler = PromptCompiler(resources)
    publisher = AgentResultPublisher(database)
    runtime = AgentRuntime(
        database,
        resources=resources,
        prompts=prompts,
        providers=providers,
        budgets=budgets,
        tools=tools,
        validator=validator,
        compiler=compiler,
    )
    return AIStack(
        resources=resources,
        providers=providers,
        prompts=prompts,
        budgets=budgets,
        tools=tools,
        validator=validator,
        runtime=runtime,
        publisher=publisher,
        handler=AgentTaskHandler(runtime, publisher),
    )


async def _ensure_fake_configs(
    database: Database,
    *,
    model_id: str,
) -> dict[ProviderCapability, uuid.UUID]:
    result: dict[ProviderCapability, uuid.UUID] = {}
    async with UnitOfWork(database.session_factory) as uow:
        for capability in ProviderCapability:
            row = await uow.session.scalar(
                select(ProviderConfig).where(
                    ProviderConfig.provider == "fake",
                    ProviderConfig.capability == capability.value,
                    ProviderConfig.model_id == model_id,
                )
            )
            if row is None:
                row = ProviderConfig(
                    provider="fake",
                    capability=capability.value,
                    model_id=model_id,
                    secret_ref=None,
                    config={
                        "config_version": "fake-config-v1",
                        "billing_mode": "fake_simulated",
                        "real_supplier_spend": False,
                    },
                    active=True,
                )
                uow.session.add(row)
                await uow.session.flush()
            result[capability] = row.id
        await uow.commit()
    return result


__all__ = ["FAKE_BUDGET_LIMITS", "AIStack", "build_fake_ai_stack"]
