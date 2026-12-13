"""Small typed repository primitives for aggregate-oriented services."""

from __future__ import annotations

import uuid

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.base import Base


class Repository[ModelT: Base]:
    """Repository owning no transaction and performing no implicit commit."""

    def __init__(self, session: AsyncSession, model: type[ModelT]) -> None:
        self.session = session
        self.model = model

    async def get(self, object_id: uuid.UUID) -> ModelT | None:
        return await self.session.get(self.model, object_id)

    def select(self) -> Select[tuple[ModelT]]:
        return select(self.model)

    def add(self, instance: ModelT) -> ModelT:
        self.session.add(instance)
        return instance

    async def delete(self, instance: ModelT) -> None:
        await self.session.delete(instance)


__all__ = ["Repository"]
