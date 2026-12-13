"""Persistent local session digests and login throttling."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from finintel.db.base import (
    Base,
    UTCDateTime,
    UUIDType,
    created_at_column,
    optional_datetime,
    required_datetime,
    uuid_primary_key,
)


class LocalSession(Base):
    __tablename__ = "local_sessions"
    __table_args__ = (
        CheckConstraint(
            "idle_expires_at <= absolute_expires_at",
            name="ck_local_session_time_order",
        ),
        Index(
            "ux_local_sessions_token_hash",
            "token_hash",
            unique=True,
        ),
        Index(
            "ix_local_sessions_active_expiry",
            "idle_expires_at",
            postgresql_where=text("revoked_at IS NULL"),
        ),
    )

    id: Mapped[uuid.UUID] = uuid_primary_key()
    token_key_id: Mapped[str] = mapped_column(Text, nullable=False)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    csrf_hash: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    authenticated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    password_authenticated: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    created_at: Mapped[datetime] = created_at_column()
    last_seen_at: Mapped[datetime] = required_datetime()
    idle_expires_at: Mapped[datetime] = required_datetime()
    absolute_expires_at: Mapped[datetime] = required_datetime()
    revoked_at: Mapped[datetime | None] = optional_datetime()
    replaced_by_id: Mapped[uuid.UUID | None] = mapped_column(
        UUIDType,
        ForeignKey("finintel.local_sessions.id"),
        nullable=True,
    )


class LoginThrottle(Base):
    __tablename__ = "login_throttle"
    __table_args__ = (
        CheckConstraint("scope = 'local'", name="ck_login_throttle_local_scope"),
        CheckConstraint("failure_count >= 0", name="ck_login_throttle_count"),
    )

    scope: Mapped[str] = mapped_column(Text, primary_key=True)
    failure_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default=text("0"))
    window_started_at: Mapped[datetime | None] = optional_datetime()
    blocked_until: Mapped[datetime | None] = optional_datetime()
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, nullable=False, server_default=text("now()")
    )


__all__ = ["LocalSession", "LoginThrottle"]
