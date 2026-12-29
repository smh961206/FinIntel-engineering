"""Local external-service inventory, policy publishing and redacted usage history."""

from collections.abc import Callable
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any, Literal
from uuid import UUID
from zoneinfo import ZoneInfo

import yaml
from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Integer, Select, Text, case, cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import DEFAULT_A_SHARE_PROVIDER, ModelRegistryConfig, PromptManifest
from finintel.ai.scene_routing import ModelScene, model_scene
from finintel.ai.service_catalog import SERVICES, AShareProvider, ServiceDefinition, service_key_for
from finintel.ai.service_policy import (
    DRAFT_PREFIX,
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
    FinancialCredentialState,
    FinancialCredentialWrite,
    RuntimeServiceKey,
    RuntimeServiceState,
    RuntimeServiceVersion,
    RuntimeServiceWrite,
    SharedCredentialState,
    SharedCredentialWrite,
    financial_credential_states,
    loaded_revision,
    publish_financial_credential,
    publish_runtime,
    publish_shared_credential,
    runtime_state,
    shared_credential_state,
)
from finintel.ai.service_usage import (
    GROUP_LIMIT,
    ServiceActivity,
    UsageGrouping,
    UsagePurpose,
    UsageTotal,
    include_audio_hourly_cost,
    service_activity,
    usage_totals,
)
from finintel.ai.worker_versions import SHARED, fleet, progress
from finintel.api_receipt import write_receipt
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
from finintel.db.pagination import count_matches, page_snapshot
from finintel.db.queued_read import queued_read
from finintel.db.session import Database
from finintel.heartbeat import measure_activity
from finintel.history import visible
from finintel.runtime.api import Dependency
from finintel.runtime.ledger_usage import (
    COST_KINDS,
    SettlementPeriod,
    cost_columns,
    cost_sources,
    ledger_audio_seconds,
    ledger_source,
    ledger_token_count,
    ledger_tokens,
    reservation_runs,
    settlement_periods,
)
from finintel.runtime.models import Ack, BudgetDTO, CostSource
from finintel.runtime.service import TASK_KIND_LABELS, TASK_KIND_SEARCH_ALIASES
from finintel.runtime.snapshot import SnapshotService
from finintel.search import contains, search_terms
from finintel.secret_store.crypto import CredentialCipher
from finintel.task_stages import task_stage_expr, task_stages_clause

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
    purpose: UsagePurpose
    attempt_no: int | None
    live_session_id: UUID | None
    live_started_at: datetime | None
    settled_at: datetime | None
    price_versions: list[str]
    runtime_revision: int | None
    cache_hit_tokens: int | None
    cache_miss_tokens: int | None
    cost_sources: list[CostSource] = Field(default_factory=list)
    reservation_id: UUID
    provider: str
    model_id: str
    task_id: UUID | None
    task_kind: str | None
    task_stage: str | None = None
    content_title: str | None
    creator_name: str | None
    state: str
    estimated_amount: MoneyText
    actual_amount: MoneyText | None
    tokens: int | None = None
    audio_seconds: Decimal | None = None
    currency: str
    created_at: datetime


class ServiceCatalogEntry(ServiceDefinition):
    registration_ids: tuple[UUID, ...]
    registered_active: bool
    source_selected: bool | None


class SceneSpend(BaseModel):
    cost_sources: list[CostSource] = Field(default_factory=list)
    code: str
    model: str
    calls: int
    tokens: int
    audio_seconds: Decimal | None = None
    amount: MoneyText
    currency: str


