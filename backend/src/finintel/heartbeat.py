"""Atomic non-secret runtime heartbeat for fake service readiness."""

from __future__ import annotations

import json
import os
import time
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

_scope = ContextVar("activity_scope", default="other")


def count_reservation_read() -> None:
    """只记录预留表查询次数及既有的低基数业务阶段，不接收 SQL 或参数。"""
    count_activity(f"reservation.{_scope.get()}.reads")


_started_ns = time.time_ns()
_counts: Counter[str] = Counter()
_last_export: dict[str, float] = {}


def count_activity(key: str, amount: int = 1) -> None:
    """单事件循环内累加，键仅使用代码登记的阶段名。"""
    _counts[key] += amount


def record_duration(name: str, elapsed_us: int) -> None:
    count_activity(f"{name}.calls")
    count_activity(f"{name}.us", elapsed_us)
    for ms in (300, 1000, 5000):
        if elapsed_us >= ms * 1000:
            count_activity(f"{name}.ge_{ms}ms")


@contextmanager
def measure_activity(name: str) -> Iterator[None]:
    token = _scope.set(name)
    started = time.monotonic_ns()
    try:
        yield
    except Exception:
        count_activity(f"{name}.errors")
        raise
    finally:
        _scope.reset(token)
        record_duration(name, (time.monotonic_ns() - started) // 1000)


def publish_activity(role: Literal["api", "collector"]) -> None:
    """复用容器已有的健康请求发布计数。写入故障不影响就绪判断。"""
    import tempfile

    now = time.monotonic()
    if role in _last_export and now - _last_export[role] < 4:
        return
    _last_export[role] = now
    data = {
        "role": role,
        "at": datetime.now(UTC).isoformat(),
        "activity": {"started_ns": _started_ns, "counts": dict(_counts)},
    }
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", delete_on_close=False) as file:
            json.dump(data, file)
            file.close()
            temporary = Path(file.name)
            temporary.replace(temporary.with_name("finintel-activity.json"))
    except OSError:
        return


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
    if role in ("worker", "scheduler"):
        payload["activity"] = {"started_ns": _started_ns, "counts": dict(_counts)}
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


__all__ = [
    "count_activity",
    "measure_activity",
    "publish_activity",
    "read_heartbeat",
    "write_heartbeat",
]
