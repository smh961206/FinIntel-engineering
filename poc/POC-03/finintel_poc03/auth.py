from __future__ import annotations

import base64
import json
import os
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, ClassVar

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import Field, field_validator

from .models import AuthState, Platform, QrState, StrictModel


def _now() -> datetime:
    return datetime.now(UTC)


@dataclass(frozen=True)
class AuthTransition:
    from_state: AuthState
    to_state: AuthState
    reason: str
    occurred_at: datetime


class AuthStateMachine:
    _allowed: ClassVar[dict[AuthState, set[AuthState]]] = {
        AuthState.UNCONFIGURED: {AuthState.AUTHORIZING},
        AuthState.AUTHORIZING: {
            AuthState.VALID,
            AuthState.EXPIRED,
            AuthState.ERROR,
            AuthState.REVOKED,
        },
        AuthState.VALID: {AuthState.EXPIRED, AuthState.ERROR, AuthState.REVOKED},
        AuthState.EXPIRED: {AuthState.AUTHORIZING, AuthState.REVOKED},
        AuthState.ERROR: {AuthState.AUTHORIZING, AuthState.REVOKED},
        AuthState.REVOKED: {AuthState.AUTHORIZING},
    }

    def __init__(self, platform: Platform) -> None:
        self.platform = platform
        self.state = AuthState.UNCONFIGURED
        self.qr_state: QrState | None = None
        self.transitions: list[AuthTransition] = []

    def transition(self, target: AuthState, reason: str) -> AuthTransition:
        if target not in self._allowed[self.state]:
            raise ValueError(f"invalid auth transition {self.state} -> {target}")
        transition = AuthTransition(self.state, target, reason, _now())
        self.state = target
        self.transitions.append(transition)
        if target != AuthState.AUTHORIZING:
            self.qr_state = None
        return transition

    def start_authorization(self, qr_state: QrState = QrState.WAITING) -> AuthTransition:
        transition = self.transition(AuthState.AUTHORIZING, "QR_AUTHORIZATION_STARTED")
        self.qr_state = qr_state
        return transition

    def update_qr(self, qr_state: QrState, reason: str) -> AuthTransition:
        if self.state != AuthState.AUTHORIZING:
            raise ValueError("QR state is only mutable while AUTHORIZING")
        if qr_state in {QrState.EXPIRED, QrState.CANCELLED}:
            self.qr_state = qr_state
            return self.transition(AuthState.EXPIRED, reason)
        self.qr_state = qr_state
        return AuthTransition(AuthState.AUTHORIZING, AuthState.AUTHORIZING, reason, _now())

    def confirm(self) -> AuthTransition:
        if self.qr_state != QrState.CONFIRMED:
            raise ValueError("authorization cannot be confirmed before QR_CONFIRMED")
        return self.transition(AuthState.VALID, "AUTH_VALIDATED")

    def expire(self) -> AuthTransition:
        return self.transition(AuthState.EXPIRED, "AUTH_EXPIRED")

    def fail(self) -> AuthTransition:
        return self.transition(AuthState.ERROR, "AUTH_ERROR")

    def revoke(self) -> AuthTransition:
        return self.transition(AuthState.REVOKED, "USER_REVOKED")


class StorageStateEnvelope(StrictModel):
    format_version: int = 1
    platform: Platform
    credential_id: str
    key_id: str
    nonce_b64: str
    ciphertext_b64: str

    @field_validator("nonce_b64")
    @classmethod
    def require_96_bit_nonce(cls, value: str) -> str:
        if len(base64.b64decode(value)) != 12:
            raise ValueError("AES-GCM nonce must be 96 bits")
        return value


class EncryptedStorageStateStore:
    def __init__(
        self,
        root: Path,
        platform: Platform,
        credential_id: str,
        key_id: str,
        key: bytes,
    ) -> None:
        if len(key) != 32:
            raise ValueError("storage-state key must be 32 bytes")
        self.root = root
        self.platform = platform
        self.credential_id = credential_id
        self.key_id = key_id
        self._key = key
        self.path = root / f"{platform.value}-{credential_id}.state.enc"

    def _aad(self) -> bytes:
        return (
            f"format=1|platform={self.platform.value}|credential={self.credential_id}|"
            f"purpose=storage_state|key={self.key_id}"
        ).encode()

    def save(self, state: dict[str, Any]) -> StorageStateEnvelope:
        self.root.mkdir(parents=True, exist_ok=True, mode=0o700)
        nonce = os.urandom(12)
        plaintext = json.dumps(state, ensure_ascii=False, sort_keys=True).encode()
        ciphertext = AESGCM(self._key).encrypt(nonce, plaintext, self._aad())
        envelope = StorageStateEnvelope(
            platform=self.platform,
            credential_id=self.credential_id,
            key_id=self.key_id,
            nonce_b64=base64.b64encode(nonce).decode(),
            ciphertext_b64=base64.b64encode(ciphertext).decode(),
        )
        temporary = self.path.with_suffix(".tmp")
        descriptor = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
            json.dump(envelope.model_dump(mode="json"), handle, sort_keys=True)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary, self.path)
        os.chmod(self.path, 0o600)
        return envelope

    def load(self) -> dict[str, Any]:
        envelope = StorageStateEnvelope.model_validate_json(self.path.read_text(encoding="utf-8"))
        if (
            envelope.platform != self.platform
            or envelope.credential_id != self.credential_id
            or envelope.key_id != self.key_id
        ):
            raise ValueError("storage-state envelope does not match requested credential")
        nonce = base64.b64decode(envelope.nonce_b64)
        ciphertext = base64.b64decode(envelope.ciphertext_b64)
        plaintext = AESGCM(self._key).decrypt(nonce, ciphertext, self._aad())
        decoded = json.loads(plaintext)
        if not isinstance(decoded, dict):
            raise ValueError("storage state payload must be an object")
        return decoded

    def delete(self) -> None:
        self.path.unlink(missing_ok=True)


class EphemeralQrSession(StrictModel):
    session_id: str
    platform: Platform
    created_monotonic: float
    ttl_s: float = Field(default=300, gt=0)
    image_ref: str

    def expired(self, now_monotonic: float | None = None) -> bool:
        now = time.monotonic() if now_monotonic is None else now_monotonic
        return now >= self.created_monotonic + self.ttl_s
