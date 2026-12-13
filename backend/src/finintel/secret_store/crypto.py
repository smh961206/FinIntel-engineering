"""AES-256-GCM envelopes with versioned keys and contextual AAD."""

from __future__ import annotations

import base64
import binascii
import json
import secrets
from dataclasses import dataclass

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from pydantic import BaseModel, ConfigDict, Field, field_validator

from finintel.secret_store.keys import KeyRing

FORMAT_VERSION = "finintel-aead-v1"


class CredentialDecryptionError(RuntimeError):
    """Authentication failed; never include plaintext or key material."""


class _Base64BytesModel(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    @field_validator("nonce", "ciphertext", mode="before", check_fields=False)
    @classmethod
    def decode_bytes(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            return base64.urlsafe_b64decode(value.encode("ascii"))
        except (ValueError, binascii.Error) as error:
            raise ValueError("invalid base64") from error


class EncryptedSecret(_Base64BytesModel):
    format_version: str = FORMAT_VERSION
    key_id: str
    nonce: bytes = Field(min_length=12, max_length=12, repr=False)
    ciphertext: bytes = Field(repr=False)

    def to_storage(self) -> bytes:
        payload = {
            "format_version": self.format_version,
            "key_id": self.key_id,
            "nonce": base64.urlsafe_b64encode(self.nonce).decode("ascii"),
            "ciphertext": base64.urlsafe_b64encode(self.ciphertext).decode("ascii"),
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()

    @classmethod
    def from_storage(cls, raw: bytes) -> EncryptedSecret:
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise CredentialDecryptionError("invalid encrypted envelope") from error
        try:
            return cls.model_validate(payload)
        except ValueError as error:
            raise CredentialDecryptionError("invalid encrypted envelope") from error


@dataclass(frozen=True, slots=True)
class AADContext:
    installation_id: str
    record_id: str
    purpose: str

    def encode(self, *, key_id: str, format_version: str = FORMAT_VERSION) -> bytes:
        payload = {
            "installation_id": self.installation_id,
            "record_id": self.record_id,
            "purpose": self.purpose,
            "key_id": key_id,
            "format_version": format_version,
        }
        return json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()


class CredentialCipher:
    def __init__(self, keyring: KeyRing) -> None:
        self._keyring = keyring

    def seal(self, plaintext: bytes, context: AADContext) -> EncryptedSecret:
        key_id = self._keyring.active_key_id
        nonce = secrets.token_bytes(12)
        ciphertext = AESGCM(self._keyring.key(key_id)).encrypt(
            nonce,
            plaintext,
            context.encode(key_id=key_id),
        )
        return EncryptedSecret(
            format_version=FORMAT_VERSION,
            key_id=key_id,
            nonce=nonce,
            ciphertext=ciphertext,
        )

    def open(self, envelope: EncryptedSecret, context: AADContext) -> bytes:
        if envelope.format_version != FORMAT_VERSION:
            raise CredentialDecryptionError("unsupported envelope version")
        try:
            key = self._keyring.key(envelope.key_id)
        except KeyError as error:
            raise CredentialDecryptionError("unknown or retired key_id") from error
        try:
            return AESGCM(key).decrypt(
                envelope.nonce,
                envelope.ciphertext,
                context.encode(
                    key_id=envelope.key_id,
                    format_version=envelope.format_version,
                ),
            )
        except InvalidTag as error:
            raise CredentialDecryptionError("credential authentication failed") from error


__all__ = [
    "FORMAT_VERSION",
    "AADContext",
    "CredentialCipher",
    "CredentialDecryptionError",
    "EncryptedSecret",
]
