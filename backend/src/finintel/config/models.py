"""Pydantic models for versioned defaults and fail-closed deployment settings."""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from enum import StrEnum
from ipaddress import IPv4Address, IPv4Network
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_PRIVATE_LAN_NETWORKS = (
    IPv4Network("10.0.0.0/8"),
    IPv4Network("172.16.0.0/12"),
    IPv4Network("192.168.0.0/16"),
)


def _is_private_lan_ipv4(host: str) -> bool:
    try:
        address = IPv4Address(host)
    except ValueError:
        return False
    return any(address in network for network in _PRIVATE_LAN_NETWORKS)


def _validate_exact_origin(origin: str, allowed_hosts: set[str]) -> str:
    parsed = urlsplit(origin)
    if (
        parsed.scheme not in {"http", "https"}
        or parsed.hostname is None
        or parsed.hostname not in allowed_hosts
        or parsed.username is not None
        or parsed.password is not None
        or parsed.path not in {"", "/"}
        or parsed.query
        or parsed.fragment
        or origin != f"{parsed.scheme}://{parsed.netloc}"
    ):
        raise ValueError("allowed_origins must contain exact scheme, host and port origins")
    try:
        port = parsed.port
    except ValueError as error:
        raise ValueError("allowed_origins contains an invalid port") from error
    if port == 0:
        raise ValueError("allowed_origins contains an invalid port")
    return parsed.hostname


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Role(StrEnum):
    API = "api"
    COLLECTOR = "collector"
    WORKER = "worker"
    SCHEDULER = "scheduler"
    MIGRATE = "migrate"
    RECOVER = "recover"
    HEALTHCHECK = "healthcheck"


class RuntimeConfig(StrictModel):
    mode: Literal["fake", "bili_trial", "auto_record", "live_asr"] = "fake"
    capture_enabled: bool = False
    paid_calls_enabled: bool = False
    timezone: str = "Asia/Shanghai"
    schema_required: bool = True

    @model_validator(mode="after")
    def require_safe_mode(self) -> RuntimeConfig:
        if self.paid_calls_enabled != (self.mode == "live_asr") or self.capture_enabled != (
            self.mode in ("bili_trial", "auto_record")
        ):
            raise ValueError("录制和经授权的 ASR 必须显式使用对应运行模式")
        return self


class AccessConfig(StrictModel):
    bind: str = "127.0.0.1"
    public_origin: str = "http://localhost:8080"
    password_required: bool = False
    lan_enabled: bool = False
    lan_http_enabled: bool = False
    remote_enabled: bool = False
    cookie_secure: bool = False
    session_idle_seconds: int = Field(default=1800, ge=60, le=86400)
    session_max_seconds: int = Field(default=43200, ge=300, le=86400)
    login_max_failures: int = Field(default=5, ge=1, le=20)
    login_window_seconds: int = Field(default=300, ge=30, le=3600)
    login_block_seconds: int = Field(default=300, ge=30, le=3600)
    allowed_hosts: tuple[str, ...] = ("localhost", "127.0.0.1", "::1")
    allowed_origins: tuple[str, ...] = (
        "http://localhost:8080",
        "http://127.0.0.1:8080",
    )

    @model_validator(mode="after")
    def enforce_access_boundary(self) -> AccessConfig:
        if self.remote_enabled:
            raise ValueError(
                "remote access is disabled until password, TLS and trusted-proxy "
                "deployment are complete"
            )
        if self.session_idle_seconds > self.session_max_seconds:
            raise ValueError("session idle timeout cannot exceed absolute timeout")
        if not self.allowed_hosts:
            raise ValueError("allowed_hosts cannot be empty")
        forbidden_hosts = {"*", "0.0.0.0", "::"}
        if forbidden_hosts.intersection(self.allowed_hosts):
            raise ValueError("wildcard or remote bind values are forbidden in allowed_hosts")
        allowed_host_set = set(self.allowed_hosts)
        private_lan_hosts = {host for host in allowed_host_set if _is_private_lan_ipv4(host)}
        if not allowed_host_set.issubset(_LOOPBACK_HOSTS | private_lan_hosts):
            raise ValueError(
                "allowed_hosts must contain only loopback names or explicit RFC1918 IPv4 hosts"
            )
        if self.lan_enabled:
            if not self.password_required:
                raise ValueError("private LAN mode requires password authentication")
            if not private_lan_hosts:
                raise ValueError("private LAN mode requires an explicit RFC1918 IPv4 host")
            if self.bind not in {"0.0.0.0", *private_lan_hosts}:
                raise ValueError(
                    "private LAN bind must be an allowed RFC1918 IPv4 address or 0.0.0.0"
                )
        else:
            if private_lan_hosts:
                raise ValueError("non-loopback hosts require private LAN mode")
            if self.bind not in {"127.0.0.1", "::1"}:
                raise ValueError("local mode bind must use a loopback address")
        if self.public_origin not in self.allowed_origins:
            raise ValueError("public_origin must be present in allowed_origins")
        parsed = urlsplit(self.public_origin)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in allowed_host_set:
            raise ValueError("public_origin must use an explicit allowed host")
        if parsed.scheme != "https" and self.cookie_secure:
            raise ValueError("Secure cookies require an HTTPS public origin")
        for origin in self.allowed_origins:
            _validate_exact_origin(origin, allowed_host_set)
        if self.lan_http_enabled:
            if (
                not self.lan_enabled
                or private_lan_hosts != {self.bind}
                or parsed.hostname != self.bind
                or parsed.scheme != "http"
                or any(
                    urlsplit(origin).hostname in private_lan_hosts and origin != self.public_origin
                    for origin in self.allowed_origins
                )
            ):
                raise ValueError("LAN HTTP requires one exact private bind and origin")
        elif self.lan_enabled:
            if parsed.hostname not in private_lan_hosts or not self.cookie_secure:
                raise ValueError("private LAN requires a private HTTPS origin and Secure cookies")
            if any(
                urlsplit(origin).hostname in private_lan_hosts
                and urlsplit(origin).scheme != "https"
                for origin in self.allowed_origins
            ):
                raise ValueError("private LAN HTTP origins are not approved")
        return self


