"""Compose 就绪探测，区分授权通道、运行中 API 与默认模拟进程。"""

from __future__ import annotations

import json
import os
import sys
import time
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    import socket
    from pathlib import Path

_COLLECTOR_SOCKET = "/run/finintel-auth/collector.sock"
_DEFAULT_API_HEALTH_URL = "http://127.0.0.1:8000/api/v1/health"
_PROBE_TIMEOUT_SECONDS = 3.0
_MAX_COLLECTOR_REPLY = 1024 * 1024
_MAX_API_HEALTH_BYTES = 64 * 1024


async def _check_api() -> dict[str, Any]:
    """一次性深检查，保留给部署脚本与人工启动门禁。"""
    from finintel.app_runtime import (
        CURRENT_MIGRATION_REVISION,
        EXPECTED_BUSINESS_TABLES,
        RuntimeContext,
    )
    from finintel.config.models import Role
    from finintel.runtime.bootstrap import require_recovery_marker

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


def _check_fake(role: str) -> dict[str, Any]:
    from datetime import UTC, datetime, timedelta
    from pathlib import Path

    from finintel.heartbeat import read_heartbeat

    role_name = str(role)
    path = Path(os.environ.get("FININTEL_HEARTBEAT_FILE", "/tmp/finintel-heartbeat.json"))
    payload = read_heartbeat(path)
    at = datetime.fromisoformat(str(payload["at"]))
    if at.tzinfo is None or datetime.now(UTC) - at > timedelta(seconds=30):
        raise RuntimeError("runtime heartbeat is stale")
    if payload.get("role") != role_name:
        raise RuntimeError("runtime heartbeat role mismatch")
    real_asr = (
        role_name == "worker"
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
    expected_runtime = "not_implemented" if role_name == "collector" else "ready"
    if business_runtime != expected_runtime:
        raise RuntimeError("runtime readiness marker mismatch")
    return {
        "status": "ready",
        "role": role_name,
        "business_runtime": business_runtime,
    }


def _remaining(deadline: float) -> float:
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise TimeoutError
    return remaining


def _read_collector_reply(connection: socket.socket, deadline: float) -> dict[str, Any]:
    data = bytearray()
    while b"\n" not in data:
        if len(data) > _MAX_COLLECTOR_REPLY:
            raise ValueError("collector reply is too large")
        connection.settimeout(_remaining(deadline))
        chunk = connection.recv(min(65536, _MAX_COLLECTOR_REPLY + 1 - len(data)))
        if not chunk:
            break
        data.extend(chunk)
    if not data or len(data) > _MAX_COLLECTOR_REPLY:
        raise ValueError("collector reply is invalid")
    value = json.loads(bytes(data).split(b"\n", 1)[0])
    if not isinstance(value, dict):
        raise ValueError("collector reply is invalid")
    return value


def _check_authorization(path: str | Path = _COLLECTOR_SOCKET) -> dict[str, str]:
    import socket

    deadline = time.monotonic() + _PROBE_TIMEOUT_SECONDS
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as connection:
            connection.settimeout(_remaining(deadline))
            connection.connect(str(path))
            connection.sendall(b'{"action":"ready"}\n')
            reply = _read_collector_reply(connection, deadline)
    except (OSError, ValueError) as exc:
        raise RuntimeError("平台核验通道不可用") from exc
    if reply.get("status") != 200:
        raise RuntimeError("平台核验通道不可用")
    return {"status": "ready", "role": "collector", "business_runtime": "authorization"}


def _api_health_target(url: str | None) -> tuple[str, int, str]:
    from urllib.parse import urlsplit

    target = url or os.environ.get("FININTEL_API_HEALTH_URL", _DEFAULT_API_HEALTH_URL)
    parts = urlsplit(target)
    if (
        parts.scheme != "http"
        or parts.hostname not in {"127.0.0.1", "localhost", "::1"}
        or parts.username is not None
        or parts.password is not None
    ):
        raise RuntimeError("API 健康检查地址必须指向本机 HTTP 服务")
    try:
        port = parts.port or 80
    except ValueError as exc:
        raise RuntimeError("API 健康检查端口无效") from exc
    path = parts.path or "/"
    if parts.query:
        path = f"{path}?{parts.query}"
    return parts.hostname, port, path


def _check_api_http(url: str | None = None) -> dict[str, Any]:
    """复用运行中 API 的连接池与健康路由，避免每 5 秒重建整套应用。"""
    import http.client

    host, port, path = _api_health_target(url)
    connection = http.client.HTTPConnection(host, port, timeout=_PROBE_TIMEOUT_SECONDS)
    try:
        connection.request("GET", path, headers={"Accept": "application/json"})
        response = connection.getresponse()
        if response.status != 200:
            raise RuntimeError(f"API 健康检查返回 HTTP {response.status}")
        raw = response.read(_MAX_API_HEALTH_BYTES + 1)
    except (OSError, http.client.HTTPException) as exc:
        raise RuntimeError("API 健康检查不可用") from exc
    finally:
        connection.close()
    if len(raw) > _MAX_API_HEALTH_BYTES:
        raise RuntimeError("API 健康检查响应过大")
    try:
        payload = json.loads(raw)
    except ValueError as exc:
        raise RuntimeError("API 健康检查响应无效") from exc
    if not isinstance(payload, dict) or payload.get("status") != "ok":
        raise RuntimeError("API 尚未就绪")
    components = payload.get("components")
    if not isinstance(components, list):
        raise RuntimeError("API 健康检查缺少组件状态")
    statuses: dict[str, str] = {}
    for component in components:
        if not isinstance(component, dict):
            continue
        name = component.get("name")
        status = component.get("status")
        if isinstance(name, str) and isinstance(status, str):
            statuses[name] = status
    if any(
        statuses.get(name) != "ok" for name in ("liveness", "config", "database", "table_count")
    ):
        raise RuntimeError("API 健康检查缺少必要组件")
    schema_status = statuses.get("schema", "")
    recovery_status = statuses.get("recovery", "")
    business_status = statuses.get("business_runtime", "")
    if (
        not schema_status.startswith("ok:")
        or not recovery_status.startswith("ok:")
        or not business_status.startswith("ready:")
        or len(schema_status) == 3
        or len(recovery_status) == 3
    ):
        raise RuntimeError("API 健康检查缺少必要组件")
    return {
        "status": "ready",
        "role": "api",
        "schema": schema_status.removeprefix("ok:"),
        "business_runtime": "ready",
        "event_epoch": recovery_status.removeprefix("ok:"),
    }


def _probe(argv: list[str]) -> dict[str, Any]:
    # Compose 固定参数只加载对应角色的依赖，其他写法和错误处理仍走通用解析。
    match argv:
        case ["--role", "worker" | "scheduler" | "collector" as role]:
            return _check_fake(role)
        case ["--role", "collector", "--auth-channel"]:
            return _check_authorization()
        case ["--role", "api", "--api-http"]:
            return _check_api_http()

    import argparse

    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--role",
        required=True,
        choices=("api", "collector", "worker", "scheduler"),
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--auth-channel", action="store_true")
    mode.add_argument("--api-http", action="store_true")
    args = parser.parse_args(argv)
    if args.auth_channel:
        if args.role != "collector":
            parser.error("授权通道探测仅适用于 Collector")
        result = _check_authorization()
    elif args.api_http:
        if args.role != "api":
            parser.error("HTTP 就绪探测仅适用于 API")
        result = _check_api_http()
    elif args.role == "api":
        import asyncio

        result = asyncio.run(_check_api())
    else:
        result = _check_fake(args.role)
    return result


def main() -> None:
    print(json.dumps(_probe(sys.argv[1:]), sort_keys=True))


if __name__ == "__main__":
    main()
