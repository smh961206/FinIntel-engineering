"""Compose 就绪探测，区分授权通道与默认模拟进程。"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
)
from finintel.auth.channel import SOCKET, Command, call_collector
from finintel.config.models import Role
from finintel.heartbeat import read_heartbeat
from finintel.runtime.bootstrap import require_recovery_marker


async def _check_api() -> dict[str, Any]:
    context = await RuntimeContext.build(Role.API)
    try:
        await context.database.ping()
        revision = await context.schema_revision()
        tables = await context.business_table_count()
        if revision != CURRENT_MIGRATION_REVISION:
            raise RuntimeError("schema revision mismatch")
        if tables != EXPECTED_BUSINESS_TABLES:
            raise RuntimeError("business table count mismatch")
        marker = await require_recovery_marker(
            context.database,
            schema_revision=CURRENT_MIGRATION_REVISION,
            business_tables=EXPECTED_BUSINESS_TABLES,
        )
        return {
            "status": "ready",
            "role": "api",
            "schema": revision,
            "business_runtime": "ready",
            "event_epoch": str(marker.event_epoch),
        }
    finally:
        await context.close()


def _check_fake(role: Role) -> dict[str, Any]:
    path = Path(os.environ.get("FININTEL_HEARTBEAT_FILE", "/tmp/finintel-heartbeat.json"))
    payload = read_heartbeat(path)
    at = datetime.fromisoformat(str(payload["at"]))
    if at.tzinfo is None or datetime.now(UTC) - at > timedelta(seconds=30):
        raise RuntimeError("runtime heartbeat is stale")
    if payload.get("role") != role.value:
        raise RuntimeError("runtime heartbeat role mismatch")
    real_asr = (
        role is Role.WORKER
        and os.environ.get("FININTEL_MODE") == "live_asr"
        and os.environ.get("FININTEL_PAID_CALLS_ENABLED", "").lower() == "true"
    )
    if payload.get("mode") != ("live_asr" if real_asr else "fake"):
        raise RuntimeError("runtime mode mismatch")
    if payload.get("capture_enabled") is not False:
        raise RuntimeError("capture is unexpectedly enabled")
    if payload.get("paid_calls_enabled") is not real_asr:
        raise RuntimeError("runtime paid call configuration mismatch")
    business_runtime = payload.get("business_runtime")
    expected_runtime = "not_implemented" if role is Role.COLLECTOR else "ready"
    if business_runtime != expected_runtime:
        raise RuntimeError("runtime readiness marker mismatch")
    return {
        "status": "ready",
        "role": role.value,
        "business_runtime": business_runtime,
    }


async def _check_authorization() -> dict[str, str]:
    async with asyncio.timeout(3):
        result = await call_collector(SOCKET, Command(action="ready"))
    if result.status != 200:
        raise RuntimeError("平台核验通道不可用")
    return {"status": "ready", "role": "collector", "business_runtime": "authorization"}


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--role",
        required=True,
        choices=("api", "collector", "worker", "scheduler"),
    )
    parser.add_argument("--auth-channel", action="store_true")
    args = parser.parse_args()
    role = Role(args.role)
    if args.auth_channel:
        if role is not Role.COLLECTOR:
            parser.error("授权通道探测仅适用于 Collector")
        result = asyncio.run(_check_authorization())
    else:
        result = asyncio.run(_check_api()) if role is Role.API else _check_fake(role)
    print(json.dumps(result, sort_keys=True))


if __name__ == "__main__":
    main()
