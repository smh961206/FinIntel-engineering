"""Versioned keyring format for independent platform/provider/session keys."""

from __future__ import annotations

import base64
import binascii
import json
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from finintel.secret_store.files import SecretFileError, read_private_bytes


class KeyRingDocument(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version: str = "1.0"
    active_key_id: str = Field(min_length=1, max_length=128)
    keys: tuple[KeyMaterial, ...]

    @model_validator(mode="after")
    def validate_key_ids(self) -> KeyRingDocument:
        ids = [key.key_id for key in self.keys]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate key_id")
        if self.active_key_id not in ids:
            raise ValueError("active_key_id is not present")
        return self


class KeyMaterial(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    key_id: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")
    key: bytes = Field(repr=False)

    @field_validator("key", mode="before")
    @classmethod
    def decode_key(cls, value: object) -> object:
        if not isinstance(value, str):
            return value
        try:
            decoded = base64.urlsafe_b64decode(value.encode("ascii"))
        except (ValueError, binascii.Error) as error:
            raise ValueError("key is not valid base64") from error
        if len(decoded) != 32:
            raise ValueError("AES-256 keys must decode to exactly 32 bytes")
        return decoded


class KeyRing:
    def __init__(self, document: KeyRingDocument) -> None:
        self._document = document
        self._keys = {item.key_id: item.key for item in document.keys}

    @classmethod
    def from_file(cls, path: Path) -> KeyRing:
        raw = read_private_bytes(path)
        try:
            payload = json.loads(raw)
        except (UnicodeDecodeError, json.JSONDecodeError) as error:
            raise SecretFileError(f"invalid keyring JSON: {path.name}") from error
        try:
            document = KeyRingDocument.model_validate(payload)
        except ValueError as error:
            raise SecretFileError(f"invalid keyring structure: {path.name}") from error
        return cls(document)

    @property
    def active_key_id(self) -> str:
        return self._document.active_key_id

    @property
    def key_ids(self) -> tuple[str, ...]:
        return tuple(item.key_id for item in self._document.keys)

    def key(self, key_id: str) -> bytes:
        try:
            return self._keys[key_id]
        except KeyError as error:
            raise KeyError("unknown key_id") from error

    def with_active_key(self, key_id: str) -> KeyRing:
        if key_id not in self._keys:
            raise KeyError("unknown key_id")
        document = self._document.model_copy(update={"active_key_id": key_id})
        return KeyRing(document)

    def public_metadata(self) -> dict[str, object]:
        return {
            "version": self._document.version,
            "active_key_id": self.active_key_id,
            "key_ids": list(self.key_ids),
        }


__all__ = ["KeyMaterial", "KeyRing", "KeyRingDocument"]
