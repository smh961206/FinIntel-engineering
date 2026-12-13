"""SQLAlchemy declarative base and shared PostgreSQL domain types."""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any

from sqlalchemy import BigInteger, DateTime, MetaData, Numeric, Text, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import DeclarativeBase, MappedColumn, mapped_column

NAMING_CONVENTION = {
    "ix": "ix_%(column_0_label)s",
    "uq": "%(table_name)s_%(column_0_N_name)s_key",
    "fk": "%(table_name)s_%(column_0_name)s_fkey",
    "pk": "%(table_name)s_pkey",
}


class Base(DeclarativeBase):
    """Shared metadata for the single local `finintel` schema."""

    metadata = MetaData(schema="finintel", naming_convention=NAMING_CONVENTION)


UUIDType = UUID(as_uuid=True)
UTCDateTime = DateTime(timezone=True)
Money24_8 = Numeric(24, 8, asdecimal=True)
Money24_12 = Numeric(24, 12, asdecimal=True)
FinancialQuantity = Numeric(38, 12, asdecimal=True)

JsonObject = dict[str, Any]
JsonArray = list[Any]
DecimalValue = Decimal
VectorValue = list[float]


def uuid_primary_key() -> MappedColumn[uuid.UUID]:
    """Create the standard UUID primary key with database-side generation."""
    return mapped_column(
        UUIDType,
        primary_key=True,
        server_default=text("gen_random_uuid()"),
    )


def created_at_column() -> MappedColumn[datetime]:
    """Create the standard authoritative UTC creation timestamp."""
    return mapped_column(
        UTCDateTime,
        nullable=False,
        server_default=text("now()"),
    )


def empty_json_object() -> MappedColumn[JsonObject]:
    return mapped_column(
        JSONB,
        nullable=False,
        server_default=text("'{}'::jsonb"),
        default=dict,
    )


def optional_datetime() -> MappedColumn[datetime | None]:
    return mapped_column(UTCDateTime)


def required_datetime() -> MappedColumn[datetime]:
    return mapped_column(UTCDateTime, nullable=False)


def bigint_column() -> MappedColumn[int]:
    return mapped_column(BigInteger, nullable=False)


def text_column() -> MappedColumn[str]:
    return mapped_column(Text, nullable=False)


__all__ = [
    "Annotated",
    "Base",
    "DecimalValue",
    "FinancialQuantity",
    "JsonArray",
    "JsonObject",
    "Money24_8",
    "Money24_12",
    "UTCDateTime",
    "UUIDType",
    "VectorValue",
    "bigint_column",
    "created_at_column",
    "empty_json_object",
    "optional_datetime",
    "required_datetime",
    "text_column",
    "uuid_primary_key",
]
