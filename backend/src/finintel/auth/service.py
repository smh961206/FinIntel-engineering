"""High-entropy local sessions with digest-only persistence and session-bound CSRF."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta

from finintel.auth.models import (
    AuthenticationError,
    LoginRateLimited,
    SecurityViolation,
    SessionGrant,
    SessionRecord,
)
from finintel.auth.password import Argon2PasswordVerifier
from finintel.auth.store import SessionStore
from finintel.config.models import EffectiveSettings
from finintel.secret_store.keys import KeyRing


def _token_digest(token: str, key: bytes) -> bytes:
    return hmac.new(key, token.encode("ascii"), hashlib.sha256).digest()


def _csrf_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


class SessionService:
    def __init__(
        self,
        *,
        settings: EffectiveSettings,
        store: SessionStore,
        keyring: KeyRing,
        password_verifier: Argon2PasswordVerifier | None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._store = store
        self._keyring = keyring
        self._password_verifier = password_verifier
        self._clock = clock or (lambda: datetime.now(UTC))
        if settings.access.password_required and password_verifier is None:
            raise ValueError("password mode requires an Argon2id verifier")

    @property
    def password_required(self) -> bool:
        return self._settings.access.password_required

    def auth_request_digest(self, payload: bytes) -> str:
        key = self._keyring.key(self._keyring.active_key_id)
        return hmac.digest(key, b"finintel.platform-auth.v1\0" + payload, "sha256").hex()

    async def get_or_create(self, cookie_value: str | None) -> SessionGrant:
        now = self._clock()
        existing = await self._resolve_cookie(cookie_value)
        if existing is not None and self._is_active(existing, now):
            csrf_token = self._csrf_token(existing)
            idle_expires_at = min(
                now + timedelta(seconds=self._settings.access.session_idle_seconds),
                existing.absolute_expires_at,
            )
            await self._store.touch(
                existing.id,
                csrf_hash=_csrf_digest(csrf_token),
                seen_at=now,
                idle_expires_at=idle_expires_at,
            )
            updated = replace(
                existing,
                csrf_hash=_csrf_digest(csrf_token),
                last_seen_at=now,
                idle_expires_at=idle_expires_at,
            )
            return SessionGrant(
                record=updated,
                cookie_value=cookie_value or "",
                csrf_token=csrf_token,
            )

        if existing is not None:
            await self._store.revoke(existing.id, now)

        local_mode = not self.password_required
        record, raw_token = self._new_session(
            now=now,
            authenticated=local_mode,
            password_authenticated=False,
        )
        csrf_token = self._csrf_token(record)
        record = replace(record, csrf_hash=_csrf_digest(csrf_token))
        await self._store.create(record)
        return SessionGrant(
            record=record,
            cookie_value=raw_token,
            csrf_token=csrf_token,
        )

    async def login(
        self,
        cookie_value: str | None,
        csrf_token: str,
        password: str,
    ) -> SessionGrant:
        if not self.password_required:
            raise AuthenticationError("password login is not enabled")
        now = self._clock()
        current = await self._require_active_cookie(cookie_value, now)
        self.validate_csrf(current, csrf_token)
        blocked_until = await self._store.login_blocked_until()
        if blocked_until is not None and blocked_until > now:
            raise LoginRateLimited(max(1, int((blocked_until - now).total_seconds())))
        if self._password_verifier is None:
            raise AuthenticationError("password verifier unavailable")
        if not self._password_verifier.verify(password):
            blocked = await self._store.record_login_failure(
                now=now,
                window=timedelta(seconds=self._settings.access.login_window_seconds),
                max_failures=self._settings.access.login_max_failures,
                block_for=timedelta(seconds=self._settings.access.login_block_seconds),
            )
            if blocked is not None and blocked > now:
                raise LoginRateLimited(max(1, int((blocked - now).total_seconds())))
            raise AuthenticationError("invalid credentials")

        record, raw_token = self._new_session(
            now=now,
            authenticated=True,
            password_authenticated=True,
        )
        csrf_raw = self._csrf_token(record)
        record = replace(record, csrf_hash=_csrf_digest(csrf_raw))
        await self._store.replace(current.id, record)
        await self._store.reset_login_failures()
        return SessionGrant(record=record, cookie_value=raw_token, csrf_token=csrf_raw)

    async def logout(
        self,
        cookie_value: str | None,
        csrf_token: str,
    ) -> None:
        now = self._clock()
        current = await self._resolve_cookie(cookie_value)
        if current is None:
            raise AuthenticationError("session unavailable")
        self.validate_csrf(current, csrf_token)
        if current.revoked_at is None:
            await self._store.revoke(current.id, now)

    async def require_active(self, cookie_value: str | None) -> SessionRecord:
        return await self._require_active_cookie(cookie_value, self._clock())

    @staticmethod
    def validate_csrf(record: SessionRecord, csrf_token: str) -> None:
        if not csrf_token or not hmac.compare_digest(
            record.csrf_hash,
            _csrf_digest(csrf_token),
        ):
            raise SecurityViolation("CSRF validation failed")

    async def _require_active_cookie(
        self,
        cookie_value: str | None,
        now: datetime,
    ) -> SessionRecord:
        record = await self._resolve_cookie(cookie_value)
        if record is None or not self._is_active(record, now):
            raise AuthenticationError("session expired or invalid")
        return record

    def _session_digest(self, token: str, key: bytes) -> bytes:
        # 旧免密会话也可能标记过 password_authenticated，不能只检查该字段。
        if self.password_required:
            key = hmac.digest(key, b"finintel.session.password.v1", "sha256")
        return _token_digest(token, key)

    async def _resolve_cookie(self, cookie_value: str | None) -> SessionRecord | None:
        parsed = self._parse_cookie(cookie_value)
        if parsed is None:
            return None
        key_id, raw_token = parsed
        try:
            key = self._keyring.key(key_id)
        except KeyError:
            return None
        record = await self._store.get_by_token_hash(self._session_digest(raw_token, key))
        if record is None or record.token_key_id != key_id:
            return None
        return record

    def _new_session(
        self,
        *,
        now: datetime,
        authenticated: bool,
        password_authenticated: bool,
    ) -> tuple[SessionRecord, str]:
        key_id = self._keyring.active_key_id
        raw_token = secrets.token_urlsafe(32)
        token_hash = self._session_digest(raw_token, self._keyring.key(key_id))
        absolute_expires_at = now + timedelta(seconds=self._settings.access.session_max_seconds)
        idle_expires_at = min(
            now + timedelta(seconds=self._settings.access.session_idle_seconds),
            absolute_expires_at,
        )
        return (
            SessionRecord(
                id=uuid.uuid4(),
                token_key_id=key_id,
                token_hash=token_hash,
                csrf_hash=b"",
                authenticated=authenticated,
                password_authenticated=password_authenticated,
                created_at=now,
                last_seen_at=now,
                idle_expires_at=idle_expires_at,
                absolute_expires_at=absolute_expires_at,
            ),
            f"{key_id}.{raw_token}",
        )

    def _is_active(self, record: SessionRecord, now: datetime) -> bool:
        return (
            record.revoked_at is None
            and record.idle_expires_at > now
            and record.absolute_expires_at > now
        )

    def _csrf_token(self, record: SessionRecord) -> str:
        key = self._keyring.key(record.token_key_id)
        return hmac.digest(key, b"finintel.csrf.v1\0" + record.id.bytes, "sha256").hex()

    @staticmethod
    def _parse_cookie(cookie_value: str | None) -> tuple[str, str] | None:
        if cookie_value is None:
            return None
        key_id, separator, token = cookie_value.partition(".")
        if separator == "" or not key_id or not token:
            return None
        return key_id, token


__all__ = ["SessionService"]
