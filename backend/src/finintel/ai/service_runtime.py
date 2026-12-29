"""Versioned published external-service runtime configuration and encrypted credentials."""

import json
from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from hmac import compare_digest
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.deepseek_pricing import ChatTokenTariff
from finintel.ai.service_catalog import DEEPSEEK_CREDENTIAL_LOADED_KEY, SERVICES
from finintel.ai.service_policy import MoneyText, policies_lock
from finintel.auth.platform_sessions import installation_id
from finintel.config.models import DeploymentSettings
from finintel.db.models import AuditLog, ProviderConfig, Setting, Task
from finintel.db.session import Database
from finintel.secret_store.crypto import (
    AADContext,
    CredentialCipher,
    CredentialDecryptionError,
    EncryptedSecret,
)
from finintel.secret_store.files import read_private_text

RuntimeServiceKey = Literal["deepseek.asr", "deepseek.flash", "deepseek.pro"]
SERVICE_KEYS: tuple[RuntimeServiceKey, ...] = ("deepseek.asr", "deepseek.flash", "deepseek.pro")
_PREFIX = "external_services.runtime."
_CREDENTIAL_PREFIX = "external_services.credentials.deepseek."
PositiveMoney = Annotated[MoneyText, Field(gt=0, max_digits=24, decimal_places=8)]


