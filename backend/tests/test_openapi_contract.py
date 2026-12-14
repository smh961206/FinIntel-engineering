from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import yaml
from fastapi import FastAPI
from jsonschema import Draft202012Validator, FormatChecker
from openapi_spec_validator import validate

from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.api import build_event_router, build_task_router
from finintel.runtime.config import load_runtime_config
from finintel.runtime.fake_api import build_fake_task_router
from finintel.runtime.models import AttemptDTO, TaskDTO
from finintel.runtime.service import TaskRuntime

ROOT = Path(__file__).resolve().parents[2]


async def _allow() -> None:
    return None


def _formal_openapi() -> dict[str, Any]:
    document = yaml.safe_load((ROOT / "openapi.yaml").read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise AssertionError("openapi.yaml must contain an object")
    validate(document, base_uri=(ROOT / "openapi.yaml").as_uri())
    return cast(dict[str, Any], document)


def _runtime_openapi() -> dict[str, Any]:
    config = load_runtime_config(ROOT)
    database = Database(
        DatabaseSettings(dsn="postgresql+psycopg://contract:contract@127.0.0.1/contract")
    )
    runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
    app = FastAPI()
    app.include_router(
        build_task_router(runtime, require_session=_allow, require_csrf=_allow),
        prefix="/api/v1",
    )
    app.include_router(
        build_event_router(database, require_session=_allow),
        prefix="/api/v1",
    )
    app.include_router(
        build_fake_task_router(runtime, require_session=_allow, require_csrf=_allow),
        prefix="/api/v1",
    )
    return app.openapi()


def _validate_formal(schema_name: str, payload: dict[str, Any]) -> None:
    document = _formal_openapi()
    schema = {
        "$ref": f"#/components/schemas/{schema_name}",
        "components": document["components"],
    }
    Draft202012Validator(schema, format_checker=FormatChecker()).validate(payload)


def test_formal_openapi_311_is_valid_and_matches_implemented_operations() -> None:
    formal = _formal_openapi()
    runtime = _runtime_openapi()
    expected = {
        ("/tasks", "get"): ("listTasks", "200"),
        ("/tasks/{id}", "get"): ("getTasksItem", "200"),
        ("/tasks/{id}/attempts", "get"): ("listAttempts", "200"),
        ("/tasks/{id}/pause", "post"): ("pauseTask", "200"),
        ("/tasks/{id}/resume", "post"): ("resumeTask", "200"),
        ("/tasks/{id}/cancel", "post"): ("cancelTask", "200"),
        ("/tasks/{id}/rerun", "post"): ("rerunTask", "202"),
        ("/snapshot", "get"): ("getSnapshot", "200"),
        ("/stream", "get"): ("streamEvents", "200"),
        ("/fake/tasks", "post"): ("createFakeTask", "202"),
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
