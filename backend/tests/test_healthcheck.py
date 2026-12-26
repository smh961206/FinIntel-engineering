from __future__ import annotations

import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast

import pytest
from fastapi.testclient import TestClient

import finintel.main as main_module
from finintel import healthcheck
from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
)
from finintel.heartbeat import write_heartbeat
from finintel.main import create_app

BACKEND_ROOT = Path(__file__).resolve().parents[1]


def _write_heartbeat(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    role: str = "scheduler",
    mode: str = "fake",
    capture_enabled: bool = False,
    paid_calls_enabled: bool = False,
    business_runtime: str = "ready",
) -> Path:
    path = tmp_path / "heartbeat.json"
    monkeypatch.setenv("FININTEL_HEARTBEAT_FILE", str(path))
    monkeypatch.delenv("FININTEL_MODE", raising=False)
    monkeypatch.delenv("FININTEL_PAID_CALLS_ENABLED", raising=False)
    write_heartbeat(
        path,
        role=role,
        runtime_mode=mode,
        capture_enabled=capture_enabled,
        paid_calls_enabled=paid_calls_enabled,
        business_runtime=business_runtime,
    )
    return path


def test_fake_healthcheck_preserves_heartbeat_guards(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = _write_heartbeat(tmp_path, monkeypatch)
    assert healthcheck._check_fake("scheduler") == {
        "status": "ready",
        "role": "scheduler",
        "business_runtime": "ready",
    }
    with pytest.raises(RuntimeError, match="role mismatch"):
        healthcheck._check_fake("worker")

    _write_heartbeat(tmp_path, monkeypatch, role="collector", business_runtime="not_implemented")
    assert healthcheck._check_fake("collector")["business_runtime"] == "not_implemented"

    _write_heartbeat(tmp_path, monkeypatch, capture_enabled=True)
    with pytest.raises(RuntimeError, match="capture is unexpectedly enabled"):
        healthcheck._check_fake("scheduler")

    path = _write_heartbeat(tmp_path, monkeypatch)
    payload = json.loads(path.read_text(encoding="utf-8"))
    payload["at"] = (datetime.now(UTC) - timedelta(seconds=31)).isoformat()
    path.write_text(json.dumps(payload), encoding="utf-8")
    with pytest.raises(RuntimeError, match="heartbeat is stale"):
        healthcheck._check_fake("scheduler")


class _FakeSocket:
    def __init__(self, reply: bytes = b"", error: OSError | None = None) -> None:
        self.reply = reply
        self.error = error
        self.address: str | None = None
        self.sent: list[bytes] = []
        self.timeouts: list[float] = []

    def __enter__(self) -> _FakeSocket:
        return self

    def __exit__(self, *args: object) -> None:
        del args

    def settimeout(self, value: float) -> None:
        self.timeouts.append(value)

    def connect(self, address: str) -> None:
        if self.error is not None:
            raise self.error
        self.address = address

    def sendall(self, value: bytes) -> None:
        self.sent.append(value)

    def recv(self, amount: int) -> bytes:
        chunk = self.reply[:amount]
        self.reply = self.reply[amount:]
        return chunk


def test_collector_socket_probe_sends_ready_and_requires_200(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ready = _FakeSocket(b'{"status":200}\n')
    monkeypatch.setattr(socket, "socket", lambda family, kind: ready)
    result = healthcheck._check_authorization()
    assert ready.address == str(healthcheck._COLLECTOR_SOCKET)
    assert ready.sent == [b'{"action":"ready"}\n']
    assert result == {
        "status": "ready",
        "role": "collector",
        "business_runtime": "authorization",
    }

    rejected = _FakeSocket(b'{"status":503}\n')
    monkeypatch.setattr(socket, "socket", lambda family, kind: rejected)
    with pytest.raises(RuntimeError, match="平台核验通道不可用"):
        healthcheck._check_authorization()

    missing = _FakeSocket(error=FileNotFoundError("collector.sock"))
    monkeypatch.setattr(socket, "socket", lambda family, kind: missing)
    with pytest.raises(RuntimeError, match="平台核验通道不可用"):
        healthcheck._check_authorization()


class _FakeResponse:
    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        self.status = status
        self._body = json.dumps(payload).encode("utf-8")

    def read(self, amount: int = -1) -> bytes:
        return self._body if amount < 0 else self._body[:amount]


class _FakeConnectionFactory:
    def __init__(self, status: int, payload: dict[str, Any]) -> None:
        self.status = status
        self.payload = payload
        self.requests: list[tuple[str, str, dict[str, str]]] = []
        self.closed = False

    def __call__(self, host: str, port: int, timeout: float) -> _FakeConnection:
        assert (host, port, timeout) == ("127.0.0.1", 8000, 3.0)
        return _FakeConnection(self)


class _FakeConnection:
    def __init__(self, factory: _FakeConnectionFactory) -> None:
        self._factory = factory

    def request(self, method: str, path: str, headers: dict[str, str]) -> None:
        self._factory.requests.append((method, path, headers))

    def getresponse(self) -> _FakeResponse:
        return _FakeResponse(self._factory.status, self._factory.payload)

    def close(self) -> None:
        self._factory.closed = True


def _healthy_payload(
    *, recovery: str = "ok:00000000-0000-4000-8000-000000000123"
) -> dict[str, Any]:
    return {
        "status": "ok",
        "components": [
            {"name": "liveness", "status": "ok"},
            {"name": "config", "status": "ok"},
            {"name": "database", "status": "ok"},
            {"name": "schema", "status": f"ok:{CURRENT_MIGRATION_REVISION}"},
            {"name": "table_count", "status": "ok"},
            {"name": "recovery", "status": recovery},
            {"name": "business_runtime", "status": "ready:fake"},
        ],
    }


def test_api_http_probe_reuses_running_health_endpoint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    factory = _FakeConnectionFactory(200, _healthy_payload())
    monkeypatch.setattr(http.client, "HTTPConnection", factory)
    result = healthcheck._check_api_http()
    assert factory.requests == [("GET", "/api/v1/health", {"Accept": "application/json"})]
    assert factory.closed
    assert result == {
        "status": "ready",
        "role": "api",
        "schema": CURRENT_MIGRATION_REVISION,
        "business_runtime": "ready",
        "event_epoch": "00000000-0000-4000-8000-000000000123",
    }

    unavailable = _FakeConnectionFactory(200, {**_healthy_payload(), "status": "unavailable"})
    monkeypatch.setattr(http.client, "HTTPConnection", unavailable)
    with pytest.raises(RuntimeError, match="API 尚未就绪"):
        healthcheck._check_api_http()

    missing_recovery = _FakeConnectionFactory(200, _healthy_payload(recovery="unavailable"))
    monkeypatch.setattr(http.client, "HTTPConnection", missing_recovery)
    with pytest.raises(RuntimeError, match="缺少必要组件"):
        healthcheck._check_api_http()
    with pytest.raises(RuntimeError, match="必须指向本机"):
        healthcheck._api_health_target("http://example.com/api/v1/health")


def test_healthcheck_import_does_not_load_application_stack() -> None:
    code = (
        "import sys; import finintel.healthcheck; "
        "print(','.join(name for name in "
        "('finintel.app_runtime','finintel.auth.channel','finintel.main','sqlalchemy','pydantic') "
        "if name in sys.modules))"
    )
    env = os.environ.copy()
    env["PYTHONPATH"] = str(BACKEND_ROOT / "src")
    result = subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND_ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
    assert result.stdout.strip() == ""


class _HealthDatabase:
    async def ping(self) -> None:
        return None


class _HealthRuntime:
    def __init__(self) -> None:
        self.database = _HealthDatabase()
        self.settings = SimpleNamespace(
            runtime=SimpleNamespace(mode="fake"),
            access=SimpleNamespace(allowed_hosts={"testserver", "localhost", "127.0.0.1"}),
        )

    async def schema_revision(self) -> str:
        return CURRENT_MIGRATION_REVISION

    async def business_table_count(self) -> int:
        return EXPECTED_BUSINESS_TABLES


def _health_app() -> tuple[Any, uuid.UUID]:
    app = create_app(runtime=cast(RuntimeContext, _HealthRuntime()))
    app.state.business_runtime_mounted = True
    app.state.task_runtime = object()
    return app, uuid.uuid4()


def test_api_health_route_reports_recovery_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from finintel import heartbeat

    monkeypatch.setattr(heartbeat, "_last_export", {})
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    app, epoch = _health_app()

    async def ready_marker(*args: object, **kwargs: object) -> SimpleNamespace:
        del args, kwargs
        return SimpleNamespace(event_epoch=epoch)

    monkeypatch.setattr(main_module, "require_recovery_marker", ready_marker)
    with TestClient(app, base_url="http://testserver") as client:
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "ok"
    statuses = {item["name"]: item["status"] for item in payload["components"]}
    assert statuses["recovery"] == f"ok:{epoch}"
    assert statuses["business_runtime"] == "ready:fake"
    metrics = heartbeat.read_heartbeat(tmp_path / "finintel-activity.json")
    assert set(metrics) == {"role", "at", "activity"}
    assert metrics["activity"]["counts"]["api.gethealth.calls"] >= 1
    assert "activity" not in payload


def test_api_health_route_marks_missing_recovery_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app, _ = _health_app()

    async def missing_marker(*args: object, **kwargs: object) -> SimpleNamespace:
        del args, kwargs
        raise RuntimeError("runtime recovery marker is missing")

    monkeypatch.setattr(main_module, "require_recovery_marker", missing_marker)
    with TestClient(app, base_url="http://testserver") as client:
        response = client.get("/api/v1/health")
    assert response.status_code == 200
    payload = response.json()
    assert payload["status"] == "unavailable"
    statuses = {item["name"]: item["status"] for item in payload["components"]}
    assert statuses["recovery"] == "unavailable"
