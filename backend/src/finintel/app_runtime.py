"""Application lifecycle composition for API and background service roles."""

from __future__ import annotations

from dataclasses import dataclass
from urllib.parse import quote

from sqlalchemy import text

from finintel.auth.password import Argon2PasswordVerifier
from finintel.auth.platform_credentials import PlatformCredentialStore
from finintel.auth.platform_sessions import IdentityAdapter, PlatformSessions, installation_id
from finintel.auth.service import SessionService
from finintel.auth.store import SqlSessionStore
from finintel.config.loader import (
    ConfigRow,
    load_database_config_rows,
    load_effective_settings,
)
from finintel.config.models import EffectiveSettings, Role
from finintel.db.session import Database, DatabaseSettings
from finintel.secret_store.crypto import CredentialCipher
from finintel.secret_store.files import read_private_text
from finintel.secret_store.keys import KeyRing
from finintel.secret_store.runtime import normalize_runtime_secrets

CURRENT_MIGRATION_REVISION = "m109_0001"
EXPECTED_BUSINESS_TABLES = 84


def database_url(settings: EffectiveSettings, password: str, *, collector: bool = False) -> str:
    deployment = settings.deployment
    user = "finintel_collector" if collector else deployment.database_user
    return (
        "postgresql+psycopg://"
        f"{quote(user, safe='')}:{quote(password, safe='')}"
        f"@{deployment.database_host}:{deployment.database_port}"
        f"/{quote(deployment.database_name, safe='')}"
    )


def queue_database_url(settings: EffectiveSettings) -> str:
    """Build the sync Procrastinate URL without exposing the DB password."""
    password = read_private_text(settings.deployment.database_password_file)
    return database_url(settings, password).replace(
        "postgresql+psycopg://",
        "postgresql://",
        1,
    )


def _database(settings: EffectiveSettings) -> Database:
    password = read_private_text(settings.deployment.database_password_file)
    pool_size = 5
    if settings.deployment.role == Role.WORKER:
        # 主 Worker 同时承担任务执行、恢复与多条维护扫描，3+3 会在恢复洪峰时耗尽。
        pool_size, max_overflow = 8, 8
    elif settings.deployment.role in {Role.COLLECTOR, Role.SCHEDULER}:
        pool_size = 3
        max_overflow = 3
    else:
        pool_size = 5
        max_overflow = 3
    if settings.deployment.role in {Role.RECOVER, Role.MIGRATE, Role.HEALTHCHECK}:
        pool_size = 1
        max_overflow = 0
    return Database(
        DatabaseSettings(
            dsn=database_url(settings, password),
            pool_size=pool_size,
            max_overflow=max_overflow,
        )
    )


