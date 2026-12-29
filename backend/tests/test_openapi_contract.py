from __future__ import annotations

import asyncio
import json
import os
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import Any, cast

import yaml
from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate

from api_inventory import INVENTORY, mounted_app, render
from finintel.ai.deepseek_pricing import ChatTokenTariff
from finintel.ai.service_runtime import RuntimeServiceValues
from finintel.auth.channel import AuthView
from finintel.auth.fake_api import FakeCredentialPage
from finintel.auth.scan_failure import ScanFailure, public_failure
from finintel.collection.creator_models import (
    AccountProfile,
    CreatorProfileAdd,
    CreatorProfilePreview,
)
from finintel.main import Ack, Health, Login, Session, create_app
from finintel.runtime.models import AttemptDTO, TaskDTO

ROOT = Path(__file__).resolve().parents[2]


@cache
def _formal_openapi() -> dict[str, Any]:
    document = yaml.safe_load((ROOT / "openapi.yaml").read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise AssertionError("openapi.yaml must contain an object")
    validate(document, base_uri=(ROOT / "openapi.yaml").as_uri())
    return cast(dict[str, Any], document)


def _validate_formal(schema_name: str, payload: dict[str, Any]) -> None:
    document = _formal_openapi()
    schema = {
        "$ref": f"#/components/schemas/{schema_name}",
        "components": document["components"],
    }
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(payload)


def test_creator_profile_contract() -> None:
    profile = AccountProfile(platform="bilibili", profile_url="https://space.bilibili.com/456")
    preview = CreatorProfilePreview(
        external_id="456", uid="456", nickname="海风", owner_id=None, owner_name=None
    )
    request = CreatorProfileAdd(
        platform=profile.platform,
        profile_url=profile.profile_url,
        name="海风",
        external_id=preview.external_id,
        uid=preview.uid,
        live_enabled=False,
        publication_enabled=True,
    )
    for item in (profile, preview, request):
        _validate_formal(type(item).__name__, item.model_dump(mode="json"))


def test_api_inventory_matches_lifespan_registrations(tmp_path: Path) -> None:
    fake = asyncio.run(mounted_app("fake", None, tmp_path))
    expected = render(_formal_openapi(), fake, tmp_path)
    if os.environ.get("FININTEL_WRITE_API_DOCS") == "1":
        INVENTORY.write_text(expected, encoding="utf-8")
    assert INVENTORY.read_text(encoding="utf-8") == expected, (
        "请按 docs/architecture/api-endpoints.md 刷新 API 注册清单"
    )


def test_live_reprocessing_endpoints_are_retired(tmp_path: Path) -> None:
    formal = _formal_openapi()
    runtime = asyncio.run(mounted_app("fake", None, tmp_path)).openapi()
    assert (
        "asr_retry_available" not in formal["components"]["schemas"]["LiveStageIssue"]["properties"]
    )
    examples = json.loads((ROOT / "tests/contracts/api-examples.json").read_text())
    assert {case["schema"] for case in examples} <= formal["components"]["schemas"].keys()
    for schema in ("LiveReprocessRequest", "LiveReprocessResult"):
        assert schema not in formal["components"]["schemas"]
        assert schema not in runtime["components"]["schemas"]
    for path in ("/live-sessions/{session_id}/reprocess", "/tasks/{id}/retry-failed-asr"):
        assert path not in formal["paths"]
        assert f"/api/v1{path}" not in runtime["paths"]


def test_formal_openapi_311_is_valid_and_matches_implemented_operations(tmp_path: Path) -> None:
    formal = _formal_openapi()
    runtime = asyncio.run(mounted_app("fake", None, tmp_path)).openapi()
    expected = {
        ("/notifications", "get"): ("listNotifications", "200"),
        ("/notifications/health", "get"): ("getNotificationHealth", "200"),
        ("/notifications/read-batches/prepare", "post"): ("prepareNotificationReadBatch", "200"),
        ("/notifications/read-batches/{id}/apply", "post"): ("applyNotificationReadBatch", "200"),
        ("/notifications/read-batches/receipt", "get"): ("getNotificationReadBatch", "200"),
        ("/notifications/{id}", "get"): ("getNotificationsItem", "200"),
        ("/notifications/{id}/read", "post"): ("readNotification", "200"),
        ("/notifications/{id}/unread", "post"): ("unreadNotification", "200"),
        ("/external-services/usage", "get"): ("listExternalServiceUsage", "200"),
        ("/system/runtime-settings", "get"): ("getRuntimeSettings", "200"),
        ("/system/runtime-settings", "post"): ("publishRuntimeSetting", "200"),
        ("/tasks", "get"): ("listTasks", "200"),
        ("/tasks/{id}", "get"): ("getTasksItem", "200"),
        ("/tasks/{id}", "delete"): ("deleteTaskRecord", "204"),
        ("/live-sessions/{session_id}/bookmarks", "get"): ("listLiveBookmarks", "200"),
        ("/live-sessions/{session_id}/bookmarks", "put"): ("updateLiveBookmarks", "200"),
        ("/live-sessions/{session_id}/cleanup-preview", "get"): ("previewLiveCleanup", "200"),
        ("/live-sessions/{session_id}/polls", "get"): ("listLivePolls", "200"),
        ("/live-sessions/{session_id}", "delete"): ("deleteLiveRecord", "204"),
        ("/tasks/{id}/trace", "get"): ("getTaskTrace", "200"),
        ("/tasks/{id}/attempts", "get"): ("listAttempts", "200"),
        ("/tasks/{id}/pause", "post"): ("pauseTask", "200"),
        ("/tasks/{id}/resume", "post"): ("resumeTask", "200"),
        ("/tasks/{id}/cancel", "post"): ("cancelTask", "200"),
        ("/tasks/{id}/rerun", "post"): ("rerunTask", "202"),
        ("/snapshot", "get"): ("getSnapshot", "200"),
        ("/stream", "get"): ("streamEvents", "200"),
        ("/fake/tasks", "post"): ("createFakeTask", "202"),
        ("/fake/ai-tasks", "post"): ("createFakeAITask", "202"),
        ("/fake/credentials", "get"): ("listFakeCredentials", "200"),
        ("/fake/credentials/{platform}", "post"): ("updateFakeCredential", "200"),
    }
    for (path, method), (operation_id, success_status) in expected.items():
        formal_operation = formal["paths"][path][method]
        runtime_operation = runtime["paths"][f"/api/v1{path}"][method]
        assert formal_operation["operationId"] == operation_id
        assert runtime_operation["operationId"] == operation_id
        assert success_status in formal_operation["responses"]
        assert success_status in runtime_operation["responses"]

    assert (
        formal["paths"]["/stream"]["get"]["responses"]["200"]["content"]["text/event-stream"][
            "schema"
        ]["type"]
        == "string"
    )
    assert (
        runtime["paths"]["/api/v1/stream"]["get"]["responses"]["200"]["content"][
            "text/event-stream"
        ]["schema"]["type"]
        == "string"
    )


def test_main_fastapi_schema_matches_formal_session_system_contract() -> None:
    formal = _formal_openapi()
    runtime = create_app().openapi()
    expected = {
        ("/health", "get"): ("getHealth", "Health"),
        ("/session", "get"): ("getSession", "Session"),
        ("/session/login", "post"): ("login", "Session"),
        ("/session/logout", "post"): ("logout", "Ack"),
    }

    assert runtime["openapi"] == "3.1.1"
    assert runtime["security"] == formal["security"] == [{"sessionCookie": []}]
    assert runtime["components"]["securitySchemes"]["sessionCookie"] == {
        "type": "apiKey",
        "in": "cookie",
        "name": "finintel_session",
    }

    for (path, method), (operation_id, response_schema) in expected.items():
        formal_operation = formal["paths"][path][method]
        runtime_operation = runtime["paths"][f"/api/v1{path}"][method]
        assert formal_operation["operationId"] == runtime_operation["operationId"] == operation_id
        assert formal_operation.get("security") == runtime_operation.get("security")
        assert (
            formal_operation["responses"]["200"]["content"]["application/json"]["schema"]["$ref"]
            == (
                runtime_operation["responses"]["200"]["content"]["application/json"]["schema"][
                    "$ref"
                ]
            )
            == f"#/components/schemas/{response_schema}"
        )


def test_main_runtime_dtos_validate_against_formal_contract() -> None:
    _validate_formal(
        "Session",
        Session(
            authenticated=True,
            password_required=False,
            csrf_token="csrf-token",
        ).model_dump(mode="json"),
    )
    _validate_formal("Login", Login(password="local-secret").model_dump(mode="json"))
    _validate_formal("Ack", Ack().model_dump(mode="json"))
    _validate_formal(
        "Health",
        Health(
            status="ok",
            components=[{"name": "liveness", "status": "ok"}],
            at=datetime(2026, 12, 14, tzinfo=UTC),
        ).model_dump(mode="json"),
    )


def test_runtime_task_and_attempt_dtos_validate_against_formal_contract() -> None:
    task = TaskDTO.model_validate(
        {
            "id": "00000000-0000-4000-8000-000000000101",
            "kind": "runtime.fake",
            "content_id": None,
            "state": "QUEUED",
            "control": "none",
            "reason": None,
            "progress": None,
            "attempt_no": 0,
            "available_at": "2026-12-14T00:00:00Z",
            "updated_at": "2026-12-14T00:00:00Z",
            "revision": 0,
            "result_version_ids": [],
            "result_resource_url": None,
            "missing_inputs": [],
            "cancel_allowed": True,
        }
    )
    attempt = AttemptDTO.model_validate(
        {
            "id": "00000000-0000-4000-8000-000000000102",
            "attempt_no": 1,
            "state": "FAILED",
            "started_at": "2026-12-14T00:00:00Z",
            "ended_at": "2026-12-14T00:00:01Z",
            "error_code": "FAKE_FAILURE",
        }
    )
    _validate_formal("Task", task.model_dump(mode="json"))
    _validate_formal("Attempt", attempt.model_dump(mode="json"))


def test_fake_credential_page_matches_formal_contract() -> None:
    payload = FakeCredentialPage.model_validate(
        {
            "items": [
                {
                    "platform": "bilibili",
                    "state": "valid",
                    "checked_at": "2026-12-14T00:00:00Z",
                    "display_name": "Fake B站测试账号",
                    "reusable": True,
                    "requires_scan": False,
                    "error_code": None,
                },
                {
                    "platform": "douyin",
                    "state": "expired",
                    "checked_at": "2026-12-14T00:00:00Z",
                    "display_name": "Fake 抖音测试账号",
                    "reusable": False,
                    "requires_scan": True,
                    "error_code": "AUTH_EXPIRED",
                },
            ],
            "next_cursor": None,
        }
    )
    _validate_formal("CredentialPage", payload.model_dump(mode="json"))


def test_chat_tariff_runtime_values_match_formal_contract() -> None:
    tariff = ChatTokenTariff.model_validate(
        {
            "effective_from": "2026-12-01T00:00:00+08:00",
            "timezone": "Asia/Shanghai",
            "peak_weekdays": [1, 2, 3, 4, 5],
            "peak_windows": [
                {"start": "09:00", "end": "12:00"},
                {"start": "14:00", "end": "18:00"},
            ],
            "public_holidays": ["2026-10-01"],
            "peak": {
                "cache_hit_input_per_million": "0.04",
                "cache_miss_input_per_million": "2",
                "output_per_million": "8",
            },
            "off_peak": {
                "cache_hit_input_per_million": "0.02",
                "cache_miss_input_per_million": "1",
                "output_per_million": "4",
            },
        }
    )
    values = RuntimeServiceValues(
        endpoint="https://api.deepseek.com/chat/completions",
        model_id="deepseek-flash",
        price_version="deepseek-2026-12-23",
        input_per_million="2",
        output_per_million="8",
        tariff=tariff,
    )
    _validate_formal("ExternalRuntimeServiceValues", values.model_dump(mode="json"))


def test_auth_failure_allowlist_and_legacy_session() -> None:
    schema = _formal_openapi()["components"]["schemas"]["AuthSession"]
    assert set(schema["properties"]["failure_code"]["enum"]) == {code.value for code in ScanFailure}
    validator = Draft202012Validator(schema, format_checker=FormatChecker())
    sample = schema["examples"][0]
    validator.validate(sample)
    for code in ScanFailure:
        view = AuthView.model_validate({**sample, "failure_code": code.value})
        payload = view.model_dump(mode="json")
        validator.validate(payload)
        assert payload["failure_code"] == code.value
        assert public_failure("douyin", "failed", code.value) == code
        assert public_failure("bilibili", "failed", code.value) is None
        assert public_failure("douyin", "pending", code.value) is None
    for private in ("SCAN_PAGE", "SCAN_VERIFY", "unexpected private detail", None):
        assert public_failure("douyin", "failed", private) is None
    legacy = {key: value for key, value in sample.items() if key != "failure_code"}
    payload = AuthView.model_validate(legacy).model_dump(mode="json")
    assert "failure_code" not in payload
    validator.validate(payload)
