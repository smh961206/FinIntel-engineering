"""Domain models and safe exception categories for local sessions."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class SessionRecord:
    id: uuid.UUID
    token_key_id: str
    token_hash: bytes
    csrf_hash: bytes
    authenticated: bool
    password_authenticated: bool
    created_at: datetime
    last_seen_at: datetime
    idle_expires_at: datetime
    absolute_expires_at: datetime
    revoked_at: datetime | None = None
    replaced_by_id: uuid.UUID | None = None


@dataclass(frozen=True, slots=True)
class SessionGrant:
    record: SessionRecord
    cookie_value: str
    csrf_token: str


class AuthenticationError(RuntimeError):
    """Credentials or session are invalid; details are intentionally generic."""


class SecurityViolation(RuntimeError):
    """Host, Origin or CSRF validation failed."""


class LoginRateLimited(RuntimeError):
    def __init__(self, retry_after_seconds: int) -> None:
        super().__init__("login temporarily blocked")
        self.retry_after_seconds = retry_after_seconds


__all__ = [
    "AuthenticationError",
    "LoginRateLimited",
    "SecurityViolation",
    "SessionGrant",
    "SessionRecord",
]