class BudgetConfig(StrictModel):
    currency: str = Field(default="CNY", pattern=r"^[A-Z]{3}$")
    daily_limit: Decimal = Field(default=Decimal("0"), ge=0, max_digits=24, decimal_places=8)
    monthly_limit: Decimal = Field(default=Decimal("0"), ge=0, max_digits=24, decimal_places=8)

    @model_validator(mode="after")
    def monthly_not_below_daily(self) -> BudgetConfig:
        if self.monthly_limit and self.monthly_limit < self.daily_limit:
            raise ValueError("monthly budget cannot be lower than daily budget")
        return self


class MediaConfig(StrictModel):
    retention_days: int = Field(default=7, ge=1, le=7)
    asr_temp_hours: int = Field(default=24, ge=1, le=168)
    keep_images: bool = True
    keep_text: bool = True
    protect_pending: bool = True
    disk_warn_percent: int = Field(default=80, ge=1, le=99)
    disk_pause_percent: int = Field(default=90, ge=2, le=100)
    disk_critical_percent: int = Field(default=95, ge=3, le=100)
    disk_warn_gib: int = Field(default=10, ge=1)
    disk_pause_gib: int = Field(default=5, ge=1)
    disk_critical_gib: int = Field(default=2, ge=1)

    @model_validator(mode="after")
    def ordered_disk_thresholds(self) -> MediaConfig:
        if not (self.disk_warn_percent < self.disk_pause_percent < self.disk_critical_percent):
            raise ValueError("disk percent thresholds must be strictly increasing")
        if not (self.disk_warn_gib > self.disk_pause_gib > self.disk_critical_gib):
            raise ValueError("disk free-space thresholds must be strictly decreasing")
        return self


class BackupConfig(StrictModel):
    daily_keep: int = Field(default=7, ge=1, le=365)
    weekly_keep: int = Field(default=4, ge=1, le=53)
    include_av: bool = False
    rpo_hours_target: int = Field(default=24, ge=1, le=168)
    rto_hours_target: int = Field(default=2, ge=1, le=72)


class LoggingConfig(StrictModel):
    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    format: Literal["json"] = "json"
    log_payloads: Literal[False] = False
    retention_days: int = Field(default=30, ge=1, le=365)


class ContractPaths(StrictModel):
    queues: str
    schedules: str
    workflows: str
    models: str
    tools: str


class DefaultsDocument(StrictModel):
    version: Literal["1.0"]
    status: Literal["accepted_for_m003"] = "accepted_for_m003"
    runtime: RuntimeConfig
    access: AccessConfig
    budget: BudgetConfig
    media: MediaConfig
    backup: BackupConfig
    logging: LoggingConfig
    contracts: ContractPaths


class QueueDefinition(StrictModel):
    concurrency: int = Field(ge=1, le=32)
    priority: int = Field(ge=0, le=100)


