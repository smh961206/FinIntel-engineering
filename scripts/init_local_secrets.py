"""Create local-only secret files without printing secret values.

Never overwrites existing files. Host files are mode 0400; Compose remaps them
to UID/GID 10001 and mode 0440 inside application containers.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
from pathlib import Path

from argon2 import PasswordHasher


def _write_exclusive(path: Path, payload: bytes) -> bool:
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    except FileExistsError:
        return False
    with os.fdopen(fd, "wb") as stream:
        stream.write(payload)
    path.chmod(0o400)
    return True


def _keyring() -> bytes:
    key_id = "v1"
    payload = {
        "version": "1.0",
        "active_key_id": key_id,
        "keys": [
            {
                "key_id": key_id,
                "key": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode("ascii"),
            }
        ],
    }
    return (json.dumps(payload, sort_keys=True) + "\n").encode()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", type=Path, default=Path("secrets"))
    parser.add_argument("--confirm-local-init", action="store_true", required=True)
    args = parser.parse_args()
    root = args.directory
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    root.chmod(0o700)
    if root.is_symlink() or not root.is_dir():
        raise SystemExit("Refusing non-directory/symlink secret root")

    values: dict[str, bytes] = {
        name: (secrets.token_urlsafe(48) + "\n").encode()
        for name in ("db_admin", "db_owner", "db_app", "db_collector", "db_backup")
    }
    values.update(
        {
            "platform_key": _keyring(),
            "provider_key": _keyring(),
            "session_key": _keyring(),
            "password_hash": (PasswordHasher().hash(secrets.token_urlsafe(32)) + "\n").encode(),
        }
    )
    for name, payload in values.items():
        created = _write_exclusive(root / name, payload)
        print(f"{name}: {'created' if created else 'exists; unchanged'} (value not displayed)")
    print("Host files are 0400. Compose must mount application secrets as 0440 UID/GID 10001.")


if __name__ == "__main__":
    main()
