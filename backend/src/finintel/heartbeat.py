"""Atomic non-secret runtime heartbeat for fake service readiness."""

from __future__ import annotations

import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any


def write_heartbeat(
    path: Path,
    *,
    role: str,
    runtime_mode: str,
    capture_enabled: bool,
    paid_calls_enabled: bool,
    business_runtime: str = "not_implemented",
) -> None:
    payload = {
        "version": "1.0",
        "role": role,
        "pid": os.getpid(),
        "at": datetime.now(UTC).isoformat(),
        "mode": runtime_mode,
        "capture_enabled": capture_enabled,
        "paid_calls_enabled": paid_calls_enabled,
        "business_runtime": business_runtime,
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    temporary.chmod(0o640)
    temporary.replace(path)


def read_heartbeat(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise RuntimeError("invalid runtime heartbeat")
    return value


__all__ = ["read_heartbeat", "write_heartbeat"]
