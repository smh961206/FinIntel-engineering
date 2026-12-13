"""Generate an Argon2id password hash file without echoing the password."""

from __future__ import annotations

import argparse
import getpass
import os
from pathlib import Path

from argon2 import PasswordHasher


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument(
        "--from-stdin",
        action="store_true",
        help="Testing only: read password from stdin instead of an interactive prompt.",
    )
    args = parser.parse_args()
    password = getpass.getpass("FinIntel password: ") if not args.from_stdin else input()
    if not password:
        raise SystemExit("Password cannot be empty")
    encoded = PasswordHasher().hash(password)
    try:
        fd = os.open(args.output, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o400)
    except FileExistsError:
        raise SystemExit("Refusing to overwrite existing password hash") from None
    with os.fdopen(fd, "w", encoding="utf-8") as stream:
        stream.write(encoded + "\n")
    args.output.chmod(0o400)
    print("Password hash file created; value not displayed.")


if __name__ == "__main__":
    main()
