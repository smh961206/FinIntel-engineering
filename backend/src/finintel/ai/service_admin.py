"""Local external-service inventory, policy publishing and redacted usage history."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

import yaml
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import DEFAULT_A_SHARE_PROVIDER, ModelRegistryConfig, PromptManifest
from finintel.ai.scene_routing import ModelScene, model_scene
from finintel.ai.service_catalog import SERVICES, AShareProvider, ServiceDefinition, service_key_for
from finintel.ai.service_policy import (
    HISTORY_PREFIX,
    POLICY_KEY,
    MoneyText,
    PolicyVersion,
    ServicePolicy,
    initial_version,
    policies_lock,
    read_policy,
    registered_provider_join,
)
from finintel.ai.service_runtime import (
    FINANCIAL_PROVIDERS,
    FinancialCredentialState,
    FinancialCredentialWrite,
    RuntimeServiceKey,
    RuntimeServiceState,
    RuntimeServiceVersion,
    RuntimeServiceWrite,
    SharedCredentialState,
    SharedCredentialWrite,
    financial_credential_state,
    loaded_revision,
    pending_tasks,
    publish_financial_credential,
    publish_runtime,
    publish_shared_credential,
    runtime_state,
    shared_credential_state,
)
from finintel.auth.platform_sessions import installation_id
from finintel.db.models import (
    AgentRun,
    ApiIdempotency,
    AuditLog,
    BudgetPeriod,
    Content,
    Creator,
    LiveSession,
    ProviderConfig,
    Setting,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database
from finintel.runtime.api import Dependency
from finintel.runtime.models import BudgetDTO
from finintel.runtime.snapshot import SnapshotService
from finintel.secret_store.crypto import CredentialCipher

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


class ServiceRegistration(BaseModel):
    id: UUID
    provider: str
    capability: str
    model_id: str
    endpoint: str | None
    registered_active: bool
    credential_managed: bool
    pricing: dict[str, str]
    created_at: datetime


class ServiceUsage(BaseModel):
    reservation_id: UUID
    provider: str
    model_id: str
    task_kind: str | None
    creator_name: str | None
    state: str
    estimated_amount: MoneyText
    actual_amount: MoneyText | None
    currency: str
    created_at: datetime


class ServiceCatalogEntry(ServiceDefinition):
    registration_ids: tuple[UUID, ...]
    registered_active: bool
    source_selected: bool | None


class SceneSpend(BaseModel):
    code: str
    model: str
    calls: int
    tokens: int
    amount: MoneyText
    currency: str


async def scene_spend(db: AsyncSession) -> list[SceneSpend]:
    usage = UsageLedger.usage
    tokens = func.coalesce(usage["input_tokens"].as_integer(), 0) + func.coalesce(
        usage["output_tokens"].as_integer(), 0
    )
    model = AgentRun.model_snapshot["model_id"].astext
    rows = await db.execute(
        select(
            AgentRun.agent_kind.label("code"),
            model.label("model"),
            func.count(func.distinct(UsageReservation.id)).label("calls"),
            func.sum(tokens).label("tokens"),
            func.sum(UsageLedger.budget_amount).label("amount"),
            UsageLedger.budget_currency.label("currency"),
        )
        .select_from(UsageLedger)
        .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
        .where(
            usage["real_supplier_spend"].as_boolean().is_(True),
            AgentRun.agent_kind.like("PT-%") | (AgentRun.agent_kind == "asr"),
            model.is_not(None),
            UsageLedger.provider == "deepseek",
        )
        .group_by(AgentRun.agent_kind, model, UsageLedger.budget_currency)
        .order_by(AgentRun.agent_kind, model)
    )
    return [SceneSpend.model_validate(row) for row in rows.mappings()]


class ExternalServicesState(BaseModel):
    scenes: list[ModelScene]
    scene_spend: list[SceneSpend]
    catalog: list[ServiceCatalogEntry]
    a_share_provider: AShareProvider
    providers: list[ServiceRegistration]
    published: PolicyVersion
    budget: BudgetDTO
    recent_usage: list[ServiceUsage]


class PolicyHistory(BaseModel):
    items: list[PolicyVersion]


class PolicyWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int = Field(ge=0)
    policy: ServicePolicy


def provider_view(row: ProviderConfig) -> ServiceRegistration:
    # Expose only known billing metadata, never arbitrary configuration or secret references.
    keys = (
        "config_version",
        "price_version",
        "rate_per_hour",
        "billing_unit",
        "input_per_million",
        "output_per_million",
        "currency",
    )
    pricing = {
        key: str(row.config[key])
        for key in keys
        if isinstance(row.config.get(key), (int, float, str))
    }
    key = service_key_for(row.provider, row.capability, row.model_id)
    endpoint = next((entry.endpoint for entry in SERVICES if entry.key == key), None)
    return ServiceRegistration(
        id=row.id,
        provider=row.provider,
        capability=row.capability,
        model_id=row.model_id,
        endpoint=endpoint,
        registered_active=row.active,
        credential_managed=row.secret_ref is not None or row.provider == "deepseek",
        pricing=pricing,
        created_at=row.created_at,
    )


def project_catalog(
    rows: list[ProviderConfig], a_share_provider: AShareProvider
) -> list[ServiceCatalogEntry]:
    catalog = []
    for service in SERVICES:
        matches = [
            row
            for row in rows
            if service_key_for(row.provider, row.capability, row.model_id) == service.key
        ]
        catalog.append(
            ServiceCatalogEntry(
                **service.model_dump(),
                registration_ids=tuple(row.id for row in matches),
                registered_active=any(row.active for row in matches),
                source_selected=service.provider == a_share_provider
                if service.provider in ("hithink", "tushare")
                else None,
            )
        )
    return catalog


async def validate_references(db: AsyncSession, policy: ServicePolicy) -> None:
    if policy.disabled_provider_ids:
        count = await db.scalar(
            select(func.count(ProviderConfig.id)).where(
                ProviderConfig.id.in_(policy.disabled_provider_ids),
                ProviderConfig.provider != "fake",
            )
        )
        if count != len(policy.disabled_provider_ids):
            raise HTTPException(422, "存在未登记的外部服务配置")
    if policy.scope_ids:
        model = Creator if policy.scope == "creators" else LiveSession
        count = await db.scalar(select(func.count(model.id)).where(model.id.in_(policy.scope_ids)))
        if count != len(policy.scope_ids):
            raise HTTPException(422, "存在无效的博主或直播场次编号")


async def recent_usage(db: AsyncSession) -> list[ServiceUsage]:
    actual = (
        select(func.sum(UsageLedger.budget_amount))
        .where(
            UsageLedger.reservation_id == UsageReservation.id,
            UsageLedger.usage["real_supplier_spend"].as_boolean().is_(True),
        )
        .correlate(UsageReservation)
        .scalar_subquery()
    )
    # Only reservations of registered external (non-Fake) adapters are shown.
    rows = (
        (
            await db.execute(
                select(
                    UsageReservation.id.label("reservation_id"),
                    ProviderConfig.provider,
                    ProviderConfig.model_id,
                    Task.kind.label("task_kind"),
                    Creator.name.label("creator_name"),
                    UsageReservation.state,
                    UsageReservation.estimated_amount,
                    actual.label("actual_amount"),
                    BudgetPeriod.currency,
                    UsageReservation.created_at,
                )
                .join(BudgetPeriod, BudgetPeriod.id == UsageReservation.day_budget_id)
                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                .join(ProviderConfig, registered_provider_join())
                .outerjoin(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                .outerjoin(Task, Task.id == TaskAttempt.task_id)
                .outerjoin(Content, Content.id == Task.content_id)
                .outerjoin(Creator, Creator.id == Content.creator_id)
                .where(ProviderConfig.provider != "fake")
                .order_by(UsageReservation.created_at.desc(), UsageReservation.id.desc())
                .limit(50)
            )
        )
        .mappings()
        .all()
    )
    return [ServiceUsage.model_validate(row) for row in rows]


async def credential_receipt(
    db: AsyncSession, identity: tuple[str, str, str], request_digest: str
) -> ApiIdempotency:
    await db.execute(
        insert(ApiIdempotency)
        .values(
            actor_scope=identity[0],
            operation_id=identity[1],
            idempotency_key=identity[2],
            request_digest=request_digest,
            expires_at=datetime.now(UTC) + timedelta(days=7),
        )
        .on_conflict_do_nothing()
    )
    receipt = await db.get(ApiIdempotency, identity, with_for_update=True)
    if receipt is None or receipt.request_digest != request_digest:
        raise HTTPException(409, "幂等键已用于其他请求")
    return receipt


def build_service_admin_router(
    database: Database,
    digest: Callable[[bytes], str],
    *,
    require_session: Dependency,
    require_csrf: Dependency,
    model_config_path: Path | None = None,
    provider_cipher: CredentialCipher | None = None,
) -> APIRouter:
    router = APIRouter(tags=["settings"], dependencies=[Depends(require_session)])
    a_share_provider = (
        DEFAULT_A_SHARE_PROVIDER
        if model_config_path is None
        else ModelRegistryConfig.model_validate(
            yaml.safe_load(model_config_path.read_text(encoding="utf-8"))
        ).a_share_provider
    )

    root = (
        model_config_path.parents[2] if model_config_path else Path(__file__).resolve().parents[4]
    )
    manifest = PromptManifest.model_validate(
        yaml.safe_load((root / "prompts/manifest.yaml").read_text(encoding="utf-8"))
    )
    scenes = {t.code: model_scene(t) for t in manifest.templates}

    @router.get("/external-services", operation_id="getExternalServices")
    async def get_services() -> ExternalServicesState:
        async with database.session() as db:
            rows = list(
                await db.scalars(
                    select(ProviderConfig)
                    .where(ProviderConfig.provider != "fake")
                    .order_by(
                        ProviderConfig.provider, ProviderConfig.capability, ProviderConfig.model_id
                    )
                )
            )
            published = await read_policy(db)
            source = published.policy.a_share_provider or a_share_provider
            return ExternalServicesState(
                scenes=list(scenes.values()),
                scene_spend=await scene_spend(db),
                catalog=project_catalog(rows, source),
                a_share_provider=source,
                providers=[provider_view(row) for row in rows],
                published=published,
                budget=await SnapshotService._budget(db),
                recent_usage=await recent_usage(db),
            )

    @router.get("/external-services/financial-credentials", operation_id="getFinancialCredentials")
    async def get_financial_credentials() -> list[FinancialCredentialState]:
        async with database.session() as db:
            return [
                await financial_credential_state(db, provider) for provider in FINANCIAL_PROVIDERS
            ]

    @router.post(
        "/external-services/financial-credentials",
        operation_id="publishFinancialCredential",
        dependencies=[Depends(require_csrf)],
    )
    async def write_financial_credential(
        body: FinancialCredentialWrite, key: Key
    ) -> FinancialCredentialState:
        if provider_cipher is None:
            raise HTTPException(503, "凭据加密服务不可用")
        install = await installation_id(database)
        identity = (
            "local",
            "publishFinancialCredential",
            digest(f"financial-credential:{key}".encode()),
        )
        request_digest = digest(f"{body.provider}:{body.base_revision}:".encode() + body.payload())
        async with database.session_factory.begin() as db:
            receipt = await credential_receipt(db, identity, request_digest)
            if receipt.response_body is not None:
                return FinancialCredentialState.model_validate(receipt.response_body)
            try:
                state = await publish_financial_credential(db, body, provider_cipher, install)
            except ValueError:
                raise HTTPException(409, "该服务的凭据已更新，请刷新后重试") from None
            receipt.response_status = 200
            receipt.response_body = state.model_dump(mode="json")
            return state

    @router.get("/external-services/deepseek-credential", operation_id="getDeepSeekCredential")
    async def get_deepseek_credential() -> SharedCredentialState:
        async with database.session() as db:
            return await shared_credential_state(db)

    @router.post(
        "/external-services/deepseek-credential",
        operation_id="publishDeepSeekCredential",
        dependencies=[Depends(require_csrf)],
    )
    async def write_deepseek_credential(
        body: SharedCredentialWrite, key: Key
    ) -> SharedCredentialState:
        if provider_cipher is None:
            raise HTTPException(503, "凭据加密服务不可用")
        install = await installation_id(database)
        identity = (
            "local",
            "publishDeepSeekCredential",
            digest(f"deepseek-credential:{key}".encode()),
        )
        request_digest = digest(
            str(body.base_revision).encode()
            + b":"
            + digest(body.api_key.get_secret_value().encode()).encode()
        )
        async with database.session_factory.begin() as db:
            receipt = await credential_receipt(db, identity, request_digest)
            if receipt.response_body is not None:
                return SharedCredentialState.model_validate(receipt.response_body)
            try:
                state = await publish_shared_credential(db, body, provider_cipher, install)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            receipt.response_status = 200
            receipt.response_body = state.model_dump(mode="json")
            return state

    @router.get("/external-services/runtime-config", operation_id="getExternalRuntimeConfig")
    async def get_runtime_config() -> list[RuntimeServiceState]:
        async with database.session() as db:
            return await runtime_state(db)

    @router.post(
        "/external-services/runtime-config/{service_key}",
        operation_id="publishExternalRuntimeConfig",
        dependencies=[Depends(require_csrf)],
    )
    async def write_runtime_config(
        service_key: RuntimeServiceKey,
        body: RuntimeServiceWrite,
        key: Key,
    ) -> RuntimeServiceVersion:
        identity = (
            "local",
            "publishExternalRuntimeConfig",
            digest(f"external-runtime:{service_key}:{key}".encode()),
        )
        request_digest = digest(
            body.model_dump_json(exclude={"api_key"}).encode()
            + (digest(body.api_key.get_secret_value().encode()).encode() if body.api_key else b"")
        )
        async with database.session_factory.begin() as db:
            await db.execute(
                insert(ApiIdempotency)
                .values(
                    actor_scope=identity[0],
                    operation_id=identity[1],
                    idempotency_key=identity[2],
                    request_digest=request_digest,
                    expires_at=datetime.now(UTC) + timedelta(days=7),
                )
                .on_conflict_do_nothing()
            )
            receipt = await db.get(ApiIdempotency, identity, with_for_update=True)
            if receipt is None or receipt.request_digest != request_digest:
                raise HTTPException(409, "幂等键已用于其他请求")
            if receipt.response_body is not None:
                return RuntimeServiceVersion.model_validate(receipt.response_body)
            try:
                version = await publish_runtime(db, service_key, body)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from None
            receipt.response_status = 200
            receipt.response_body = version.model_dump(mode="json")
            return version

    @router.get("/external-services/versions", operation_id="listExternalServiceVersions")
    async def get_versions() -> PolicyHistory:
        async with database.session() as db:
            rows = await db.scalars(
                select(Setting.value).where(Setting.key.startswith(HISTORY_PREFIX))
            )
            versions = [initial_version(), *(PolicyVersion.model_validate(row) for row in rows)]
            return PolicyHistory(
                items=sorted(versions, key=lambda version: version.revision, reverse=True)
            )

    @router.post(
        "/external-services/versions",
        operation_id="publishExternalServicePolicy",
        dependencies=[Depends(require_csrf)],
    )
    async def publish(body: PolicyWrite, key: Key) -> PolicyVersion:
        identity = (
            "local",
            "publishExternalServicePolicy",
            digest(f"external-services:{key}".encode()),
        )
        # Preserve the canonical digest for requests issued by the previous API version.
        serialized = (
            body.model_dump_json()
            if body.policy.disabled_service_keys
            else body.model_dump_json(exclude={"policy": {"disabled_service_keys"}})
        )
        checksum = digest(
            (
                serialized
                + (
                    "|reset_routes"
                    if "routes" in body.policy.model_fields_set and not body.policy.routes
                    else ""
                )
            ).encode()
        )
        async with database.session() as db, db.begin():
            await db.execute(
                insert(ApiIdempotency)
                .values(
                    actor_scope=identity[0],
                    operation_id=identity[1],
                    idempotency_key=identity[2],
                    request_digest=checksum,
                    expires_at=datetime.now(UTC) + timedelta(days=7),
                )
                .on_conflict_do_nothing()
            )
            receipt = await db.get(ApiIdempotency, identity, with_for_update=True)
            if receipt is None or receipt.request_digest != checksum:
                raise HTTPException(409, "幂等键已用于其他请求")
            if receipt.response_body is not None:
                return PolicyVersion.model_validate(receipt.response_body)
            await policies_lock(db, publish=True)
            current = await read_policy(db)
            if body.base_revision != current.revision:
                raise HTTPException(409, "调用策略已发生变化，请重新读取")
            await validate_references(db, body.policy)
            previous = current.policy.a_share_provider or a_share_provider
            source = body.policy.a_share_provider or previous
            source_keys = {"hithink.financial", "tushare.financial"}
            blocked = source_keys.intersection(body.policy.disabled_service_keys)
            if blocked and (
                source != previous
                or blocked != source_keys.intersection(current.policy.disabled_service_keys)
            ):
                raise HTTPException(422, "请通过 A 股数据源单选切换，不能单独停用来源")
            if source != previous:
                running = await db.scalar(
                    select(AgentRun.id)
                    .join(ProviderConfig, registered_provider_join())
                    .where(ProviderConfig.provider == previous, AgentRun.finished_at.is_(None))
                    .limit(1)
                )
                if running:
                    raise HTTPException(409, "原 A 股数据源仍有未完成调用，请结束后再切换")
            routes = (
                body.policy.routes
                if "routes" in body.policy.model_fields_set
                else current.policy.routes
            )
            for code, route in routes.items():
                if code not in scenes or (
                    scenes[code].vision and (route.model == "pro" or route.upgrade_chars)
                ):
                    raise HTTPException(422, "场景未登记或模型不支持该场景")
                if (
                    (scenes[code].integration == "pilot" or code in {"PT-003", "PT-004", "PT-010"})
                    and route != current.policy.routes.get(code)
                    and (route.model == "pro" or route.upgrade_chars)
                    and not await loaded_revision(db, "deepseek.pro")
                ):
                    raise HTTPException(409, "试用场景切换前请先完成 Pro 定价、授权及 Worker 加载")
            if any(
                routes.get(code) != current.policy.routes.get(code)
                for code in ("PT-025", "PT-026", "PT-003", "PT-004", "PT-010")
            ) and await pending_tasks(db, "deepseek.flash"):
                raise HTTPException(409, "存在待完成的真实文字处理任务，请稍后修改试用模型分配")
            policy = body.policy.model_copy(update={"a_share_provider": source, "routes": routes})
            version = PolicyVersion(
                revision=current.revision + 1, published_at=datetime.now(UTC), policy=policy
            )
            value = version.model_dump(mode="json")
            db.add(Setting(key=f"{HISTORY_PREFIX}{version.revision}", value=value))
            await db.execute(
                insert(Setting)
                .values(key=POLICY_KEY, value=value)
                .on_conflict_do_update(
                    index_elements=[Setting.key], set_={"value": value, "updated_at": func.now()}
                )
            )
            db.add(
                AuditLog(
                    actor="local",
                    operation="external_services.policy_published",
                    changes={
                        "revision": version.revision,
                        "base_revision": current.revision,
                        "policy": policy.model_dump(mode="json"),
                    },
                )
            )
            receipt.response_status = 200
            receipt.response_body = value
            return version

    return router