async def scene_spend(db: AsyncSession) -> list[SceneSpend]:
    usage = UsageLedger.usage
    model = AgentRun.model_snapshot["model_id"].astext
    # 在按预留去重排序前只保留标量，避免携带整份用量及计价 JSON。
    charges = (
        select(
            AgentRun.agent_kind.label("code"),
            model.label("model"),
            UsageReservation.id.label("reservation"),
            ledger_tokens().label("tokens"),
            ledger_audio_seconds().label("audio_seconds"),
            UsageLedger.budget_amount.label("amount"),
            UsageLedger.budget_currency.label("currency"),
            ledger_source().label("source"),
        )
        .select_from(reservation_runs())
        .join(UsageLedger, UsageReservation.id == UsageLedger.reservation_id)
        .where(
            usage["real_supplier_spend"].as_boolean().is_(True),
            UsageReservation.state == "settled",
            AgentRun.agent_kind.like("PT-%") | (AgentRun.agent_kind == "asr"),
            model.is_not(None),
            UsageLedger.provider == "deepseek",
        )
        .cte("scene_charges")
        .prefix_with("MATERIALIZED")
    )
    c = charges.c
    rows = await db.execute(
        select(
            c.code,
            c.model,
            func.count(func.distinct(c.reservation)).label("calls"),
            func.coalesce(func.sum(c.tokens), 0).label("tokens"),
            func.sum(c.audio_seconds).label("audio_seconds"),
            func.sum(c.amount).label("amount"),
            c.currency,
            *cost_columns(c.amount, c.source),
        )
        .group_by(c.code, c.model, c.currency)
        .order_by(c.code, c.model)
    )
    return [
        SceneSpend.model_validate({**row, "cost_sources": cost_sources(row)})
        for row in rows.mappings()
    ]


class ExternalServicesState(BaseModel):
    as_of: datetime
    activity: list[ServiceActivity]
    pending_calls: int
    unknown_calls: int
    settlements: list[SettlementPeriod]
    scenes: list[ModelScene]
    scene_spend: list[SceneSpend]
    catalog: list[ServiceCatalogEntry]
    a_share_provider: AShareProvider
    providers: list[ServiceRegistration]
    published: PolicyVersion
    budget: BudgetDTO


class PolicyHistory(BaseModel):
    items: list[PolicyVersion]


class PolicyWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_revision: int = Field(ge=0)
    policy: ServicePolicy


class PolicyRollbackWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_published_revision: int = Field(ge=0)
    reason: str = Field(min_length=1, max_length=500)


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


class ExternalServiceUsagePage(BaseModel):
    totals: list[UsageTotal]
    groups: list[UsageTotal]
    groups_truncated: bool
    items: list[ServiceUsage]
    total_count: int = Field(ge=0)
    next_cursor: str | None


class UsageFilters(BaseModel):
    task_id: UUID | None = None
    reservation_id: UUID | None = None
    group_by: UsageGrouping | None = None
    date_from: date | None = None
    date_to: date | None = None
    provider: str | None = Field(None, max_length=128)
    task_kind: str | None = Field(None, max_length=512)
    stage: str | None = Field(None, min_length=1, max_length=128)
    purpose: UsagePurpose | None = None
    currency: str | None = Field(None, pattern=r"^[A-Z]{3}$")
    state: Literal["reserved", "submitted", "unknown", "settled", "released"] | None = None
    q: str | None = Field(None, max_length=120)
    cursor: str | None = Field(None, max_length=128)
    limit: int = Field(10, ge=1, le=100)


def _usage_dimensions(
    query: Select[*tuple[Any, ...]], filters: UsageFilters
) -> Select[*tuple[Any, ...]]:
    if not filters.stage and not filters.purpose:
        return query
    # 先关联账本再筛选可见阶段和用途。OFFSET 0 阻止 PostgreSQL 把两个 CASE
    # 下推到任务关联，低估匹配数后为每一笔调用重新汇总整张账本。
    scope = query.offset(0).subquery("usage_scope")
    filtered = select(scope)
    if filters.stage:
        stage = scope.c.task_stage
        filtered = filtered.where(
            stage.is_(None) if filters.stage == "unassigned" else stage == filters.stage
        )
    if filters.purpose:
        filtered = filtered.where(scope.c.purpose == filters.purpose)
    return filtered