class ExecutorConfig(StrictModel):
    name: Literal["procrastinate"]
    version: Literal["3.12.0"]
    queue_schema: Literal["procrastinate"] = Field(alias="schema")
    production_gates: tuple[str, ...]


class QueueLimits(StrictModel):
    recordings: int = Field(ge=1, le=8)
    asr_per_session: int = Field(ge=1, le=8)
    timeline_per_session: int = Field(ge=1, le=4)
    paid_provider_concurrency: str
    heartbeat_seconds: int = Field(ge=1, le=60)
    lease_timeout_seconds: int = Field(ge=10, le=300)
    waiting_resume_seconds: int = Field(ge=1, le=3600)
    dispatch_reconcile_seconds: int = Field(ge=1, le=600)
    outbox_poll_seconds: int = Field(ge=1, le=60)
    retry_max_attempts: int = Field(ge=0, le=10)
    retry_delays_seconds: tuple[int, ...]
    retry_jitter_percent: int = Field(ge=0, le=100)
    provider_retry_after_honored: bool
    fairness: str


class QueueDocument(StrictModel):
    version: Literal["1.0"]
    status: Literal["accepted_with_production_gates"]
    executor: ExecutorConfig
    queues: dict[str, QueueDefinition]
    limits: QueueLimits


class BusinessOverlay(StrictModel):
    """Only explicitly hot-reloadable business settings can appear here."""

    daily_limit: Decimal | None = Field(default=None, ge=0, max_digits=24, decimal_places=8)
    monthly_limit: Decimal | None = Field(default=None, ge=0, max_digits=24, decimal_places=8)
    budget_currency: str | None = Field(default=None, pattern=r"^[A-Z]{3}$")
    media_retention_days: int | None = Field(default=None, ge=1, le=7)
    media_asr_temp_hours: int | None = Field(default=None, ge=1, le=168)


class ASRNextLive(StrictModel):
    creator_id: UUID
    creator_name: str = Field(min_length=1)
    account_id: UUID
    platform: Literal["douyin", "bilibili"]
    room_id: str = Field(pattern=r"^[0-9]+$")
    armed_after: datetime
    limit_cny: Decimal = Field(gt=0, max_digits=24, decimal_places=8)

    @model_validator(mode="after")
    def aware_time(self) -> ASRNextLive:
        if self.armed_after.tzinfo is None or self.armed_after.utcoffset() is None:
            raise ValueError("下一场授权必须使用带时区时间")
        return self


class FlashPilotPricing(StrictModel):
    # Optional only after the management-center configuration has been imported.
    price_version: str | None = Field(default=None, min_length=1)
    input_per_million: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=8)
    output_per_million: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=8)

    @model_validator(mode="after")
    def complete_legacy_pricing(self) -> FlashPilotPricing:
        pricing = (self.price_version, self.input_per_million, self.output_per_million)
        if any(pricing) and not all(pricing):
            raise ValueError("Flash 首次导入价格必须完整配置")
        return self


class CorrectionPilot(FlashPilotPricing):
    session_id: UUID | Literal["next_live", "account"]
    limit_cny: Decimal = Field(gt=0, max_digits=24, decimal_places=8)
    max_calls: int = Field(ge=1, le=1000)

    @model_validator(mode="before")
    @classmethod
    def read_legacy_deployment(cls, value: object) -> object:
        # 已安装实例的环境快照可能仍携带退役字段，不能让其控制新任务。
        if isinstance(value, dict) and "auto_apply" in value:
            return {key: item for key, item in value.items() if key != "auto_apply"}
        return value


class ReadingLayoutPilot(FlashPilotPricing):
    session_id: UUID | Literal["next_live", "account"]
    limit_cny: Decimal = Field(gt=0, max_digits=24, decimal_places=8)
    max_calls: int = Field(ge=1, le=1000)


class AnalysisPilot(StrictModel):
    session_id: UUID | Literal["account"]
    limit_cny: Decimal = Field(gt=0, max_digits=24, decimal_places=8)
    max_calls: int = Field(ge=1, le=1000)


