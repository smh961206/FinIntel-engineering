"""Explicit transaction boundary for database use cases."""

from __future__ import annotations

from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finintel.db.base import Base
from finintel.db.repository import Repository


class UnitOfWork:
    """One short transaction, with repository construction and explicit rollback."""

    def __init__(self, session_factory: async_sessionmaker[AsyncSession]) -> None:
        self._session_factory = session_factory
        self._session: AsyncSession | None = None
        self._committed = False

    async def __aenter__(self) -> Self:
        session = self._session_factory()
        await session.begin()
        self._session = session
        self._committed = False
        return self

    async def __aexit__(
        self,
        exception_type: type[BaseException] | None,
        exception: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        session = self._require_session()
        try:
            if exception_type is not None or not self._committed:
                await session.rollback()
        finally:
            await session.close()
            self._session = None

    @property
    def session(self) -> AsyncSession:
        return self._require_session()

    def repository[ModelT: Base](self, model: type[ModelT]) -> Repository[ModelT]:
        return Repository(self.session, model)

    async def flush(self) -> None:
        await self.session.flush()

    async def commit(self) -> None:
        if self._committed:
            raise RuntimeError("unit of work is already committed")
        await self.session.commit()
        self._committed = True

    async def rollback(self) -> None:
        if self._committed:
            raise RuntimeError("committed unit of work cannot be rolled back")
        await self.session.rollback()
        self._committed = True

    def _require_session(self) -> AsyncSession:
        if self._session is None:
            raise RuntimeError("unit of work is not active")
        return self._session


__all__ = ["UnitOfWork"]