class RuntimeServiceValues(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    endpoint: Literal[
        "https://api.deepseek.com/v1/tools/asr", "https://api.deepseek.com/chat/completions"
    ]
    model_id: Literal["deepseek-tools-asr", "deepseek-flash", "deepseek-v4-pro"]
    price_version: str = Field(min_length=1, max_length=128, pattern=r"^[^:\s]+$")
    rate_per_hour: PositiveMoney | None = None
    preprocessing: Literal["pcm16-v1", "gain-v1"] | None = None
    input_per_million: PositiveMoney | None = None
    output_per_million: PositiveMoney | None = None
    tariff: ChatTokenTariff | None = None

    @model_validator(mode="after")
    def validate_service(self) -> "RuntimeServiceValues":
        asr = self.model_id == "deepseek-tools-asr"
        if asr:
            if (
                self.endpoint != "https://api.deepseek.com/v1/tools/asr"
                or self.rate_per_hour is None
                or self.preprocessing is None
                or self.input_per_million is not None
                or self.output_per_million is not None
                or self.tariff is not None
            ):
                raise ValueError("ASR 配置字段不完整或接口未经批准")
        elif (
            self.endpoint != "https://api.deepseek.com/chat/completions"
            or self.input_per_million is None
            or self.output_per_million is None
            or self.rate_per_hour is not None
            or self.preprocessing is not None
        ):
            raise ValueError("聊天配置字段不完整或接口未经批准")
        if self.tariff is not None and (
            self.tariff.peak.cache_miss_input_per_million != self.input_per_million
            or self.tariff.peak.output_per_million != self.output_per_million
        ):
            raise ValueError("聊天上限价必须等于分时价目的高峰未命中输入价与输出价")
        return self

    @property
    def service_key(self) -> RuntimeServiceKey:
        if self.model_id == "deepseek-v4-pro":
            return "deepseek.pro"
        return "deepseek.asr" if self.model_id == "deepseek-tools-asr" else "deepseek.flash"


class RuntimeServiceVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    key: RuntimeServiceKey
    revision: int = Field(ge=1)
    published_at: datetime
    values: RuntimeServiceValues
    credential_configured: bool = True

    @property
    def adapter_version(self) -> str:
        base = "poc04-asr-v1" if self.key == "deepseek.asr" else "correction-chat-v1"
        return base if self.revision == 1 else f"{base}-managed-{self.revision}"


class StoredRuntimeVersion(RuntimeServiceVersion):
    # Legacy v1–vN per-service envelopes stay readable as historical records.
    credential_ref: UUID | None = None
    envelope: str | None = Field(default=None, repr=False)


class SharedCredentialVersion(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    revision: int = Field(ge=1)
    published_at: datetime
    credential_ref: UUID
    envelope: str = Field(repr=False)


class SharedCredentialState(BaseModel):
    load_progress: str | None = None
    published_revision: int | None = None
    loaded_revision: int | None = None
    published_at: datetime | None = None
    credential_configured: bool = False


class SharedCredentialWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    base_revision: int = Field(ge=0)
    api_key: SecretStr = Field(min_length=1, max_length=4096)


class RuntimeServiceState(BaseModel):
    load_progress: str | None = None
    key: RuntimeServiceKey
    published: RuntimeServiceVersion
    loaded_revision: int | None
    versions: list[RuntimeServiceVersion]


class RuntimeServiceWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    base_revision: int = Field(ge=0)
    values: RuntimeServiceValues
    api_key: SecretStr | None = Field(default=None, min_length=1, max_length=4096)


def _key(key: RuntimeServiceKey, suffix: str) -> str:
    return f"{_PREFIX}{key}.{suffix}"


async def _setting(db: AsyncSession, name: str) -> dict[str, object] | None:
    return await db.scalar(select(Setting.value).where(Setting.key == name))


async def _set(db: AsyncSession, name: str, value: dict[str, object]) -> None:
    await db.execute(
        insert(Setting)
        .values(key=name, value=value)
        .on_conflict_do_update(
            index_elements=[Setting.key], set_={"value": value, "updated_at": func.now()}
        )
    )


def public(version: StoredRuntimeVersion) -> RuntimeServiceVersion:
    return RuntimeServiceVersion.model_validate(
        version.model_dump(exclude={"credential_ref", "envelope"})
    )


async def _with_tariff(
    db: AsyncSession, key: RuntimeServiceKey, version: StoredRuntimeVersion
) -> StoredRuntimeVersion:
    data = await _setting(db, _key(key, f"tariff.{version.revision}"))
    if data is None:
        return version
    tariff = ChatTokenTariff.model_validate(data)
    return version.model_copy(
        update={"values": version.values.model_copy(update={"tariff": tariff})}
    )


async def latest(db: AsyncSession, key: RuntimeServiceKey) -> StoredRuntimeVersion | None:
    data = await _setting(db, _key(key, "published"))
    if data is None:
        return None
    return await _with_tariff(db, key, StoredRuntimeVersion.model_validate(data))


async def loaded_revision(db: AsyncSession, key: RuntimeServiceKey) -> int | None:
    row = await _setting(db, _key(key, "loaded"))
    return int(str(row["revision"])) if row and row.get("revision") else None


async def _history(db: AsyncSession, key: RuntimeServiceKey) -> list[RuntimeServiceVersion]:
    rows = await db.scalars(
        select(Setting.value).where(Setting.key.startswith(_key(key, "version.")))
    )
    versions = [
        public(await _with_tariff(db, key, StoredRuntimeVersion.model_validate(row)))
        for row in rows
    ]
    return sorted(
        versions,
        key=lambda item: item.revision,
        reverse=True,
    )


async def runtime_state(db: AsyncSession) -> list[RuntimeServiceState]:
    result = []
    for key in SERVICE_KEYS:
        version = await latest(db, key)
        if version is not None:
            result.append(
                RuntimeServiceState(
                    key=key,
                    published=public(version),
                    loaded_revision=await loaded_revision(db, key),
                    versions=await _history(db, key),
                )
            )
    return result


def _legacy_context(installation: str, key: RuntimeServiceKey, ref: UUID) -> AADContext:
    return AADContext(installation, str(ref), f"external-service:{key}")


def _shared_context(installation: str, ref: UUID) -> AADContext:
    return AADContext(installation, str(ref), "external-provider:deepseek")


def _make_version(values: RuntimeServiceValues, revision: int) -> StoredRuntimeVersion:
    return StoredRuntimeVersion(
        key=values.service_key,
        revision=revision,
        published_at=datetime.now(UTC),
        values=values,
    )


async def _latest_shared(db: AsyncSession) -> SharedCredentialVersion | None:
    row = await _setting(db, _CREDENTIAL_PREFIX + "published")
    return SharedCredentialVersion.model_validate(row) if row is not None else None


async def _loaded_shared_revision(db: AsyncSession) -> int | None:
    row = await _setting(db, DEEPSEEK_CREDENTIAL_LOADED_KEY)
    return int(str(row["revision"])) if row is not None else None


async def shared_credential_state(db: AsyncSession) -> SharedCredentialState:
    version = await _latest_shared(db)
    return SharedCredentialState(
        published_revision=version.revision if version else None,
        loaded_revision=await _loaded_shared_revision(db),
        published_at=version.published_at if version else None,
        credential_configured=version is not None,
    )


def open_shared_credential(
    version: SharedCredentialVersion,
    cipher: CredentialCipher,
    installation: str,
) -> SecretStr:
    envelope = EncryptedSecret.from_storage(version.envelope.encode())
    return SecretStr(
        cipher.open(envelope, _shared_context(installation, version.credential_ref)).decode()
    )


def _new_shared(
    raw: SecretStr,
    revision: int,
    cipher: CredentialCipher,
    installation: str,
) -> SharedCredentialVersion:
    key = raw.get_secret_value()
    if not key.strip() or any(ch.isspace() for ch in key):
        raise ValueError("API Key 格式无效")
    ref = uuid4()
    envelope = cipher.seal(key.encode(), _shared_context(installation, ref)).to_storage().decode()
    return SharedCredentialVersion(
        revision=revision,
        published_at=datetime.now(UTC),
        credential_ref=ref,
        envelope=envelope,
    )


async def _save_shared(db: AsyncSession, version: SharedCredentialVersion) -> None:
    value = version.model_dump(mode="json")
    db.add(Setting(key=_CREDENTIAL_PREFIX + f"version.{version.revision}", value=value))
    await _set(db, _CREDENTIAL_PREFIX + "published", value)
    db.add(
        AuditLog(
            actor="local",
            operation="external_services.deepseek_credential_published",
            changes={"revision": version.revision, "provider": "deepseek"},
        )
    )


async def publish_shared_credential(
    db: AsyncSession,
    request: SharedCredentialWrite,
    cipher: CredentialCipher,
    installation: str,
) -> SharedCredentialState:
    await policies_lock(db, publish=True)
    previous = await _latest_shared(db)
    if (previous.revision if previous else 0) != request.base_revision:
        raise ValueError("DeepSeek 凭据版本已变化")
    if previous is None:
        for key in SERVICE_KEYS:
            if await pending_tasks(db, key):
                raise ValueError("存在待完成的 DeepSeek 任务，暂不能初始化新的统一凭据")
    version = _new_shared(request.api_key, request.base_revision + 1, cipher, installation)
    await _save_shared(db, version)
    return SharedCredentialState(
        published_revision=version.revision,
        loaded_revision=await _loaded_shared_revision(db),
        published_at=version.published_at,
        credential_configured=True,
    )


async def mark_shared_loaded(
    db: AsyncSession, version: SharedCredentialVersion, *, pro_loaded: bool | None = None
) -> None:
    await policies_lock(db, publish=True)
    # 只有负责 Pro 路由的 Worker 才能清除该标记。批处理 Worker 不承载 Pro，
    # 传入 None 保留主 Worker 已加载状态，避免较晚启动时把共享标记清空。
    if pro_loaded is False and await loaded_revision(db, "deepseek.pro"):
        await _set(db, _key("deepseek.pro", "loaded"), {})
    await db.execute(
        update(ProviderConfig)
        .where(ProviderConfig.provider == "deepseek")
        .values(secret_ref=str(version.credential_ref))
    )
    await _set(db, DEEPSEEK_CREDENTIAL_LOADED_KEY, {"revision": version.revision})


def stored_version_payload(version: StoredRuntimeVersion) -> dict[str, object]:
    """生成旧版 Worker 可读取的运行版本；完整分时价目另行持久化。"""

    value = version.model_dump(mode="json")
    # 旧版 Worker 使用 extra=forbid 读取此结构，因此新价目独立保存。旧程序回滚后
    # 继续读取 values 中的高峰、缓存未命中上限，不会因未知字段而启动失败。
    stored_values = value["values"]
    assert isinstance(stored_values, dict)
    stored_values.pop("tariff", None)
    return value


async def save_version(db: AsyncSession, version: StoredRuntimeVersion) -> None:
    value = stored_version_payload(version)
    db.add(Setting(key=_key(version.key, f"version.{version.revision}"), value=value))
    await _set(db, _key(version.key, "published"), value)
    tariff = version.values.tariff
    if tariff is not None:
        await _set(
            db, _key(version.key, f"tariff.{version.revision}"), tariff.model_dump(mode="json")
        )
    db.add(
        AuditLog(
            actor="local",
            operation="external_services.runtime_published",
            changes=public(version).model_dump(mode="json"),
        )
    )


def _open_legacy_credential(
    version: StoredRuntimeVersion,
    cipher: CredentialCipher,
    installation: str,
) -> SecretStr:
    if version.envelope is None or version.credential_ref is None:
        raise ValueError("旧运行配置凭据缺失")
    envelope = EncryptedSecret.from_storage(version.envelope.encode())
    return SecretStr(
        cipher.open(
            envelope, _legacy_context(installation, version.key, version.credential_ref)
        ).decode()
    )


def legacy_asr(deployment: DeploymentSettings) -> RuntimeServiceValues:
    if deployment.asr_rate_per_hour is None or not deployment.asr_price_version:
        raise ValueError("尚无管理中心 ASR 配置，缺少首次迁移价格")
    return RuntimeServiceValues(
        endpoint="https://api.deepseek.com/v1/tools/asr",
        model_id="deepseek-tools-asr",
        price_version=deployment.asr_price_version,
        rate_per_hour=deployment.asr_rate_per_hour,
        preprocessing=deployment.asr_preprocessing,
    )


async def legacy_flash(
    db: AsyncSession, deployment: DeploymentSettings
) -> RuntimeServiceValues | None:
    pilots = [
        p
        for p in (deployment.correction_pilot, deployment.reading_layout_pilot)
        if p and p.price_version is not None
    ]
    if len(pilots) == 2 and (
        pilots[0].price_version,
        pilots[0].input_per_million,
        pilots[0].output_per_million,
    ) != (pilots[1].price_version, pilots[1].input_per_million, pilots[1].output_per_million):
        raise ValueError("首次迁移 Flash 价格不一致")
    if pilots:
        pilot = pilots[0]
        assert pilot.price_version is not None
        assert pilot.input_per_million is not None
        assert pilot.output_per_million is not None
        price_version, input_price, output_price = (
            pilot.price_version,
            pilot.input_per_million,
            pilot.output_per_million,
        )
    else:
        row = await db.scalar(
            select(ProviderConfig).where(
                ProviderConfig.provider == "deepseek",
                ProviderConfig.capability == "chat",
                ProviderConfig.model_id == "deepseek-flash",
            )
        )
        if row is None:
            return None
        price_version, input_price, output_price = (
            str(row.config["price_version"]),
            Decimal(str(row.config["input_per_million"])),
            Decimal(str(row.config["output_per_million"])),
        )
    return RuntimeServiceValues(
        endpoint="https://api.deepseek.com/chat/completions",
        model_id="deepseek-flash",
        price_version=price_version,
        input_per_million=input_price,
        output_per_million=output_price,
    )


async def pending_tasks(db: AsyncSession, key: RuntimeServiceKey) -> bool:
    if key == "deepseek.asr":
        check = (Task.kind == "live_segment.asr") & (
            Task.input_manifest["semantic_inputs"]["signature"].astext.startswith(
                "pcm16-v1:deepseek:"
            )
            | Task.input_manifest["config_signature"].astext.startswith("pcm16-v1:deepseek:")
        )
    else:
        check = (
            (Task.kind == "live_segment.correct")
            & (Task.input_manifest["runtime_handler"].astext == "live_correct_real")
        ) | (
            Task.kind.in_(
                (
                    "transcript.reading_layout",
                    "prompt.test.correction",
                    "prompt.test.reading",
                    "prompt.test.topics",
                    "prompt.test.rebuild",
                    "prompt.test.summary",
                    "live.analysis",
                    "live.topics",
                    "live.summary",
                )
            )
            & Task.input_manifest["external_side_effects"].as_boolean().is_(True)
        )
    return bool(
        await db.scalar(
            select(func.count())
            .select_from(Task)
            .where(
                check,
                Task.state.not_in(("SUCCESS", "CANCELLED", "FAILED", "PARTIAL_SUCCESS")),
            )
        )
    )


async def prepare_runtime(
    database: Database,
    cipher: CredentialCipher,
    deployment: DeploymentSettings,
    *,
    legacy_secret: Callable[[], SecretStr] | None = None,
) -> tuple[str, dict[RuntimeServiceKey, StoredRuntimeVersion], SharedCredentialVersion]:
    """Import legacy prices and credential once, then load the shared key atomically."""
    install = await installation_id(database)

    def read_legacy() -> SecretStr:
        if legacy_secret is not None:
            return legacy_secret()
        if deployment.asr_api_key_file is None:
            raise ValueError("管理中心尚未完成凭据迁移，缺少首次导入密钥")
        return SecretStr(read_private_text(deployment.asr_api_key_file))

    selected = {}
    legacy_versions: list[StoredRuntimeVersion] = []
    async with database.session_factory.begin() as db:
        await policies_lock(db, publish=True)
        pending = {key: await pending_tasks(db, key) for key in SERVICE_KEYS}
        for key in SERVICE_KEYS:
            version = await latest(db, key)
            if key == "deepseek.pro" and (version is None or not deployment.pro_authorized):
                continue
            if version is None:
                values = (
                    legacy_asr(deployment)
                    if key == "deepseek.asr"
                    else await legacy_flash(db, deployment)
                )
                if values is None:
                    continue
                row = await db.scalar(
                    select(ProviderConfig).where(
                        ProviderConfig.provider == "deepseek",
                        ProviderConfig.model_id == values.model_id,
                        ProviderConfig.capability == ("asr" if key == "deepseek.asr" else "chat"),
                    )
                )
                if row is not None:
                    for field in (
                        "price_version",
                        "rate_per_hour",
                        "input_per_million",
                        "output_per_million",
                    ):
                        val = getattr(values, field)
                        if val is not None and str(row.config.get(field)) != str(val):
                            raise ValueError("首次迁移配置与历史适配器登记不一致")
                version = _make_version(values, 1)
                await save_version(db, version)
            else:
                legacy_versions.append(version)
            applied = await loaded_revision(db, key) or 1
            if applied != version.revision and pending[key]:
                previous = await _setting(db, _key(key, f"version.{applied}"))
                if previous is None:
                    raise ValueError("已加载配置版本缺失")
                version = await _with_tariff(db, key, StoredRuntimeVersion.model_validate(previous))
                legacy_versions.append(version)
            selected[key] = version

        shared = await _latest_shared(db)
        if shared is None:
            # Prior per-service credentials must agree; no arbitrary winner during migration.
            credentials = [
                _open_legacy_credential(version, cipher, install) for version in legacy_versions
            ]
            initial = credentials[0] if credentials else read_legacy()
            if any(
                not compare_digest(
                    initial.get_secret_value().encode(), item.get_secret_value().encode()
                )
                for item in credentials[1:]
            ):
                raise ValueError("DeepSeek 旧服务密钥不一致，请先在管理中心确认统一凭据")
            shared = _new_shared(initial, 1, cipher, install)
            await _save_shared(db, shared)
        applied_key = await _loaded_shared_revision(db) or 1
        if applied_key != shared.revision and any(pending.values()):
            previous_key = await _setting(db, _CREDENTIAL_PREFIX + f"version.{applied_key}")
            if previous_key is None:
                raise ValueError("已加载 DeepSeek 凭据版本缺失")
            shared = SharedCredentialVersion.model_validate(previous_key)
    return install, selected, shared


async def mark_loaded(db: AsyncSession, version: StoredRuntimeVersion) -> None:
    await _set(db, _key(version.key, "loaded"), {"revision": version.revision})


async def publish_runtime(
    db: AsyncSession,
    key: RuntimeServiceKey,
    request: RuntimeServiceWrite,
) -> RuntimeServiceVersion:
    await policies_lock(db, publish=True)
    previous = await latest(db, key)
    if (previous is None and key != "deepseek.pro") or (
        previous.revision if previous else 0
    ) != request.base_revision:
        raise ValueError("配置版本已变化或尚未导入")
    if request.values.service_key != key:
        raise ValueError("服务标识与配置不一致")
    if request.api_key is not None:
        raise ValueError("请在 DeepSeek 统一凭据中更换 API Key")
    if await _latest_shared(db) is None:
        raise ValueError("请先完成 DeepSeek 统一凭据迁移")
    tariff = request.values.tariff
    if request.values.model_id != "deepseek-tools-asr":
        if tariff is None:
            raise ValueError("聊天服务新价目必须包含分时与缓存价格")
        if tariff.effective_from.astimezone(UTC) > datetime.now(UTC):
            raise ValueError("新价目生效时间不能晚于本次发布，请到生效后再发布")
    version = _make_version(request.values, request.base_revision + 1)
    await save_version(db, version)
    return public(version)


FinancialProvider = Literal["hithink", "tushare", "longbridge"]
FINANCIAL_PROVIDERS: tuple[FinancialProvider, ...] = ("hithink", "tushare", "longbridge")


class FinancialCredentialState(BaseModel):
    provider: FinancialProvider
    revision: int = Field(ge=0)
    published_at: datetime | None
    local_readable: bool | None = None


class FinancialCredentialWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    provider: FinancialProvider
    base_revision: int = Field(ge=0)
    fields: dict[str, SecretStr] = Field(min_length=1, max_length=3, repr=False)

    @model_validator(mode="after")
    def validate_fields(self) -> "FinancialCredentialWrite":
        expected = next(s.credential_fields for s in SERVICES if s.provider == self.provider)
        if set(self.fields) != set(expected):
            raise ValueError("请按对应财经服务完整填写凭据")
        for secret in self.fields.values():
            raw = secret.get_secret_value()
            if not 1 <= len(raw) <= 4096 or not raw.isprintable() or any(c.isspace() for c in raw):
                raise ValueError("凭据长度应为 1 至 4096，不能包含空白或控制字符")
        return self

    def payload(self) -> bytes:
        return json.dumps(
            {k: v.get_secret_value() for k, v in self.fields.items()}, sort_keys=True
        ).encode()


def open_financial_credential(
    provider: FinancialProvider,
    version: SharedCredentialVersion,
    cipher: CredentialCipher,
    installation: str,
) -> dict[str, SecretStr]:
    """后台和已授权探针共用同一个读取入口，不联网，不写入调用或加载标记。"""
    payload = cipher.open(
        EncryptedSecret.from_storage(version.envelope.encode()),
        AADContext(installation, str(version.credential_ref), f"external-provider:{provider}"),
    )
    fields = FinancialCredentialWrite(
        provider=provider, base_revision=version.revision, fields=json.loads(payload)
    ).fields
    if not all(secret.get_secret_value().isascii() for secret in fields.values()):
        raise ValueError("凭据格式无效")
    return fields


async def financial_credential_state(
    db: AsyncSession,
    provider: FinancialProvider,
    *,
    cipher: CredentialCipher | None = None,
    installation: str | None = None,
) -> FinancialCredentialState:
    value = await _setting(db, f"external_services.credentials.{provider}.published")
    version = SharedCredentialVersion.model_validate(value) if value is not None else None
    readable = None
    if version is not None and cipher is not None and installation is not None:
        try:
            open_financial_credential(provider, version, cipher, installation)
            readable = True
        except (CredentialDecryptionError, ValueError):
            readable = False
    return FinancialCredentialState(
        provider=provider,
        local_readable=readable,
        revision=version.revision if version else 0,
        published_at=version.published_at if version else None,
    )


async def financial_credential_states(
    db: AsyncSession, cipher: CredentialCipher | None
) -> list[FinancialCredentialState]:
    # 读取现有安装标识，查询不得调用会自动初始化安装标识的写入路径。
    install = await _setting(db, "installation.id")
    try:
        installation = str(UUID(str(install["uuid"]))) if install else None
    except (KeyError, ValueError):
        installation = None
    return [
        await financial_credential_state(db, provider, cipher=cipher, installation=installation)
        for provider in FINANCIAL_PROVIDERS
    ]


async def publish_financial_credential(
    db: AsyncSession, body: FinancialCredentialWrite, cipher: CredentialCipher, installation: str
) -> FinancialCredentialState:
    await policies_lock(db, publish=True)
    current = await financial_credential_state(db, body.provider)
    if current.revision != body.base_revision:
        raise ValueError("该服务的凭据已更新，请刷新后重试")
    ref = uuid4()
    context = AADContext(installation, str(ref), f"external-provider:{body.provider}")
    version = SharedCredentialVersion(
        revision=current.revision + 1,
        published_at=datetime.now(UTC),
        credential_ref=ref,
        envelope=cipher.seal(body.payload(), context).to_storage().decode(),
    )
    prefix = f"external_services.credentials.{body.provider}."
    value = version.model_dump(mode="json")
    db.add(Setting(key=prefix + f"version.{version.revision}", value=value))
    await _set(db, prefix + "published", value)
    db.add(
        AuditLog(
            actor="local",
            operation="external_services.financial_credential_published",
            changes={"provider": body.provider, "revision": version.revision},
        )
    )
    return FinancialCredentialState(
        provider=body.provider, revision=version.revision, published_at=version.published_at
    )
