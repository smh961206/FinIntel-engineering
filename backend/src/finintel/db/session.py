"""Async PostgreSQL engine and session lifecycle without implicit DDL."""

from __future__ import annotations

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field

from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from finintel.heartbeat import count_reservation_read


def _observe_usage(
    conn: object,
    cursor: object,
    statement: str,
    parameters: object,
    context: object,
    executemany: bool,
) -> None:
    if "usage_reservations" in statement and statement.startswith(("SELECT", "WITH")):
        count_reservation_read()


@dataclass(frozen=True, slots=True)
class DatabaseSettings:
    """Validated runtime database settings.

    `dsn` may contain a password and is intentionally excluded from repr.
    """

    dsn: str = field(repr=False)
    pool_size: int = 5
    max_overflow: int = 5
    pool_timeout_seconds: float = 5.0
    pool_recycle_seconds: int = 1800
    statement_timeout_ms: int = 15_000

    def __post_init__(self) -> None:
        if not self.dsn.startswith("postgresql+psycopg://"):
            raise ValueError("database DSN must use postgresql+psycopg")
        if self.pool_size <= 0 or self.max_overflow < 0:
            raise ValueError("database pool sizes must be non-negative")
        if self.pool_timeout_seconds <= 0 or self.pool_recycle_seconds <= 0:
            raise ValueError("database pool timeouts must be positive")
        if self.statement_timeout_ms <= 0:
            raise ValueError("statement_timeout_ms must be positive")

    @classmethod
    def from_environment(cls, variable: str = "FININTEL_DATABASE_URL") -> DatabaseSettings:
        """Load only a DSN from the environment; schema is set by migrations."""
        dsn = os.environ.get(variable)
        if dsn is None or not dsn.strip():
            raise RuntimeError(f"{variable} is required")
        return cls(dsn=dsn)


class Database:
    """Own one async engine and its short-lived session factory."""

    def __init__(self, settings: DatabaseSettings) -> None:
        self.settings = settings
        self.engine: AsyncEngine = create_async_engine(
            settings.dsn,
            pool_pre_ping=True,
            hide_parameters=True,
            pool_size=settings.pool_size,
            max_overflow=settings.max_overflow,
            pool_timeout=settings.pool_timeout_seconds,
            pool_recycle=settings.pool_recycle_seconds,
            connect_args={
                "options": (
                    f"-c statement_timeout={settings.statement_timeout_ms} "
                    "-c search_path=finintel,public"
                )
            },
        )
        event.listen(self.engine.sync_engine, "before_cursor_execute", _observe_usage)
        self.session_factory = async_sessionmaker(
            self.engine,
            class_=AsyncSession,
            expire_on_commit=False,
            autoflush=False,
        )

    @asynccontextmanager
    async def session(self) -> AsyncIterator[AsyncSession]:
        """Yield a session and always close it; commit belongs to UnitOfWork."""
        session = self.session_factory()
        try:
            yield session
        finally:
            await session.close()

    async def ping(self) -> None:
        async with self.session() as session:
            await session.execute(text("SELECT 1"))

    async def dispose(self) -> None:
        await self.engine.dispose()


__all__ = ["Database", "DatabaseSettings"]
