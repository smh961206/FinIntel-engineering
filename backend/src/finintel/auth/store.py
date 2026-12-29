"""Session and login-throttle persistence ports."""

from __future__ import annotations

import uuid
from dataclasses import replace
from datetime import datetime, timedelta
from typing import Protocol

from sqlalchemy import select

from finintel.auth.models import SessionRecord
from finintel.db.models import LocalSession, LoginThrottle
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.heartbeat import measure_activity


class SessionStore(Protocol):
    async def create(self, record: SessionRecord) -> None: ...

    async def get_by_token_hash(self, token_hash: bytes) -> SessionRecord | None: ...

    async def touch(
        self,
        session_id: uuid.UUID,
        *,
        csrf_hash: bytes,
        seen_at: datetime,
        idle_expires_at: datetime,
    ) -> None: ...

    async def replace(self, old_id: uuid.UUID, record: SessionRecord) -> None: ...

    async def revoke(self, session_id: uuid.UUID, revoked_at: datetime) -> None: ...

    async def login_blocked_until(self) -> datetime | None: ...

    async def record_login_failure(
        self,
        *,
        now: datetime,
        window: timedelta,
        max_failures: int,
        block_for: timedelta,
    ) -> datetime | None: ...

    async def reset_login_failures(self) -> None: ...


def _record(row: LocalSession) -> SessionRecord:
    return SessionRecord(
        id=row.id,
        token_key_id=row.token_key_id,
        token_hash=row.token_hash,
        csrf_hash=row.csrf_hash,
        authenticated=row.authenticated,
        password_authenticated=row.password_authenticated,
        created_at=row.created_at,
        last_seen_at=row.last_seen_at,
        idle_expires_at=row.idle_expires_at,
        absolute_expires_at=row.absolute_expires_at,
        revoked_at=row.revoked_at,
        replaced_by_id=row.replaced_by_id,
    )


class SqlSessionStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    async def create(self, record: SessionRecord) -> None:
        async with UnitOfWork(self._database.session_factory) as uow:
            uow.session.add(
                LocalSession(
                    id=record.id,
                    token_key_id=record.token_key_id,
                    token_hash=record.token_hash,
                    csrf_hash=record.csrf_hash,
                    authenticated=record.authenticated,
                    password_authenticated=record.password_authenticated,
                    created_at=record.created_at,
                    last_seen_at=record.last_seen_at,
                    idle_expires_at=record.idle_expires_at,
                    absolute_expires_at=record.absolute_expires_at,
                )
            )
            await uow.commit()

    async def get_by_token_hash(self, token_hash: bytes) -> SessionRecord | None:
        async with self._database.session() as session:
            with measure_activity("auth.connection"):
                await session.connection()
            row = await session.scalar(
                select(LocalSession).where(LocalSession.token_hash == token_hash)
            )
            return None if row is None else _record(row)

    async def touch(
        self,
        session_id: uuid.UUID,
        *,
        csrf_hash: bytes,
        seen_at: datetime,
        idle_expires_at: datetime,
    ) -> None:
        async with UnitOfWork(self._database.session_factory) as uow:
            row = await uow.session.get(LocalSession, session_id, with_for_update=True)
            if row is None or row.revoked_at is not None:
                raise RuntimeError("session disappeared during touch")
            row.csrf_hash = csrf_hash
            row.last_seen_at = seen_at
            row.idle_expires_at = idle_expires_at
            await uow.commit()

    async def replace(self, old_id: uuid.UUID, record: SessionRecord) -> None:
        async with UnitOfWork(self._database.session_factory) as uow:
            old = await uow.session.get(LocalSession, old_id, with_for_update=True)
            if old is None or old.revoked_at is not None:
                raise RuntimeError("pre-auth session disappeared during rotation")
            uow.session.add(
                LocalSession(
                    id=record.id,
                    token_key_id=record.token_key_id,
                    token_hash=record.token_hash,
                    csrf_hash=record.csrf_hash,
                    authenticated=record.authenticated,
                    password_authenticated=record.password_authenticated,
                    created_at=record.created_at,
                    last_seen_at=record.last_seen_at,
                    idle_expires_at=record.idle_expires_at,
                    absolute_expires_at=record.absolute_expires_at,
                )
            )
            await uow.session.flush()
            old.revoked_at = record.created_at
            old.replaced_by_id = record.id
            await uow.commit()

    async def revoke(self, session_id: uuid.UUID, revoked_at: datetime) -> None:
        async with UnitOfWork(self._database.session_factory) as uow:
            row = await uow.session.get(LocalSession, session_id, with_for_update=True)
            if row is not None and row.revoked_at is None:
                row.revoked_at = revoked_at
            await uow.commit()

    async def login_blocked_until(self) -> datetime | None:
        async with self._database.session() as session:
            row = await session.get(LoginThrottle, "local")
            return None if row is None else row.blocked_until

    async def record_login_failure(
        self,
        *,
        now: datetime,
        window: timedelta,
        max_failures: int,
        block_for: timedelta,
    ) -> datetime | None:
        async with UnitOfWork(self._database.session_factory) as uow:
            row = await uow.session.get(LoginThrottle, "local", with_for_update=True)
            if row is None:
                row = LoginThrottle(
                    scope="local",
                    failure_count=0,
                    window_started_at=now,
                    updated_at=now,
                )
                uow.session.add(row)
            if row.window_started_at is None or now - row.window_started_at > window:
                row.window_started_at = now
                row.failure_count = 0
                row.blocked_until = None
            row.failure_count += 1
            row.updated_at = now
            if row.failure_count >= max_failures:
                row.blocked_until = now + block_for
            blocked = row.blocked_until
            await uow.commit()
            return blocked

    async def reset_login_failures(self) -> None:
        async with UnitOfWork(self._database.session_factory) as uow:
            row = await uow.session.get(LoginThrottle, "local", with_for_update=True)
            if row is not None:
                row.failure_count = 0
                row.window_started_at = None
                row.blocked_until = None
            await uow.commit()