async def usage_page(db: AsyncSession, filters: UsageFilters) -> ExternalServiceUsagePage:
    if filters.date_from and filters.date_to and filters.date_from > filters.date_to:
        raise HTTPException(422, "开始日期不能晚于结束日期")
    cursor = None
    if filters.cursor is not None:
        try:
            stamp, identifier = filters.cursor.split("|")
            at = datetime.fromisoformat(stamp)
            if at.tzinfo is None:
                raise ValueError
            cursor = (at.astimezone(UTC), UUID(identifier))
        except (ValueError, OverflowError) as error:
            raise HTTPException(422, "调用记录游标无效") from error

    # 先按调用汇总真实入账，避免一笔多条流水重复计数或逐条扫描整张账本。
    price_version = UsageLedger.pricing_snapshot["price_version"].astext
    runtime_revision = AgentRun.model_snapshot["runtime_revision"].astext
    billed = (
        select(
            UsageLedger.reservation_id,
            UsageLedger.budget_currency,
            func.max(UsageLedger.created_at).label("settled_at"),
            func.array_agg(price_version.distinct())
            .filter(price_version.regexp_match(r"^[^:\s]{1,128}$"))
            .label("price_versions"),
            func.sum(ledger_token_count("cache_hit_input_tokens")).label("cache_hit_tokens"),
            func.sum(ledger_token_count("cache_miss_input_tokens")).label("cache_miss_tokens"),
            func.sum(UsageLedger.budget_amount).label("actual_amount"),
            *cost_columns(),
            func.sum(ledger_tokens()).label("tokens"),
            func.sum(ledger_audio_seconds()).label("audio_seconds"),
        )
        .where(UsageLedger.usage["real_supplier_spend"].as_boolean().is_(True))
        .group_by(UsageLedger.reservation_id, UsageLedger.budget_currency)
        .subquery()
    )
    # 隐藏业务详情后仍可按原编号对账，但不能通过账单重新暴露标题或不可用的链接。
    can_open = visible("task", Task.id)
    can_show = can_open & visible("live", LiveSession.id)
    title = case(
        (can_show, func.coalesce(func.nullif(LiveSession.platform_title, ""), Content.title))
    )
    creator = case((can_show, Creator.name))
    purpose = case(
        (Task.kind.is_(None), "unclassified"),
        ((Task.kind == "prompt.test") | Task.kind.startswith("prompt.test."), "evaluation"),
        else_="business",
    )
    frozen_model = AgentRun.model_snapshot["model_id"]
    model = case(
        (
            (func.jsonb_typeof(frozen_model) == "string")
            & func.length(frozen_model.astext).between(1, 256)
            & frozen_model.astext.regexp_match(r"^[^\s]+$"),
            frozen_model.astext,
        ),
        else_=ProviderConfig.model_id,
    )
    attempt = case((can_open, TaskAttempt.attempt_no))
    stage = case((can_open, task_stage_expr()))
    query = (
        select(
            UsageReservation.id.label("reservation_id"),
            ProviderConfig.provider,
            model.label("model_id"),
            purpose.label("purpose"),
            attempt.label("attempt_no"),
            case((can_show, LiveSession.id)).label("live_session_id"),
            case((can_show, LiveSession.started_at)).label("live_started_at"),
            case(
                (
                    runtime_revision.regexp_match("^[1-9][0-9]{0,8}$"),
                    cast(runtime_revision, Integer),
                )
            ).label("runtime_revision"),
            case((can_open, Task.id)).label("task_id"),
            case((can_open, Task.kind)).label("task_kind"),
            stage.label("task_stage"),
            title.label("content_title"),
            creator.label("creator_name"),
            UsageReservation.state,
            UsageReservation.estimated_amount,
            billed.c.actual_amount,
            billed.c.settled_at,
            billed.c.price_versions,
            billed.c.cache_hit_tokens,
            billed.c.cache_miss_tokens,
            *(billed.c["cost_" + kind] for kind in COST_KINDS),
            billed.c.tokens,
            billed.c.audio_seconds,
            BudgetPeriod.currency,
            UsageReservation.created_at,
        )
        .select_from(reservation_runs())
        .join(BudgetPeriod, BudgetPeriod.id == UsageReservation.day_budget_id)
        .outerjoin(
            billed,
            (billed.c.reservation_id == UsageReservation.id)
            & (billed.c.budget_currency == BudgetPeriod.currency)
            & (UsageReservation.state == "settled"),
        )
        .join(ProviderConfig, registered_provider_join())
        .outerjoin(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .outerjoin(Task, Task.id == TaskAttempt.task_id)
        .outerjoin(Content, Content.id == Task.content_id)
        .outerjoin(LiveSession, LiveSession.content_id == Content.id)
        .outerjoin(Creator, Creator.id == Content.creator_id)
        .where(ProviderConfig.provider != "fake")
        .where(AgentRun.model_snapshot["simulated"].as_boolean().is_not(True))
        .where(or_(UsageReservation.state != "settled", billed.c.reservation_id.is_not(None)))
    )
    if filters.task_id:
        query = query.where(can_open, Task.id == filters.task_id)
    if filters.reservation_id:
        query = query.where(UsageReservation.id == filters.reservation_id)
    zone = ZoneInfo("Asia/Shanghai")
    if filters.date_from:
        query = query.where(
            UsageReservation.created_at >= datetime.combine(filters.date_from, time.min, zone)
        )
    if filters.date_to and filters.date_to < date.max:
        end = datetime.combine(filters.date_to + timedelta(days=1), time.min, zone)
        query = query.where(UsageReservation.created_at < end)
    if filters.provider:
        query = query.where(ProviderConfig.provider == filters.provider)
    if filters.currency:
        query = query.where(BudgetPeriod.currency == filters.currency)
    if filters.state:
        query = query.where(UsageReservation.state == filters.state)
    if filters.task_kind:
        kinds = [item for item in filters.task_kind.split(",") if item]
        clause = task_stages_clause(kinds)
        if clause is not None:
            query = query.where(can_open, clause)
    labels = {
        kind: " ".join((label, *TASK_KIND_SEARCH_ALIASES.get(kind, ())))
        for kind, label in TASK_KIND_LABELS.items()
    }
    labels["live_segment.asr"] += " 实时语音识别"
    labels["live_segment.correct"] += " 自动校对"
    providers = {"hithink": "同花顺", "longbridge": "长桥"}
    for term in search_terms(filters.q):
        # 通知中心带入完整编号时仅定位该任务或该次预留，避免命中同名内容。
        try:
            source_id = UUID(term)
        except ValueError:
            pass
        else:
            query = query.where(or_(Task.id == source_id, UsageReservation.id == source_id))
            continue
        matched_types = [k for k, v in labels.items() if term.lower() in v.lower()]
        type_clause = task_stages_clause(matched_types)
        options = [
            contains(ProviderConfig.provider, term),
            contains(model, term),
            contains(creator, term),
            contains(title, term),
            can_open & contains(Task.kind, term),
            ProviderConfig.provider.in_([k for k, v in providers.items() if term in v]),
        ]
        if type_clause is not None:
            options.append(can_open & type_clause)
        query = query.where(or_(*options))
    await page_snapshot(db)
    base = query
    query = _usage_dimensions(base, filters)
    columns = query.selected_columns
    totals: list[UsageTotal] = []
    groups: list[UsageTotal] = []
    if cursor:
        total = await count_matches(db, query)
        query = query.where(tuple_(columns.created_at, columns.reservation_id) < cursor)
    else:
        totals = await usage_totals(db, query.subquery())
        total = sum(row.calls for row in totals)
        if filters.group_by:
            # 只按允许的映射分组，隐藏来源的记录不暴露标题、编号及尝试次数。
            retry = case((attempt == 1, "first"), (attempt > 1, "retry"))
            day = func.to_char(
                func.timezone("Asia/Shanghai", UsageReservation.created_at), "YYYY-MM-DD"
            )
            group_id, name = {
                "day": (day, day),
                "creator": (case((can_show, cast(Creator.id, Text))), creator),
                "content": (case((can_show, cast(Content.id, Text))), title),
                "model": (ProviderConfig.provider, model),
                "stage": (stage, stage),
                "attempt": (retry, retry),
            }[filters.group_by]
            grouped = base.add_columns(group_id.label("group_id"), name.label("group_name"))
            groups = await usage_totals(
                db, _usage_dimensions(grouped, filters).subquery(), filters.group_by
            )
            if filters.group_by == "content":
                await include_audio_hourly_cost(db, groups[:GROUP_LIMIT])
    rows = (
        (
            await db.execute(
                query.order_by(columns.created_at.desc(), columns.reservation_id.desc()).limit(
                    filters.limit + 1
                )
            )
        )
        .mappings()
        .all()
    )
    items = [
        ServiceUsage.model_validate(
            {
                **row,
                "price_versions": sorted(row["price_versions"] or []),
                "cost_sources": cost_sources(row),
            }
        )
        for row in rows[: filters.limit]
    ]
    following = None
    if len(rows) > filters.limit:
        last = items[-1]
        following = f"{last.created_at.isoformat()}|{last.reservation_id}"
    return ExternalServiceUsagePage(
        items=items,
        total_count=total,
        next_cursor=following,
        totals=totals,
        groups=groups[:GROUP_LIMIT],
        groups_truncated=len(groups) > GROUP_LIMIT,
    )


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
    scenes = {t.code: model_scene(t) for t in manifest.templates if t.code != "PT-004"}

    async def read_services() -> ExternalServicesState:
        async with database.session() as db:
            with measure_activity("services.connection"):
                await page_snapshot(db)
            as_of = (await db.execute(select(func.current_timestamp()))).scalar_one()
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
            with measure_activity("services.activity"):
                activity = await service_activity(db)
            with measure_activity("services.settlements"):
                settlements = await settlement_periods(db)
            with measure_activity("services.scenes"):
                spend = await scene_spend(db)
            return ExternalServicesState(
                as_of=as_of,
                activity=activity,
                pending_calls=sum(a.pending for a in activity),
                unknown_calls=sum(a.unknown for a in activity),
                settlements=settlements,
                scenes=list(scenes.values()),
                scene_spend=spend,
                catalog=project_catalog(rows, source),
                a_share_provider=source,
                providers=[provider_view(row) for row in rows],
                published=published,
                budget=await SnapshotService._budget(db, settlements),
            )

    service_snapshot = queued_read("services", read_services)

    @router.get("/external-services", operation_id="getExternalServices")
    async def get_services() -> ExternalServicesState:
        return await service_snapshot()

    @router.get("/external-services/usage", operation_id="listExternalServiceUsage")
    async def list_usage(filters: Annotated[UsageFilters, Query()]) -> ExternalServiceUsagePage:
        async with database.session() as db:
            return await usage_page(db, filters)

    @router.get("/external-services/financial-credentials", operation_id="getFinancialCredentials")
    async def get_financial_credentials() -> list[FinancialCredentialState]:
        async with database.session() as db:
            await page_snapshot(db)
            return await financial_credential_states(db, provider_cipher)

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
            receipt = await write_receipt(db, identity, request_digest)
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
            state = await shared_credential_state(db)
            if state.published_revision:
                state.loaded_revision, state.load_progress = progress(
                    await fleet(db), SHARED, state.published_revision, state.loaded_revision
                )
            return state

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
            receipt = await write_receipt(db, identity, request_digest)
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
            versions = await runtime_state(db)
            workers = await fleet(db)
            for version in versions:
                version.loaded_revision, version.load_progress = progress(
                    workers, version.key, version.published.revision, version.loaded_revision
                )
            return versions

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

    def annotate_version(version: PolicyVersion, current_revision: int) -> PolicyVersion:
        if version.state in {"draft", "discarded"}:
            return version
        state = "published" if version.revision == current_revision else "retired"
        return version.model_copy(update={"state": state})

    async def load_history(db: AsyncSession, current: PolicyVersion) -> list[PolicyVersion]:
        rows = await db.scalars(select(Setting.value).where(Setting.key.startswith(HISTORY_PREFIX)))
        drafts = await db.scalars(select(Setting.value).where(Setting.key.startswith(DRAFT_PREFIX)))
        versions = [
            annotate_version(initial_version(), current.revision),
            *(
                annotate_version(PolicyVersion.model_validate(row), current.revision)
                for row in rows
            ),
            *(
                version
                for version in (PolicyVersion.model_validate(row) for row in drafts)
                if version.state in {"draft", "discarded"}
            ),
        ]
        return sorted(versions, key=lambda version: version.revision, reverse=True)

    async def next_revision(db: AsyncSession, current: PolicyVersion) -> int:
        history = await load_history(db, current)
        return max((item.revision for item in history), default=0) + 1

    async def read_draft(db: AsyncSession, revision: int) -> PolicyVersion:
        row = await db.scalar(
            select(Setting.value).where(Setting.key == f"{DRAFT_PREFIX}{revision}")
        )
        if row is None:
            raise HTTPException(404, "策略草稿不存在")
        return PolicyVersion.model_validate(row)

    @router.get("/external-services/versions", operation_id="listExternalServiceVersions")
    async def get_versions() -> PolicyHistory:
        async with database.session() as db:
            current = await read_policy(db)
            return PolicyHistory(items=await load_history(db, current))

    @router.post(
        "/external-services/versions/{revision}/rollback",
        operation_id="rollbackExternalServicePolicy",
        dependencies=[Depends(require_csrf)],
    )
    async def rollback_version(revision: int, body: PolicyRollbackWrite, key: Key) -> PolicyVersion:
        identity = (
            "local",
            "rollbackExternalServicePolicy",
            digest(f"external-services-policy-rollback:{key}".encode()),
        )
        checksum = digest(f"{revision}:{body.model_dump_json()}".encode())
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
            if not body.reason.strip():
                raise HTTPException(422, "请输入回滚原因")
            await policies_lock(db, publish=True)
            current = await read_policy(db)
            if current.revision != body.expected_published_revision:
                raise HTTPException(409, "调用策略已发生变化，请重新读取")
            target = next(
                (item for item in await load_history(db, current) if item.revision == revision),
                None,
            )
            if target is None:
                raise HTTPException(404, "历史策略版本不存在")
            if target.state != "retired":
                raise HTTPException(409, "只能回滚到曾发布的历史版本")
            restored = await apply_publish(
                db, PolicyWrite(base_revision=current.revision, policy=target.policy)
            )
            db.add(
                AuditLog(
                    actor="local",
                    operation="external_services.policy_rolled_back",
                    changes={
                        "target_revision": target.revision,
                        "revision": restored.revision,
                        "reason": body.reason.strip(),
                    },
                )
            )
            receipt.response_status = 200
            receipt.response_body = restored.model_dump(mode="json")
            return restored

    @router.post(
        "/external-services/drafts",
        operation_id="saveExternalServiceDraft",
        dependencies=[Depends(require_csrf)],
    )
    async def save_draft(body: PolicyWrite, key: Key) -> PolicyVersion:
        identity = (
            "local",
            "saveExternalServiceDraft",
            digest(f"external-services-draft:{key}".encode()),
        )
        checksum = digest(body.model_dump_json().encode())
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
            source = (
                body.policy.a_share_provider or current.policy.a_share_provider or a_share_provider
            )
            policy = body.policy.model_copy(
                update={
                    "a_share_provider": source,
                    "paused": False,
                    "disabled_provider_ids": (),
                    "disabled_service_keys": (),
                    "scope": "authorized",
                    "scope_ids": (),
                    "daily_limit": None,
                    "monthly_limit": None,
                }
            )
            version = PolicyVersion(
                revision=await next_revision(db, current),
                published_at=None,
                policy=policy,
                state="draft",
                created_at=datetime.now(UTC),
                base_revision=current.revision,
            )
            db.add(
                Setting(
                    key=f"{DRAFT_PREFIX}{version.revision}",
                    value=version.model_dump(mode="json"),
                )
            )
            db.add(
                AuditLog(
                    actor="local",
                    operation="external_services.policy_draft_saved",
                    changes={"revision": version.revision, "base_revision": current.revision},
                )
            )
            receipt.response_status = 200
            receipt.response_body = version.model_dump(mode="json")
            return version

    @router.post(
        "/external-services/drafts/{revision}/publish",
        operation_id="publishExternalServiceDraft",
        dependencies=[Depends(require_csrf)],
    )
    async def publish_draft(revision: int, key: Key) -> PolicyVersion:
        identity = (
            "local",
            "publishExternalServiceDraft",
            digest(f"external-services-draft-publish:{key}".encode()),
        )
        checksum = digest(str(revision).encode())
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
            draft = await read_draft(db, revision)
            if draft.state != "draft":
                raise HTTPException(409, "仅可发布草稿版本")
            if draft.base_revision != current.revision:
                raise HTTPException(409, "草稿基线已变化，请重新创建草稿")
            published = await apply_publish(
                db,
                PolicyWrite(base_revision=current.revision, policy=draft.policy),
                revision=draft.revision,
            )
            draft = draft.model_copy(
                update={"state": "published", "published_at": published.published_at}
            )
            await db.execute(
                insert(Setting)
                .values(key=f"{DRAFT_PREFIX}{revision}", value=draft.model_dump(mode="json"))
                .on_conflict_do_update(
                    index_elements=[Setting.key],
                    set_={"value": draft.model_dump(mode="json"), "updated_at": func.now()},
                )
            )
            receipt.response_status = 200
            receipt.response_body = published.model_dump(mode="json")
            return published

    @router.post(
        "/external-services/drafts/{revision}/discard",
        operation_id="discardExternalServiceDraft",
        dependencies=[Depends(require_csrf)],
    )
    async def discard_draft(revision: int, key: Key) -> Ack:
        identity = (
            "local",
            "discardExternalServiceDraft",
            digest(f"external-services-draft-discard:{key}".encode()),
        )
        checksum = digest(str(revision).encode())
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
                return Ack.model_validate(receipt.response_body)
            await policies_lock(db, publish=True)
            draft = await read_draft(db, revision)
            if draft.state != "draft":
                raise HTTPException(409, "只能丢弃未发布的草稿")
            discarded = draft.model_copy(update={"state": "discarded"})
            await db.execute(
                insert(Setting)
                .values(key=f"{DRAFT_PREFIX}{revision}", value=discarded.model_dump(mode="json"))
                .on_conflict_do_update(
                    index_elements=[Setting.key],
                    set_={"value": discarded.model_dump(mode="json"), "updated_at": func.now()},
                )
            )
            db.add(
                AuditLog(
                    actor="local",
                    operation="external_services.policy_draft_discarded",
                    changes={"revision": revision},
                )
            )
            result = Ack()
            receipt.response_status = 200
            receipt.response_body = result.model_dump(mode="json")
            return result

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
            version = await apply_publish(db, body)
            receipt.response_status = 200
            receipt.response_body = version.model_dump(mode="json")
            return version

    async def apply_publish(
        db: AsyncSession, body: PolicyWrite, revision: int | None = None
    ) -> PolicyVersion:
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
                (scenes[code].integration == "pilot" or code in {"PT-003", "PT-010"})
                and route != current.policy.routes.get(code)
                and any(
                    p.model == "pro" or p.upgrade_chars
                    for p in (
                        [route.resolve(key) for key in type(route.profiles).model_fields]
                        if route.profiles
                        else [route]
                    )
                )
                and not await loaded_revision(db, "deepseek.pro")
            ):
                raise HTTPException(409, "试用场景切换前请先完成 Pro 定价、授权及 Worker 加载")
        policy = body.policy.model_copy(
            update={
                "a_share_provider": source,
                "routes": routes,
                "paused": False,
                "disabled_provider_ids": (),
                "disabled_service_keys": (),
                "scope": "authorized",
                "scope_ids": (),
                "daily_limit": None,
                "monthly_limit": None,
            }
        )
        if routes != current.policy.routes and source == previous:
            # 提示词工程只发布路由，不复位已生效的准入范围或预算。
            policy = current.policy.model_copy(
                update={"routes": routes, "a_share_provider": source}
            )
        version = PolicyVersion(
            revision=revision if revision is not None else await next_revision(db, current),
            published_at=datetime.now(UTC),
            policy=policy,
            state="published",
            created_at=datetime.now(UTC),
            base_revision=current.revision,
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
        return version

    return router
