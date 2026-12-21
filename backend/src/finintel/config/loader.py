"""Fail-closed configuration precedence and database overlay loading."""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import text

from finintel.config.models import (
    AnalysisPilot,
    ASRNextLive,
    BusinessOverlay,
    CorrectionPilot,
    DefaultsDocument,
    DeploymentSettings,
    EffectiveSettings,
    QueueDocument,
    ReadingLayoutPilot,
    Role,
)
from finintel.db.session import Database

CONFIG_ENV_PREFIX = "FININTEL_"


class ConfigLoadError(RuntimeError):
    """A safe, value-free configuration failure."""


class ConfigRow(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key: str
    value: Any


_DATABASE_KEYS = {
    "config.budget.currency": "budget_currency",
    "config.budget.daily_limit": "daily_limit",
    "config.budget.monthly_limit": "monthly_limit",
    "config.media.retention_days": "media_retention_days",
    "config.media.asr_temp_hours": "media_asr_temp_hours",
}


class EnvironmentOverrides(BaseSettings):
    """Explicit environment overrides; secrets remain path-only references."""

    model_config = SettingsConfigDict(
        env_prefix=CONFIG_ENV_PREFIX,
        case_sensitive=False,
        extra="forbid",
    )

    mode: str | None = None
    capture_enabled: bool | None = None
    paid_calls_enabled: bool | None = None
    timezone: str | None = None
    config_dir: Path | None = None
    db_host: str | None = None
    db_port: int | None = Field(default=None, ge=1, le=65535)
    db_name: str | None = None
    db_user: str | None = None
    db_password_file: Path | None = None
    collector_db_password_file: Path | None = None
    session_key_file: Path | None = None
    provider_key_file: Path | None = None
    platform_key_file: Path | None = None
    password_hash_file: Path | None = None
    media_dir: Path | None = None
    model_dir: Path | None = None
    export_dir: Path | None = None
    backup_dir: Path | None = None
    heartbeat_file: Path | None = None
    bind: str | None = None
    public_origin: str | None = None
    allowed_hosts: str | None = None
    allowed_origins: str | None = None
    password_required: bool | None = None
    lan_enabled: bool | None = None
    lan_http_enabled: bool | None = None
    remote_enabled: bool | None = None
    cookie_secure: bool | None = None
    session_idle_seconds: int | None = Field(default=None, ge=60, le=86400)
    session_max_seconds: int | None = Field(default=None, ge=300, le=86400)
    login_max_failures: int | None = Field(default=None, ge=1, le=20)
    daily_limit: str | None = None
    monthly_limit: str | None = None
    budget_currency: str | None = None
    log_level: str | None = None
    asr_api_key_file: Path | None = None
    asr_sessions: str | None = None
    asr_next_live: str | None = None
    asr_accounts: bool = False
    asr_rate_per_hour: str | None = None
    asr_price_version: str | None = None
    asr_preprocessing: str | None = None
    pro_authorized: bool = False
    analysis_pilot: str | None = None
    correction_pilot: str | None = None
    reading_layout_pilot: str | None = None

    @classmethod
    def allowed_environment_names(cls) -> set[str]:
        return {f"{CONFIG_ENV_PREFIX}{name.upper()}" for name in cls.model_fields}


def _read_yaml(path: Path) -> dict[str, Any]:
    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8"))
    except OSError as error:
        raise ConfigLoadError(f"cannot read configuration file: {path.name}") from error
    except yaml.YAMLError as error:
        raise ConfigLoadError(f"invalid YAML: {path.name}") from error
    if not isinstance(value, dict):
        raise ConfigLoadError(f"configuration root must be an object: {path.name}")
    return value


def _validate_model[ModelT: BaseModel](
    model_type: type[ModelT],
    payload: Mapping[str, Any],
    label: str,
) -> ModelT:
    try:
        return model_type.model_validate(payload)
    except ValidationError as error:
        locations = sorted(
            {
                ".".join(str(part) for part in detail["loc"])
                for detail in error.errors(include_input=False, include_url=False)
            }
        )
        raise ConfigLoadError(f"{label} validation failed at: {', '.join(locations)}") from error


def _csv_tuple(value: str | None) -> tuple[str, ...] | None:
    if value is None:
        return None
    return tuple(item.strip() for item in value.split(",") if item.strip())


def _environment_values(
    role: Role,
    environment: Mapping[str, str],
) -> tuple[EnvironmentOverrides, DeploymentSettings]:
    if environment is os.environ:
        try:
            env = EnvironmentOverrides()
        except ValidationError as error:
            locations = sorted(
                {
                    ".".join(str(part) for part in detail["loc"])
                    for detail in error.errors(include_input=False, include_url=False)
                }
            )
            raise ConfigLoadError(
                f"environment validation failed at: {', '.join(locations)}"
            ) from error
    else:
        allowed = EnvironmentOverrides.allowed_environment_names()
        unknown = sorted(
            key for key in environment if key.startswith(CONFIG_ENV_PREFIX) and key not in allowed
        )
        if unknown:
            raise ConfigLoadError(f"unknown FININTEL environment keys: {', '.join(unknown)}")
        values: dict[str, Any] = {}
        for name in EnvironmentOverrides.model_fields:
            env_name = f"{CONFIG_ENV_PREFIX}{name.upper()}"
            if env_name in environment:
                values[name] = environment[env_name]
        try:
            env = EnvironmentOverrides.model_validate(values)
        except ValidationError as error:
            raise ConfigLoadError("environment validation failed") from error

    config_dir = env.config_dir or Path("/app/config")
    required = {
        "db_host": env.db_host,
        "db_name": env.db_name,
        "db_user": env.db_user,
        "db_password_file": env.db_password_file,
    }
    missing = sorted(name for name, value in required.items() if value is None)
    if missing:
        raise ConfigLoadError(f"missing required deployment values: {', '.join(missing)}")

    try:
        asr_next_live = (
            ASRNextLive.model_validate_json(env.asr_next_live) if env.asr_next_live else None
        )
        analysis_pilot = (
            AnalysisPilot.model_validate_json(env.analysis_pilot) if env.analysis_pilot else None
        )
        correction_pilot = (
            CorrectionPilot.model_validate_json(env.correction_pilot)
            if env.correction_pilot
            else None
        )
        reading_layout_pilot = (
            ReadingLayoutPilot.model_validate_json(env.reading_layout_pilot)
            if env.reading_layout_pilot
            else None
        )
    except ValidationError as error:
        raise ConfigLoadError("下一场 ASR 或文字处理授权配置无效") from error
    deployment_payload: dict[str, Any] = {
        "role": role,
        "config_dir": config_dir,
        "database_host": env.db_host,
        "database_port": env.db_port or 5432,
        "database_name": env.db_name,
        "database_user": env.db_user,
        "database_password_file": env.db_password_file,
        "collector_db_password_file": env.collector_db_password_file,
        "session_key_file": env.session_key_file,
        "provider_key_file": env.provider_key_file,
        "platform_key_file": env.platform_key_file,
        "password_hash_file": env.password_hash_file,
        "media_dir": env.media_dir or Path("/data/media"),
        "model_dir": env.model_dir or Path("/data/models"),
        "export_dir": env.export_dir or Path("/data/exports"),
        "backup_dir": env.backup_dir or Path("/data/backups"),
        "heartbeat_file": env.heartbeat_file or Path("/tmp/finintel-heartbeat.json"),
        "asr_api_key_file": env.asr_api_key_file,
        "asr_sessions": _csv_tuple(env.asr_sessions) or (),
        "asr_next_live": asr_next_live,
        "asr_accounts": env.asr_accounts,
        "asr_rate_per_hour": env.asr_rate_per_hour,
        "asr_price_version": env.asr_price_version,
        "asr_preprocessing": env.asr_preprocessing or "pcm16-v1",
        "pro_authorized": env.pro_authorized,
        "analysis_pilot": analysis_pilot,
        "correction_pilot": correction_pilot,
        "reading_layout_pilot": reading_layout_pilot,
    }
    deployment = _validate_model(DeploymentSettings, deployment_payload, "deployment")
    return env, deployment


def business_overlay(rows: Sequence[ConfigRow]) -> BusinessOverlay:
    values: dict[str, Any] = {}
    for row in rows:
        if not row.key.startswith("config."):
            continue
        field = _DATABASE_KEYS.get(row.key)
        if field is None:
            raise ConfigLoadError(f"unknown or immutable database config key: {row.key}")
        values[field] = row.value
    return _validate_model(BusinessOverlay, values, "database business config")


async def load_database_config_rows(database: Database) -> tuple[ConfigRow, ...]:
    async with database.session() as session:
        result = await session.execute(
            text("SELECT key, value FROM finintel.settings WHERE key LIKE 'config.%' ORDER BY key")
        )
        return tuple(ConfigRow(key=str(key), value=value) for key, value in result.all())


def _apply_overrides(
    defaults: DefaultsDocument,
    env: EnvironmentOverrides,
    overlay: BusinessOverlay,
) -> DefaultsDocument:
    payload = defaults.model_dump(mode="python")
    budget = payload["budget"]
    access = payload["access"]
    runtime = payload["runtime"]
    logging = payload["logging"]

    if overlay.budget_currency is not None:
        budget["currency"] = overlay.budget_currency
    if overlay.daily_limit is not None:
        budget["daily_limit"] = overlay.daily_limit
    if overlay.monthly_limit is not None:
        budget["monthly_limit"] = overlay.monthly_limit
    if overlay.media_retention_days is not None:
        payload["media"]["retention_days"] = overlay.media_retention_days
    if overlay.media_asr_temp_hours is not None:
        payload["media"]["asr_temp_hours"] = overlay.media_asr_temp_hours

    if env.mode is not None:
        runtime["mode"] = env.mode
    if env.capture_enabled is not None:
        runtime["capture_enabled"] = env.capture_enabled
    if env.paid_calls_enabled is not None:
        runtime["paid_calls_enabled"] = env.paid_calls_enabled
    if env.timezone is not None:
        runtime["timezone"] = env.timezone
    if env.password_required is not None:
        access["password_required"] = env.password_required
    if env.bind is not None:
        access["bind"] = env.bind
    if env.lan_enabled is not None:
        access["lan_enabled"] = env.lan_enabled
    if env.lan_http_enabled is not None:
        access["lan_http_enabled"] = env.lan_http_enabled
    if env.remote_enabled is not None:
        access["remote_enabled"] = env.remote_enabled
    if env.public_origin is not None:
        access["public_origin"] = env.public_origin
    if env.cookie_secure is not None:
        access["cookie_secure"] = env.cookie_secure
    if env.session_idle_seconds is not None:
        access["session_idle_seconds"] = env.session_idle_seconds
    if env.session_max_seconds is not None:
        access["session_max_seconds"] = env.session_max_seconds
    if env.login_max_failures is not None:
        access["login_max_failures"] = env.login_max_failures
    if env.allowed_hosts is not None:
        access["allowed_hosts"] = _csv_tuple(env.allowed_hosts)
    if env.allowed_origins is not None:
        access["allowed_origins"] = _csv_tuple(env.allowed_origins)
    if env.budget_currency is not None:
        budget["currency"] = env.budget_currency
    if env.daily_limit is not None:
        budget["daily_limit"] = env.daily_limit
    if env.monthly_limit is not None:
        budget["monthly_limit"] = env.monthly_limit
    if env.log_level is not None:
        logging["level"] = env.log_level

    return _validate_model(DefaultsDocument, payload, "effective configuration")


def load_effective_settings(
    *,
    role: Role,
    config_dir: Path | None = None,
    environment: Mapping[str, str] | None = None,
    database_rows: Sequence[ConfigRow] = (),
) -> EffectiveSettings:
    """Load YAML defaults, DB business overlay and environment overrides."""
    active_environment = environment if environment is not None else os.environ
    root = config_dir or Path(active_environment.get("FININTEL_CONFIG_DIR", "/app/config"))
    defaults = _validate_model(
        DefaultsDocument,
        _read_yaml(root / "defaults.yaml"),
        "defaults.yaml",
    )
    env, deployment = _environment_values(role, active_environment)
    if deployment.config_dir != root:
        raise ConfigLoadError("config_dir values disagree between loader and environment")
    overlay = business_overlay(database_rows)
    effective = _apply_overrides(defaults, env, overlay)
    legacy_asr = (
        deployment.asr_api_key_file,
        deployment.asr_rate_per_hour,
        deployment.asr_price_version,
    )
    if effective.runtime.mode == "live_asr" and (
        role is not Role.WORKER
        or env.mode != "live_asr"
        or env.paid_calls_enabled is not True
        or not (deployment.asr_sessions or deployment.asr_next_live or deployment.asr_accounts)
        or (any(legacy_asr) and not all(legacy_asr))
        or effective.budget.currency != "CNY"
        or (
            not deployment.asr_accounts
            and (effective.budget.daily_limit <= 0 or effective.budget.monthly_limit <= 0)
        )
    ):
        raise ConfigLoadError("真实 ASR 必须显式配置 Worker、场次、价格、凭据与预算")
    if effective.runtime.mode != "live_asr" and (
        deployment.asr_api_key_file
        or deployment.asr_sessions
        or deployment.asr_next_live
        or deployment.asr_accounts
        or deployment.asr_rate_per_hour
        or deployment.asr_price_version
        or deployment.asr_preprocessing != "pcm16-v1"
        or deployment.pro_authorized
        or deployment.correction_pilot is not None
        or deployment.reading_layout_pilot is not None
    ):
        raise ConfigLoadError("非真实 ASR 模式禁止配置试用凭据或场次")
    if effective.runtime.mode == "auto_record" and (
        role is not Role.COLLECTOR
        or env.mode != "auto_record"
        or env.capture_enabled is not True
        or any(k.startswith("BILI_") and v for k, v in active_environment.items())
    ):
        raise ConfigLoadError("常态录制仅允许采集器显式启用，禁止混用单场配置")
    if effective.runtime.mode == "bili_trial" and (
        role is not Role.COLLECTOR
        or env.mode != "bili_trial"
        or env.capture_enabled is not True
        or not active_environment.get("BILI_TRIAL_SESSION")
    ):
        raise ConfigLoadError("单场录制必须显式指定 Collector 和场次")
    contract_path = Path(effective.contracts.queues)
    if not contract_path.is_absolute() and contract_path.parts[:1] == ("config",):
        contract_path = root.parent / contract_path
    elif not contract_path.is_absolute():
        contract_path = root / contract_path
    queues_payload = _read_yaml(contract_path.resolve())
    queues = _validate_model(QueueDocument, queues_payload, "queue contract")
    public = effective.model_dump(mode="json")
    public["queues"] = {
        name: definition.model_dump(mode="json") for name, definition in queues.queues.items()
    }
    policy_hash = hashlib.sha256(
        json.dumps(public, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    return EffectiveSettings(
        defaults=effective,
        deployment=deployment,
        queues=queues,
        policy_hash=policy_hash,
    )


def file_mode(path: Path) -> int:
    """Return permission bits without following symlinks."""
    return path.lstat().st_mode & 0o777


__all__ = [
    "CONFIG_ENV_PREFIX",
    "ConfigLoadError",
    "ConfigRow",
    "EnvironmentOverrides",
    "business_overlay",
    "file_mode",
    "load_database_config_rows",
    "load_effective_settings",
]