class MemorySessionStore:
    """Deterministic test store; never used by production entrypoints."""

    def __init__(self) -> None:
        self.sessions: dict[uuid.UUID, SessionRecord] = {}
        self.failure_count = 0
        self.window_started_at: datetime | None = None
        self.blocked_until: datetime | None = None

    async def create(self, record: SessionRecord) -> None:
        self.sessions[record.id] = record

    async def get_by_token_hash(self, token_hash: bytes) -> SessionRecord | None:
        return next(
            (row for row in self.sessions.values() if row.token_hash == token_hash),
            None,
        )

    async def touch(
        self,
        session_id: uuid.UUID,
        *,
        csrf_hash: bytes,
        seen_at: datetime,
        idle_expires_at: datetime,
    ) -> None:
        row = self.sessions[session_id]
        self.sessions[session_id] = replace(
            row,
            csrf_hash=csrf_hash,
            last_seen_at=seen_at,
            idle_expires_at=idle_expires_at,
        )

    async def replace(self, old_id: uuid.UUID, record: SessionRecord) -> None:
        old = self.sessions[old_id]
        self.sessions[record.id] = record
        self.sessions[old_id] = replace(
            old,
            revoked_at=record.created_at,
            replaced_by_id=record.id,
        )

    async def revoke(self, session_id: uuid.UUID, revoked_at: datetime) -> None:
        row = self.sessions.get(session_id)
        if row is not None and row.revoked_at is None:
            self.sessions[session_id] = replace(row, revoked_at=revoked_at)

    async def login_blocked_until(self) -> datetime | None:
        return self.blocked_until

    async def record_login_failure(
        self,
        *,
        now: datetime,
        window: timedelta,
        max_failures: int,
        block_for: timedelta,
    ) -> datetime | None:
        if self.window_started_at is None or now - self.window_started_at > window:
            self.window_started_at = now
            self.failure_count = 0
            self.blocked_until = None
        self.failure_count += 1
        if self.failure_count >= max_failures:
            self.blocked_until = now + block_for
        return self.blocked_until

    async def reset_login_failures(self) -> None:
        self.failure_count = 0
        self.window_started_at = None
        self.blocked_until = None


__all__ = ["MemorySessionStore", "SessionStore", "SqlSessionStore"]
