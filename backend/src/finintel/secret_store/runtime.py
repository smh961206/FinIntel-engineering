"""Normalize platform-specific secret mounts into private runtime copies."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from finintel.config.models import DeploymentSettings, EffectiveSettings
from finintel.secret_store.files import (
    ALLOWED_SECRET_MODES,
    SecretFileError,
    validate_secret_file,
)

SECRET_FIELDS = (
    "database_password_file",
    "collector_db_password_file",
    "session_key_file",
    "provider_key_file",
    "platform_key_file",
    "password_hash_file",
    "asr_api_key_file",
)


def _copy_into_private_runtime(
    source: Path,
    *,
    target_dir: Path,
) -> Path:
    info = source.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise SecretFileError(f"compose secret is not a regular file: {source.name}")
    if stat.S_IMODE(info.st_mode) not in {0o400, 0o440, 0o444}:
        raise SecretFileError(f"compose secret has unsafe source mode: {source.name}")
    target_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    target_dir.chmod(0o700)
    destination = target_dir / source.name
    temporary = target_dir / f".{source.name}.{os.getpid()}.tmp"
    try:
        payload = source.read_bytes()
        fd = os.open(
            temporary,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL,
            0o400,
        )
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        temporary.chmod(0o400)
        temporary.replace(destination)
        destination.chmod(0o400)
        validate_secret_file(destination)
        return destination
    except OSError as error:
        raise SecretFileError(f"cannot normalize compose secret: {source.name}") from error
    finally:
        temporary.unlink(missing_ok=True)


def normalize_runtime_secrets(
    settings: EffectiveSettings,
    *,
    compose_secret_dir: Path = Path("/run/secrets"),
    target_dir: Path = Path("/tmp/finintel-secrets"),
) -> EffectiveSettings:
    """Copy ignored Compose secret modes into 0400 files owned by app UID.

    Docker Compose non-Swarm mode ignores uid/gid/mode and commonly mounts
    secrets as root-owned 0444. Host files remain 0400. The application either
    accepts already-private files or copies only `/run/secrets/*` mounts into a
    private tmpfs directory before any credential use.
    """
    updates: dict[str, Path] = {}
    deployment = settings.deployment
    for field in SECRET_FIELDS:
        path = getattr(deployment, field)
        if path is None:
            continue
        try:
            in_compose_mount = path.resolve().parent == compose_secret_dir.resolve()
        except OSError:
            in_compose_mount = False
        if in_compose_mount:
            updates[field] = _copy_into_private_runtime(path, target_dir=target_dir)
        else:
            validate_secret_file(path)
    if not updates:
        return settings
    normalized = DeploymentSettings.model_validate(
        {
            **deployment.model_dump(mode="python"),
            **updates,
        }
    )
    return settings.model_copy(update={"deployment": normalized})


def runtime_secret_modes(settings: EffectiveSettings) -> dict[str, str]:
    result: dict[str, str] = {}
    for field in SECRET_FIELDS:
        path = getattr(settings.deployment, field)
        if path is None:
            continue
        info = path.lstat()
        result[field] = f"{info.st_uid}:{info.st_gid}:{stat.S_IMODE(info.st_mode):04o}"
    return result


__all__ = [
    "ALLOWED_SECRET_MODES",
    "normalize_runtime_secrets",
    "runtime_secret_modes",
]
