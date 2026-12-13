"""Argon2id password verification with path-only hash input."""

from __future__ import annotations

from pathlib import Path

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError

from finintel.secret_store.files import SecretFileError, read_private_text


class Argon2PasswordVerifier:
    def __init__(self, encoded_hash: str) -> None:
        if not encoded_hash.startswith("$argon2id$"):
            raise SecretFileError("password hash must use Argon2id")
        self._encoded_hash = encoded_hash
        self._hasher = PasswordHasher()

    @classmethod
    def from_file(cls, path: Path) -> Argon2PasswordVerifier:
        return cls(read_private_text(path))

    def verify(self, password: str) -> bool:
        try:
            return self._hasher.verify(self._encoded_hash, password)
        except (VerificationError, InvalidHashError):
            return False


__all__ = ["Argon2PasswordVerifier"]
