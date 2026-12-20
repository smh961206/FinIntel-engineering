"""Versioned published external-service runtime configuration and encrypted credentials."""

from collections.abc import Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Annotated, Literal
from uuid import UUID, uuid4

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.service_policy import MoneyText, policies_lock
from finintel.auth.platform_sessions import installation_id
from finintel.config.models import DeploymentSettings
from finintel.db.models import AuditLog, ProviderConfig, Setting, Task
from finintel.db.session import Database
from finintel.secret_store.crypto import AADContext, CredentialCipher, EncryptedSecret
from finintel.secret_store.files import read_private_text

RuntimeServiceKey = Literal["deepseek.asr", "deepseek.flash"]
SERVICE_KEYS: tuple[RuntimeServiceKey, ...] = ("deepseek.asr", "deepseek.flash")
_PREFIX = "external_services.runtime."
PositiveMoney = Annotated[MoneyText, Field(gt=0, max_digits=24, decimal_places=8)]


class RuntimeServiceValues(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    endpoint: Literal[
        "https://api.deepseek.com/v1/tools/asr", "https://api.deepseek.com/chat/completions"
    ]
    model_id: Literal["deepseek-tools-asr", "deepseek-flash"]
    price_version: str = Field(min_length=1, max_length=128, pattern=r"^[^:\s]+$")
    rate_per_hour: PositiveMoney | None = None
    preprocessing: Literal["pcm16-v1", "gain-v1"] | None = None
    input_per_million: PositiveMoney | None = None
    output_per_million: PositiveMoney | None = None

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
            ):
                raise ValueError("ASR 配置字段不完整或接口未经批准")
        elif (
            self.endpoint != "https://api.deepseek.com/chat/completions"
            or self.input_per_million is None
            or self.output_per_million is None
            or self.rate_per_hour is not None
            or self.preprocessing is not None
        ):
            raise ValueError("Flash 配置字段不完整或接口未经批准")
        return self

    @property
    def service_key(self) -> RuntimeServiceKey:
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
    credential_ref: UUID
    envelope: str = Field(repr=False)


class RuntimeServiceState(BaseModel):
    key: RuntimeServiceKey
    published: RuntimeServiceVersion
    loaded_revision: int | None
    versions: list[RuntimeServiceVersion]


class RuntimeServiceWrite(BaseModel):
    model_config = ConfigDict(extra="forbid", hide_input_in_errors=True)
    base_revision: int = Field(ge=1)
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


async def latest(db: AsyncSession, key: RuntimeServiceKey) -> StoredRuntimeVersion | None:
    data = await _setting(db, _key(key, "published"))
    return StoredRuntimeVersion.model_validate(data) if data is not None else None


async def loaded_revision(db: AsyncSession, key: RuntimeServiceKey) -> int | None:
    row = await _setting(db, _key(key, "loaded"))
    return int(str(row["revision"])) if row is not None else None


async def _history(db: AsyncSession, key: RuntimeServiceKey) -> list[RuntimeServiceVersion]:
    rows = await db.scalars(
        select(Setting.value).where(Setting.key.startswith(_key(key, "version.")))
    )
    return sorted(
        [public(StoredRuntimeVersion.model_validate(row)) for row in rows],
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


def _context(installation: str, key: RuntimeServiceKey, ref: UUID) -> AADContext:
    return AADContext(installation, str(ref), f"external-service:{key}")


def _make_version(
    values: RuntimeServiceValues,
    revision: int,
    cipher: CredentialCipher,
    installation: str,
    credential: SecretStr | None,
    previous: StoredRuntimeVersion | None = None,
) -> StoredRuntimeVersion:
    if credential is None:
        if previous is None:
            raise ValueError("缺少外部服务初始凭据")
        ref, envelope = previous.credential_ref, previous.envelope
    else:
        raw = credential.get_secret_value()
        if not raw.strip() or any(ch.isspace() for ch in raw):
            raise ValueError("API Key 格式无效")
        ref = uuid4()
        envelope = (
            cipher.seal(raw.encode(), _context(installation, values.service_key, ref))
            .to_storage()
            .decode()
        )
    return StoredRuntimeVersion(
        key=values.service_key,
        revision=revision,
        published_at=datetime.now(UTC),
        values=values,
        credential_ref=ref,
        envelope=envelope,
    )


async def save_version(db: AsyncSession, version: StoredRuntimeVersion) -> None:
    value = version.model_dump(mode="json")
    db.add(Setting(key=_key(version.key, f"version.{version.revision}"), value=value))
    await _set(db, _key(version.key, "published"), value)
    db.add(
        AuditLog(
            actor="local",
            operation="external_services.runtime_published",
            changes=public(version).model_dump(mode="json"),
        )
    )


def open_credential(
    version: StoredRuntimeVersion,
    cipher: CredentialCipher,
    installation: str,
) -> SecretStr:
    envelope = EncryptedSecret.from_storage(version.envelope.encode())
    return SecretStr(
        cipher.open(envelope, _context(installation, version.key, version.credential_ref)).decode()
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
            (Task.kind == "transcript.reading_layout")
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
) -> tuple[str, dict[RuntimeServiceKey, StoredRuntimeVersion]]:
    """Seed once; choose the published version only at a safe worker startup."""
    install = await installation_id(database)

    def read_legacy() -> SecretStr:
        if legacy_secret is not None:
            return legacy_secret()
        if deployment.asr_api_key_file is None:
            raise ValueError("管理中心尚未完成凭据迁移，缺少首次导入密钥")
        return SecretStr(read_private_text(deployment.asr_api_key_file))

    selected = {}
    async with database.session_factory.begin() as db:
        await policies_lock(db, publish=True)
        for key in SERVICE_KEYS:
            version = await latest(db, key)
            if version is None:
                values = (
                    legacy_asr(deployment)
                    if key == "deepseek.asr"
                    else await legacy_flash(db, deployment)
                )
                if values is None:
                    continue
                # A pre-existing registration is immutable evidence of the legacy tariff.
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
                version = _make_version(values, 1, cipher, install, read_legacy())
                await save_version(db, version)
            applied = await loaded_revision(db, key) or 1
            if applied != version.revision and await pending_tasks(db, key):
                previous = await _setting(db, _key(key, f"version.{applied}"))
                if previous is None:
                    raise ValueError("已加载配置版本缺失")
                version = StoredRuntimeVersion.model_validate(previous)
            selected[key] = version
    return install, selected


async def mark_loaded(db: AsyncSession, version: StoredRuntimeVersion) -> None:
    await _set(db, _key(version.key, "loaded"), {"revision": version.revision})


async def publish_runtime(
    db: AsyncSession,
    key: RuntimeServiceKey,
    request: RuntimeServiceWrite,
    cipher: CredentialCipher,
    installation: str,
) -> RuntimeServiceVersion:
    await policies_lock(db, publish=True)
    previous = await latest(db, key)
    if previous is None or previous.revision != request.base_revision:
        raise ValueError("配置版本已变化或尚未导入")
    if request.values.service_key != key:
        raise ValueError("服务标识与配置不一致")
    version = _make_version(
        request.values,
        previous.revision + 1,
        cipher,
        installation,
        request.api_key,
        previous,
    )
    await save_version(db, version)
    return public(version)