@dataclass(slots=True)
class RuntimeContext:
    settings: EffectiveSettings
    database: Database
    session_service: SessionService | None = None
    provider_cipher: CredentialCipher | None = None
    platform_cipher: CredentialCipher | None = None
    secret_metadata: dict[str, object] | None = None
    credential_database: Database | None = None

    @classmethod
    async def build(cls, role: Role) -> RuntimeContext:
        initial = normalize_runtime_secrets(load_effective_settings(role=role))
        database = _database(initial)
        business_rows: tuple[ConfigRow, ...] = ()
        if role is not Role.MIGRATE:
            business_rows = await load_database_config_rows(database)
        settings = normalize_runtime_secrets(
            load_effective_settings(role=role, database_rows=business_rows)
        )

        session_service: SessionService | None = None
        provider_cipher: CredentialCipher | None = None
        platform_cipher: CredentialCipher | None = None
        secret_metadata: dict[str, object] = {}
        credential_database: Database | None = None
        deployment = settings.deployment

        if role is Role.API:
            if deployment.session_key_file is None or deployment.provider_key_file is None:
                raise ValueError("API key files are missing")
            if settings.access.password_required and deployment.password_hash_file is None:
                raise ValueError("password mode requires FININTEL_PASSWORD_HASH_FILE")
            session_ring = KeyRing.from_file(deployment.session_key_file)
            provider_ring = KeyRing.from_file(deployment.provider_key_file)
            password_verifier = (
                None
                if not settings.access.password_required or deployment.password_hash_file is None
                else Argon2PasswordVerifier.from_file(deployment.password_hash_file)
            )
            session_service = SessionService(
                settings=settings,
                store=SqlSessionStore(database),
                keyring=session_ring,
                password_verifier=password_verifier,
            )
            provider_cipher = CredentialCipher(provider_ring)
            secret_metadata["session"] = session_ring.public_metadata()
            secret_metadata["provider"] = provider_ring.public_metadata()
        elif role is Role.COLLECTOR:
            if deployment.platform_key_file is None:
                raise ValueError("collector platform key file is missing")
            if deployment.collector_db_password_file is None:
                raise ValueError("缺少 Collector 专用数据库凭据")
            password = read_private_text(deployment.collector_db_password_file)
            credential_database = Database(
                DatabaseSettings(
                    dsn=database_url(settings, password, collector=True),
                    pool_size=1,
                    max_overflow=1,
                )
            )
            platform_ring = KeyRing.from_file(deployment.platform_key_file)
            platform_cipher = CredentialCipher(platform_ring)
            secret_metadata["platform"] = platform_ring.public_metadata()
        elif role is Role.WORKER:
            if deployment.provider_key_file is None:
                raise ValueError("worker provider key file is missing")
            provider_ring = KeyRing.from_file(deployment.provider_key_file)
            provider_cipher = CredentialCipher(provider_ring)
            secret_metadata["provider"] = provider_ring.public_metadata()

        return cls(
            settings=settings,
            database=database,
            session_service=session_service,
            provider_cipher=provider_cipher,
            platform_cipher=platform_cipher,
            secret_metadata=secret_metadata,
            credential_database=credential_database,
        )

    def platform_credentials(self, installation_id: str) -> PlatformCredentialStore:
        if self.credential_database is None or self.platform_cipher is None:
            raise RuntimeError("当前角色无平台凭证通道")
        return PlatformCredentialStore(
            self.credential_database, self.platform_cipher, installation_id
        )

    async def platform_sessions(
        self,
        adapter: IdentityAdapter,
        *,
        douyin_direct: bool = False,
        bilibili_direct: bool = False,
    ) -> PlatformSessions:
        if self.credential_database is None:
            raise RuntimeError("当前角色无平台凭证通道")
        store = self.platform_credentials(await installation_id(self.database))
        return PlatformSessions(
            store, adapter, douyin_direct=douyin_direct, bilibili_direct=bilibili_direct
        )

    async def close(self) -> None:
        if self.credential_database is not None:
            await self.credential_database.dispose()
        await self.database.dispose()

    async def schema_revision(self) -> str | None:
        async with self.database.session() as session:
            value = await session.scalar(text("SELECT version_num FROM finintel.alembic_version"))
            return None if value is None else str(value)

    async def business_table_count(self) -> int:
        async with self.database.session() as session:
            value = await session.scalar(
                text(
                    """
                    SELECT count(*)
                    FROM pg_class AS c
                    JOIN pg_namespace AS n ON n.oid = c.relnamespace
                    WHERE n.nspname = 'finintel'
                      AND c.relkind = 'r'
                      AND c.relname <> 'alembic_version'
                    """
                )
            )
            return int(value or 0)

    def require_session_service(self) -> SessionService:
        if self.session_service is None:
            raise RuntimeError("session service is unavailable for this role")
        return self.session_service

    @property
    def mode_summary(self) -> dict[str, bool | str]:
        return {
            "mode": self.settings.runtime.mode,
            "capture_enabled": self.settings.runtime.capture_enabled,
            "paid_calls_enabled": self.settings.runtime.paid_calls_enabled,
            "remote_enabled": self.settings.access.remote_enabled,
            "business_runtime": "not_implemented",
        }


def validate_runtime_environment(role: Role) -> RuntimeContext | None:
    """Synchronous validation helper for build-time/startup fail-closed tests."""
    initial = load_effective_settings(role=role)
    deployment = initial.deployment
    if deployment.database_password_file is None:
        raise ValueError("database password file is required")
    for path in (
        deployment.database_password_file,
        deployment.session_key_file,
        deployment.provider_key_file,
        deployment.platform_key_file,
        deployment.password_hash_file,
    ):
        if path is not None:
            read_private_text(path)
    return None


__all__ = [
    "CURRENT_MIGRATION_REVISION",
    "EXPECTED_BUSINESS_TABLES",
    "RuntimeContext",
    "database_url",
    "queue_database_url",
    "validate_runtime_environment",
]
