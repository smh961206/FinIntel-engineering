from __future__ import annotations

from fastapi import FastAPI
from fastapi.testclient import TestClient

from finintel.auth.fake_api import build_fake_platform_auth_router
from finintel.runtime.api import install_runtime_exception_handlers


async def _allow() -> None:
    return None


def _client() -> TestClient:
    app = FastAPI()
    install_runtime_exception_handlers(app)
    app.include_router(
        build_fake_platform_auth_router(require_session=_allow, require_csrf=_allow),
        prefix="/api/v1",
    )
    return TestClient(app)


def test_fake_credentials_start_with_safe_bilibili_and_douyin_states() -> None:
    response = _client().get("/api/v1/fake/credentials")

    assert response.status_code == 200
    payload = response.json()
    assert payload["next_cursor"] is None
    assert [item["platform"] for item in payload["items"]] == ["bilibili", "douyin"]
    bilibili, douyin = payload["items"]
    assert bilibili["state"] == "valid"
    assert bilibili["reusable"] is True
    assert bilibili["requires_scan"] is False
    assert douyin["state"] == "expired"
    assert douyin["reusable"] is False
    assert douyin["requires_scan"] is True
    assert douyin["error_code"] == "AUTH_EXPIRED"
    for item in payload["items"]:
        assert set(item) == {
            "platform",
            "state",
            "checked_at",
            "display_name",
            "reusable",
            "requires_scan",
            "error_code",
        }


def test_fake_credential_state_preview_updates_safe_metadata_only() -> None:
    client = _client()

    unavailable = client.post(
        "/api/v1/fake/credentials/bilibili",
        headers={"X-CSRF-Token": "test-csrf", "Idempotency-Key": "fake-unreadable"},
        json={"state": "unreadable"},
    )
    assert unavailable.status_code == 200
    assert unavailable.json()["state"] == "unreadable"
    assert unavailable.json()["reusable"] is False
    assert unavailable.json()["requires_scan"] is True
    assert unavailable.json()["error_code"] == "CREDENTIAL_UNREADABLE"
    assert "cookie" not in unavailable.text.lower()
    assert "ciphertext" not in unavailable.text.lower()
    assert "qr" not in unavailable.text.lower()

    authorized = client.post(
        "/api/v1/fake/credentials/douyin",
        headers={"X-CSRF-Token": "test-csrf", "Idempotency-Key": "fake-valid"},
        json={"state": "valid"},
    )
    assert authorized.status_code == 200
    assert authorized.json()["state"] == "valid"
    assert authorized.json()["reusable"] is True
    assert authorized.json()["requires_scan"] is False
    assert authorized.json()["error_code"] is None

    refreshed = client.get("/api/v1/fake/credentials").json()["items"]
    assert {item["platform"]: item["state"] for item in refreshed} == {
        "bilibili": "unreadable",
        "douyin": "valid",
    }


def test_fake_credential_preview_is_idempotent_and_rejects_key_reuse_for_different_state() -> None:
    client = _client()
    headers = {"X-CSRF-Token": "test-csrf", "Idempotency-Key": "same-fake-key"}

    first = client.post(
        "/api/v1/fake/credentials/douyin",
        headers=headers,
        json={"state": "unknown"},
    )
    repeated = client.post(
        "/api/v1/fake/credentials/douyin",
        headers=headers,
        json={"state": "unknown"},
    )
    conflict = client.post(
        "/api/v1/fake/credentials/douyin",
        headers=headers,
        json={"state": "valid"},
    )

    assert first.status_code == 200
    assert repeated.status_code == 200
    assert repeated.json() == first.json()
    assert conflict.status_code == 409
