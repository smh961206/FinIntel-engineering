from __future__ import annotations

import asyncio
import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import cast

import pytest
from argon2 import PasswordHasher
from fastapi.testclient import TestClient

from finintel.app_runtime import RuntimeContext
from finintel.auth.models import AuthenticationError, LoginRateLimited
from finintel.auth.password import Argon2PasswordVerifier
from finintel.auth.service import SessionService
from finintel.auth.store import MemorySessionStore
from finintel.config.loader import load_effective_settings
from finintel.config.models import EffectiveSettings, Role
from finintel.main import create_app
from finintel.secret_store.keys import KeyRing

REPO_ROOT = Path(__file__).resolve().parents[2]
CONFIG_DIR = REPO_ROOT / "config"


def make_keyring(path: Path) -> KeyRing:
    path.write_text(
        json.dumps(
            {
                "version": "1.0",
                "active_key_id": "v1",
                "keys": [
                    {
                        "key_id": "v1",
                        "key": base64.urlsafe_b64encode(b"a" * 32).decode(),
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    path.chmod(0o400)
    return KeyRing.from_file(path)


def settings_for(
    tmp_path: Path,
    *,
    password_required: bool = False,
    overrides: dict[str, str] | None = None,
) -> EffectiveSettings:
    env = {
        "FININTEL_CONFIG_DIR": str(CONFIG_DIR),
        "FININTEL_DB_HOST": "db",
        "FININTEL_DB_PORT": "5432",
        "FININTEL_DB_NAME": "finintel",
        "FININTEL_DB_USER": "finintel_app",
        "FININTEL_DB_PASSWORD_FILE": str(tmp_path / "db_app"),
        "FININTEL_SESSION_KEY_FILE": str(tmp_path / "session_key"),
        "FININTEL_PROVIDER_KEY_FILE": str(tmp_path / "provider_key"),
        "FININTEL_PASSWORD_HASH_FILE": str(tmp_path / "password_hash"),
        "FININTEL_PASSWORD_REQUIRED": str(password_required).lower(),
        "FININTEL_PUBLIC_ORIGIN": "http://localhost:8080",
        "FININTEL_ALLOWED_HOSTS": "localhost,127.0.0.1,::1",
        "FININTEL_ALLOWED_ORIGINS": "http://localhost:8080,http://127.0.0.1:8080",
        "FININTEL_SESSION_IDLE_SECONDS": "1800",
        "FININTEL_SESSION_MAX_SECONDS": "43200",
        "FININTEL_LOGIN_MAX_FAILURES": "3",
    }
    if overrides is not None:
        env.update(overrides)
    return load_effective_settings(
        role=Role.API,
        config_dir=CONFIG_DIR,
        environment=env,
    )


@dataclass
class RuntimeStub:
    settings: EffectiveSettings
    session_service: SessionService

    def require_session_service(self) -> SessionService:
        return self.session_service


def test_local_session_rotation_expiry_and_revocation(tmp_path: Path) -> None:
    now = [datetime(2026, 12, 13, 12, tzinfo=UTC)]
    settings = settings_for(tmp_path)
    store = MemorySessionStore()
    service = SessionService(
        settings=settings,
        store=store,
        keyring=make_keyring(tmp_path / "session_key"),
        password_verifier=None,
        clock=lambda: now[0],
    )

    first = asyncio.run(service.get_or_create(None))
    assert first.record.authenticated is True
    assert first.cookie_value.startswith("v1.")
    assert first.record.token_hash != first.cookie_value.encode()
    assert len(first.csrf_token) >= 40

    second = asyncio.run(service.get_or_create(first.cookie_value))
    assert second.cookie_value == first.cookie_value
    assert second.csrf_token == first.csrf_token

    now[0] += timedelta(seconds=1801)
    third = asyncio.run(service.get_or_create(second.cookie_value))
    assert third.cookie_value != second.cookie_value
    assert third.csrf_token != second.csrf_token
    assert store.sessions[second.record.id].revoked_at is not None

    asyncio.run(service.logout(third.cookie_value, third.csrf_token))
    assert store.sessions[third.record.id].revoked_at is not None


def test_password_login_is_rate_limited(tmp_path: Path) -> None:
    settings = settings_for(tmp_path, password_required=True)
    store = MemorySessionStore()
    now = [datetime(2026, 12, 13, 12, tzinfo=UTC)]
    verifier = Argon2PasswordVerifier(PasswordHasher().hash("correct horse"))
    service = SessionService(
        settings=settings,
        store=store,
        keyring=make_keyring(tmp_path / "session_key"),
        password_verifier=verifier,
        clock=lambda: now[0],
    )

    preauth = asyncio.run(service.get_or_create(None))
    assert preauth.record.authenticated is False

    for _ in range(2):
        with pytest.raises(AuthenticationError):
            asyncio.run(service.login(preauth.cookie_value, preauth.csrf_token, "wrong"))
    with pytest.raises(LoginRateLimited):
        asyncio.run(service.login(preauth.cookie_value, preauth.csrf_token, "wrong"))

    refreshed = asyncio.run(service.get_or_create(preauth.cookie_value))
    with pytest.raises(LoginRateLimited):
        asyncio.run(service.login(refreshed.cookie_value, refreshed.csrf_token, "correct horse"))


def test_api_session_cookie_host_origin_csrf_and_logout(tmp_path: Path) -> None:
    secret = tmp_path / "session_key"
    settings = settings_for(tmp_path)
    service = SessionService(
        settings=settings,
        store=MemorySessionStore(),
        keyring=make_keyring(secret),
        password_verifier=None,
    )
    runtime = RuntimeStub(settings=settings, session_service=service)
    app = create_app(runtime=cast(RuntimeContext, runtime))

    with TestClient(app, base_url="http://localhost:8080") as client:
        session = client.get("/api/v1/session")
        assert session.status_code == 200
        payload = session.json()
        assert payload["authenticated"] is True
        assert payload["password_required"] is False
        cookie = session.headers["set-cookie"].lower()
        assert "httponly" in cookie
        assert "samesite=strict" in cookie
        assert "secure" not in cookie
        assert session.headers["cache-control"] == "no-store"

        # 第二个标签页读取会话后，第一个页面仍可用原令牌注销。
        second = client.get("/api/v1/session")
        assert second.json()["csrf_token"] == payload["csrf_token"]
        invalid_host = client.get(
            "/api/v1/session",
            headers={"host": "evil.example", "x-forwarded-host": "localhost"},
        )
        assert invalid_host.status_code == 421

        spoofed = client.get(
            "/api/v1/session",
            headers={"x-forwarded-for": "127.0.0.1"},
        )
        assert spoofed.status_code == 400

        cross_origin = client.post(
            "/api/v1/session/logout",
            headers={
                "origin": "https://evil.example",
                "x-csrf-token": payload["csrf_token"],
                "idempotency-key": "logout-test",
            },
        )
        assert cross_origin.status_code == 403

        missing_csrf = client.post(
            "/api/v1/session/logout",
            headers={
                "origin": "http://localhost:8080",
                "idempotency-key": "logout-test",
            },
        )
        assert missing_csrf.status_code == 422

        logout = client.post(
            "/api/v1/session/logout",
            headers={
                "origin": "http://localhost:8080",
                "x-csrf-token": payload["csrf_token"],
                "idempotency-key": "logout-test",
            },
        )
        assert logout.status_code == 200
        assert logout.json() == {"ok": True}


def test_password_api_login_rotates_cookie(tmp_path: Path) -> None:
    settings = settings_for(tmp_path, password_required=True)
    secret = tmp_path / "session_key"
    service = SessionService(
        settings=settings,
        store=MemorySessionStore(),
        keyring=make_keyring(secret),
        password_verifier=Argon2PasswordVerifier(PasswordHasher().hash("local-secret")),
    )
    app = create_app(
        runtime=cast(
            RuntimeContext,
            RuntimeStub(settings=settings, session_service=service),
        )
    )

    with TestClient(app, base_url="http://localhost:8080") as client:
        preauth_response = client.get("/api/v1/session")
        preauth = preauth_response.json()
        assert preauth["authenticated"] is False
        old_cookie = client.cookies.get("finintel_session")

        login = client.post(
            "/api/v1/session/login",
            headers={
                "origin": "http://localhost:8080",
                "x-csrf-token": preauth["csrf_token"],
            },
            json={"password": "local-secret"},
        )
        assert login.status_code == 200
        assert login.json()["authenticated"] is True
        assert client.cookies.get("finintel_session") != old_cookie
        assert login.json()["csrf_token"] != preauth["csrf_token"]
        stale = client.post(
            "/api/v1/session/logout",
            headers={
                "origin": "http://localhost:8080",
                "x-csrf-token": preauth["csrf_token"],
                "idempotency-key": "stale-token",
            },
        )
        assert stale.status_code == 403
        assert stale.json()["code"] == "CSRF_REJECTED"


@pytest.mark.parametrize("secure", [True, False])
def test_private_lan_api_requires_password_and_exact_host_and_origin(
    tmp_path: Path, secure: bool
) -> None:
    scheme = "https" if secure else "http"
    lan_origin = f"{scheme}://192.168.100.151:8080"
    settings = settings_for(
        tmp_path,
        password_required=True,
        overrides={
            "FININTEL_BIND": "192.168.100.151",
            "FININTEL_LAN_ENABLED": "true",
            "FININTEL_COOKIE_SECURE": str(secure).lower(),
            "FININTEL_LAN_HTTP_ENABLED": str(not secure).lower(),
            "FININTEL_PUBLIC_ORIGIN": lan_origin,
            "FININTEL_ALLOWED_HOSTS": "localhost,127.0.0.1,::1,192.168.100.151",
            "FININTEL_ALLOWED_ORIGINS": (
                f"http://localhost:8080,http://127.0.0.1:8080,{lan_origin}"
            ),
        },
    )
    service = SessionService(
        settings=settings,
        store=MemorySessionStore(),
        keyring=make_keyring(tmp_path / "session_key"),
        password_verifier=Argon2PasswordVerifier(PasswordHasher().hash("lan-secret")),
    )
    app = create_app(
        runtime=cast(
            RuntimeContext,
            RuntimeStub(settings=settings, session_service=service),
        )
    )

    with TestClient(app, base_url=lan_origin) as client:
        preauth = client.get("/api/v1/session")
        assert preauth.status_code == 200
        assert preauth.json()["authenticated"] is False
        assert preauth.json()["password_required"] is True
        cookie = preauth.headers["set-cookie"].lower()
        assert "httponly" in cookie
        assert "samesite=strict" in cookie
        assert ("secure" in cookie) is secure

        login = client.post(
            "/api/v1/session/login",
            headers={
                "origin": lan_origin,
                "x-csrf-token": preauth.json()["csrf_token"],
            },
            json={"password": "lan-secret"},
        )
        assert login.status_code == 200
        assert login.json()["authenticated"] is True

        wrong_host = client.get(
            "/api/v1/session",
            headers={"host": "192.168.100.152:8080"},
        )
        assert wrong_host.status_code == 421

        wrong_origin = client.post(
            "/api/v1/session/logout",
            headers={
                "origin": "http://192.168.100.152:8080",
                "x-csrf-token": login.json()["csrf_token"],
                "idempotency-key": "lan-wrong-origin",
            },
        )
        assert wrong_origin.status_code == 403


def test_enabling_password_invalidates_local_session(tmp_path: Path) -> None:
    store = MemorySessionStore()
    ring = make_keyring(tmp_path / "session_key")
    local = SessionService(
        settings=settings_for(tmp_path), store=store, keyring=ring, password_verifier=None
    )
    active = asyncio.run(local.get_or_create(None))
    assert active.record.authenticated
    assert not active.record.password_authenticated
    secured = SessionService(
        settings=settings_for(tmp_path, password_required=True),
        store=store,
        keyring=ring,
        password_verifier=Argon2PasswordVerifier(PasswordHasher().hash("test-password")),
    )
    with pytest.raises(AuthenticationError):
        asyncio.run(secured.require_active(active.cookie_value))
    preauth = asyncio.run(secured.get_or_create(active.cookie_value))
    assert not preauth.record.authenticated
    assert preauth.cookie_value != active.cookie_value
