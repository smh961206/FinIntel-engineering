"""Published restrictions on external calls, in addition to deployment authorization."""

from datetime import datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, PlainSerializer, field_validator, model_validator
from sqlalchemy import Text, and_, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from finintel.ai.scene_routing import (
    MAX_ROUTE_OUTPUT_TOKENS,
    FrozenRoute,
    SceneRoute,
    default_route,
    stored_route,
)
from finintel.ai.service_catalog import (
    DEEPSEEK_CREDENTIAL_LOADED_KEY,
    AShareProvider,
    ServiceKey,
)
from finintel.db.models import AgentRun, ProviderConfig, Setting, Task
from finintel.live_policy import LIVE_REVIEW_KINDS

POLICY_KEY = "external_services.policy"
HISTORY_PREFIX = "external_services.policy.version."
DRAFT_PREFIX = "external_services.policy.draft."
LOCK_KEY = "external_services.policy.publish"
MoneyText = Annotated[Decimal, PlainSerializer(lambda value: format(value, "f"), return_type=str)]


class ServicePolicy(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    a_share_provider: AShareProvider | None = Field(default=None, exclude_if=lambda v: v is None)
    routes: dict[str, SceneRoute] = Field(
        default_factory=dict, max_length=100, exclude_if=lambda v: not v
    )
    paused: bool = False

    disabled_provider_ids: tuple[UUID, ...] = Field(default=(), max_length=100)
    disabled_service_keys: tuple[ServiceKey, ...] = Field(default=(), max_length=100)
    scope: Literal["authorized", "creators", "sessions"] = "authorized"
    scope_ids: tuple[UUID, ...] = Field(default=(), max_length=100)
    daily_limit: MoneyText | None = Field(default=None, ge=0, max_digits=24, decimal_places=8)
    monthly_limit: MoneyText | None = Field(default=None, ge=0, max_digits=24, decimal_places=8)

    @field_validator("a_share_provider")
    @classmethod
    def require_source(cls, value: AShareProvider | None) -> AShareProvider:
        if value is None:
            raise ValueError("A 股数据源必须二选一")
        return value

    @model_validator(mode="after")
    def validate_policy(self) -> "ServicePolicy":
        for code, route in self.routes.items():
            if route.profiles is not None and code != "PT-010":
                raise ValueError("仅 PT-010 支持总结画像")
        if self.scope == "authorized" and self.scope_ids:
            raise ValueError("沿用部署授权时无需指定范围")
        if len(set(self.scope_ids)) != len(self.scope_ids):
            raise ValueError("范围编号不能重复")
        if len(set(self.disabled_provider_ids)) != len(self.disabled_provider_ids):
            raise ValueError("停用配置编号不能重复")
        if len(set(self.disabled_service_keys)) != len(self.disabled_service_keys):
            raise ValueError("限制服务不能重复")
        if (
            self.daily_limit is not None
            and self.monthly_limit is not None
            and self.daily_limit > self.monthly_limit
        ):
            raise ValueError("日额度不能超过月额度")
        return self


class PolicyVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    revision: int = Field(ge=0)
    published_at: datetime | None
    policy: ServicePolicy
    state: Literal["draft", "published", "retired", "discarded"] = "published"
    created_at: datetime | None = None
    base_revision: int | None = None

    @field_validator("policy", mode="before")
    @classmethod
    def read_legacy_policy(cls, value: object) -> object:
        if isinstance(value, dict) and isinstance(routes := value.get("routes"), dict):
            return {
                **value,
                "routes": {code: stored_route(route) for code, route in routes.items()},
            }
        return value


def initial_version() -> PolicyVersion:
    return PolicyVersion(
        revision=0, published_at=None, policy=ServicePolicy(), state="published", created_at=None
    )


async def read_policy(db: AsyncSession) -> PolicyVersion:
    row = await db.scalar(select(Setting.value).where(Setting.key == POLICY_KEY))
    return initial_version() if row is None else PolicyVersion.model_validate(row)


async def freeze_task_route(db: AsyncSession, manifest: dict[str, object]) -> None:
    handler = str(manifest.get("runtime_handler"))
    spec = manifest.get("semantic_inputs")
    code = {"live_correct_real": "PT-025", "transcript.reading_layout": "PT-026"}.get(handler)
    if handler == "live.analysis" and isinstance(spec, dict):
        code = str(spec.get("code"))
    cap = None
    if handler == "prompt.review" and isinstance(spec, dict):
        request = spec.get("request")
        if isinstance(request, dict):
            code = str(request.get("task_code"))
            cap = request.get("max_output_tokens")
            if cap is not None and (
                request.get("mode") != "provider"
                or code not in LIVE_REVIEW_KINDS
                or manifest.get("external_side_effects") is not True
                or type(cap) is not int
                or not 1 <= cap <= MAX_ROUTE_OUTPUT_TOKENS
            ):
                raise ValueError("仅真实评测可收紧单次输出上限")
    quality = "quality_batch" in manifest
    if quality:
        from finintel.quality_batch import LAST_SESSION, OUTPUT_CAP, validate_batch

        batch = manifest["quality_batch"]
        if (
            not isinstance(batch, dict)
            or not isinstance(spec, dict)
            or spec.get("quality_batch") != batch
            or handler == "prompt.review"
            or code not in OUTPUT_CAP
        ):
            raise ValueError("重算缺少场次或阶段身份")
        session = validate_batch(batch)
        cap = OUTPUT_CAP[code]
        if session == LAST_SESSION and code == "PT-003" and spec.get("page", -1) >= 18:
            cap = min(cap, 1280)
        if "quality_output_cap" in manifest:
            requested = manifest["quality_output_cap"]
            if (
                session != LAST_SESSION
                or code != "PT-010"
                or type(requested) is not int
                or "stage_root" in spec
                or not 1 <= requested <= cap
            ):
                raise ValueError("整场收紧上限与阶段不符")
            cap = requested
    if cap is None and code not in ("PT-003", "PT-010", "PT-025", "PT-026"):
        return
    if code == "PT-010" and isinstance(spec, dict) and spec.get("stage_root"):
        root = await db.get(Task, UUID(str(spec["stage_root"])))
        if not root or root.kind != "live.summary" or root.state != "SUCCESS":
            raise ValueError("总结阶段起始任务无效")
        previous = root.input_manifest["semantic_inputs"]
        if previous.get("quality_batch") != spec.get("quality_batch"):
            raise ValueError("总结重算范围与起始任务不一致")
        if any(
            previous.get(k) != spec.get(k)
            for k in ("code", "digest", "session_id", "base", "summary_stage")
        ):
            raise ValueError("总结阶段冻结范围不同")
        manifest["chat_policy"] = FrozenRoute.model_validate(
            root.input_manifest["chat_policy"]
        ).model_dump(mode="json")
        return
    assert code is not None
    version = await read_policy(db)
    route = version.policy.routes.get(code) or default_route(code)
    published = FrozenRoute(
        code=code,
        revision=version.revision,
        route=route,
    )
    frozen = published.model_dump(mode="json")
    if cap is not None:
        # 任务首次落库前冻结。旧样本可能到执行时才解析画像，所有分支均只收紧输出。
        manifest["quality_limit" if quality else "review_only_limit"] = {
            "authorized_max_output_tokens": cap,
            "published_route": published.model_dump(mode="json"),
        }
        route_data = frozen["route"]
        for params in (route_data, *route_data.get("profiles", {}).values()):
            params["max_tokens"] = min(cap, params["max_tokens"])
    manifest["chat_policy"] = frozen


async def policies_lock(db: AsyncSession, *, publish: bool = False) -> None:
    key = func.hashtextextended(LOCK_KEY, 0)
    await db.execute(
        select(
            func.pg_advisory_xact_lock(key) if publish else func.pg_advisory_xact_lock_shared(key)
        )
    )


class AdmissionPolicy(BaseModel):
    model_config = ConfigDict(frozen=True)
    revision: int
    blocked_reason: str | None = None


def registered_provider_join() -> ColumnElement[bool]:
    """Historical ASR runs froze the registration ID in their immutable snapshot."""
    return or_(
        ProviderConfig.id == AgentRun.provider_config_id,
        and_(
            AgentRun.provider_config_id.is_(None),
            cast(ProviderConfig.id, Text) == AgentRun.model_snapshot["provider_config_id"].astext,
            ProviderConfig.provider == AgentRun.model_snapshot["provider"].astext,
            ProviderConfig.model_id == AgentRun.model_snapshot["model_id"].astext,
        ),
    )


async def external_admission(db: AsyncSession, agent_run_id: UUID | None) -> AdmissionPolicy | None:
    """Resolve the actual registered adapter and task scope. Fake adapters remain independent."""
    if agent_run_id is None:
        return None
    row = (
        await db.execute(
            select(
                ProviderConfig.id,
                ProviderConfig.provider,
                ProviderConfig.capability,
                ProviderConfig.model_id,
                ProviderConfig.active,
                ProviderConfig.config["runtime_revision"].astext.label("current_runtime_revision"),
                AgentRun.model_snapshot["runtime_revision"].astext.label("run_runtime_revision"),
                AgentRun.model_snapshot["credential_revision"].astext.label(
                    "run_credential_revision"
                ),
                AgentRun.model_snapshot["provider"].astext.label("snapshot_provider"),
                AgentRun.model_snapshot["simulated"].as_boolean().label("snapshot_simulated"),
            )
            .select_from(AgentRun)
            .outerjoin(ProviderConfig, registered_provider_join())
            .where(AgentRun.id == agent_run_id)
        )
    ).one_or_none()
    if row is None:
        return None
    recorded_real = row.snapshot_simulated is False or row.snapshot_provider not in (None, "fake")
    if row.provider in (None, "fake") and not recorded_real:
        return None
    await policies_lock(db)
    version = await read_policy(db)
    policy = version.policy
    shared_revision = None
    if row.provider == "deepseek":
        shared_revision = await db.scalar(
            select(Setting.value["revision"].astext).where(
                Setting.key == DEEPSEEK_CREDENTIAL_LOADED_KEY
            )
        )
    reason = None
    if row.provider in (None, "fake"):
        reason = "external_provider_unregistered"
    elif row.current_runtime_revision and (
        row.run_runtime_revision != row.current_runtime_revision
        and not (row.current_runtime_revision == "1" and row.run_runtime_revision is None)
    ):
        reason = "external_runtime_config_stale"
    elif (
        shared_revision
        and row.run_credential_revision != shared_revision
        and not (shared_revision == "1" and row.run_credential_revision is None)
    ):
        reason = "external_credential_stale"
    elif (
        row.provider in ("hithink", "tushare")
        and policy.a_share_provider
        and row.provider != policy.a_share_provider
    ):
        reason = "external_a_share_source_mismatch"
    elif not row.active:
        reason = "external_provider_disabled"
    return AdmissionPolicy(
        revision=version.revision,
        blocked_reason=reason,
    )