class DeploymentSettings(StrictModel):
    role: Role
    config_dir: Path
    database_host: str
    database_port: int = Field(ge=1, le=65535)
    database_name: str
    database_user: str
    database_password_file: Path
    collector_db_password_file: Path | None = None
    session_key_file: Path | None = None
    provider_key_file: Path | None = None
    platform_key_file: Path | None = None
    password_hash_file: Path | None = None
    media_dir: Path
    model_dir: Path
    export_dir: Path
    backup_dir: Path
    heartbeat_file: Path
    asr_api_key_file: Path | None = None
    asr_sessions: tuple[UUID, ...] = ()
    asr_next_live: ASRNextLive | None = None
    asr_accounts: bool = False
    asr_rate_per_hour: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=8)
    asr_price_version: str | None = None
    asr_preprocessing: Literal["pcm16-v1", "gain-v1"] = "pcm16-v1"
    pro_authorized: bool = False
    analysis_pilot: AnalysisPilot | None = None
    correction_pilot: CorrectionPilot | None = None
    reading_layout_pilot: ReadingLayoutPilot | None = None

    @model_validator(mode="after")
    def role_key_boundaries(self) -> DeploymentSettings:
        if self.role is not Role.WORKER and (
            self.asr_api_key_file
            or self.asr_sessions
            or self.asr_next_live
            or self.asr_accounts
            or self.asr_rate_per_hour
            or self.asr_price_version
            or self.asr_preprocessing != "pcm16-v1"
            or self.pro_authorized
            or self.correction_pilot is not None
            or self.reading_layout_pilot is not None
        ):
            raise ValueError("ASR 授权配置仅属于 Worker")
        if self.analysis_pilot and (
            self.role is not Role.WORKER
            or (self.analysis_pilot.session_id == "account") != self.asr_accounts
            or (not self.asr_accounts and self.asr_sessions != (self.analysis_pilot.session_id,))
            or not (self.correction_pilot or self.reading_layout_pilot)
        ):
            raise ValueError("主题和报告需要独立额度及同范围文字路由")
        if self.asr_accounts and (self.asr_sessions or self.asr_next_live):
            raise ValueError("长期处理与单场授权不可混用")
        for stage in (self.correction_pilot, self.reading_layout_pilot):
            if self.asr_accounts != bool(stage and stage.session_id == "account"):
                raise ValueError("长期处理必须单独配置账号校对与分段路由")
        if self.asr_next_live is None and any(
            p and p.session_id == "next_live"
            for p in (self.correction_pilot, self.reading_layout_pilot)
        ):
            raise ValueError("跟随下一场的文字处理必须配置同一场 ASR 授权")
        if self.asr_sessions and self.asr_next_live:
            raise ValueError("指定场次和下一场试用授权不可同时使用")
        if self.asr_api_key_file and self.asr_api_key_file.name in {
            value.name for value in (self.database_password_file, self.provider_key_file) if value
        }:
            raise ValueError("ASR 接口凭据必须使用独立 secret 文件")
        expected: dict[Role, set[str]] = {
            Role.API: {"session_key_file", "provider_key_file"},
            Role.COLLECTOR: {"platform_key_file", "collector_db_password_file"},
            Role.WORKER: {"provider_key_file"},
            Role.SCHEDULER: set(),
            Role.MIGRATE: set(),
            Role.RECOVER: set(),
            Role.HEALTHCHECK: set(),
        }
        present = {
            name
            for name in (
                "session_key_file",
                "provider_key_file",
                "platform_key_file",
                "collector_db_password_file",
            )
            if getattr(self, name) is not None
        }
        if present != expected[self.role]:
            raise ValueError(
                f"secret key boundary mismatch for {self.role}: "
                f"expected {sorted(expected[self.role])}, got {sorted(present)}"
            )
        return self


class EffectiveSettings(StrictModel):
    defaults: DefaultsDocument
    deployment: DeploymentSettings
    queues: QueueDocument
    policy_hash: str

    @property
    def runtime(self) -> RuntimeConfig:
        return self.defaults.runtime

    @property
    def access(self) -> AccessConfig:
        return self.defaults.access

    @property
    def budget(self) -> BudgetConfig:
        return self.defaults.budget

    def public_policy_document(self) -> dict[str, Any]:
        payload = self.defaults.model_dump(mode="json")
        value: object = json.loads(json.dumps(payload, sort_keys=True))
        if not isinstance(value, dict):
            raise TypeError("public configuration policy is not an object")
        return value


__all__ = [
    "AccessConfig",
    "BackupConfig",
    "BudgetConfig",
    "BusinessOverlay",
    "ContractPaths",
    "DefaultsDocument",
    "DeploymentSettings",
    "EffectiveSettings",
    "LoggingConfig",
    "MediaConfig",
    "QueueDefinition",
    "QueueDocument",
    "Role",
    "RuntimeConfig",
]
