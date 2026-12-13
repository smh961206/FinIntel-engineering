"""Strict secret-file permission and path checks."""

from __future__ import annotations

import os
import stat
from pathlib import Path


class SecretFileError(RuntimeError):
    """Secret path, ownership or permissions are unsafe."""


ALLOWED_SECRET_MODES = frozenset({0o400, 0o440})


def validate_secret_file(path: Path) -> None:
    try:
        info = path.lstat()
    except OSError as error:
        raise SecretFileError(f"secret file unavailable: {path.name}") from error
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SecretFileError(f"secret must be a regular non-symlink file: {path.name}")
    mode = stat.S_IMODE(info.st_mode)
    if mode not in ALLOWED_SECRET_MODES:
        raise SecretFileError(f"secret mode must be 0400 or 0440: {path.name}")
    if info.st_uid != os.geteuid():
        raise SecretFileError(f"secret owner must match process UID: {path.name}")


def read_private_bytes(path: Path) -> bytes:
    validate_secret_file(path)
    try:
        return path.read_bytes()
    except OSError as error:
        raise SecretFileError(f"cannot read secret file: {path.name}") from error


def read_private_text(path: Path) -> str:
    try:
        value = read_private_bytes(path).decode("utf-8").strip()
    except UnicodeDecodeError as error:
        raise SecretFileError(f"secret file is not UTF-8 text: {path.name}") from error
    if not value:
        raise SecretFileError(f"secret file is empty: {path.name}")
    return value


__all__ = [
    "ALLOWED_SECRET_MODES",
    "SecretFileError",
    "read_private_bytes",
    "read_private_text",
    "validate_secret_file",
]
