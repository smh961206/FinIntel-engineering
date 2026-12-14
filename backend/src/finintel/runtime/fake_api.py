"""Fake-only task creation and control harness for Compose integration tests."""

from __future__ import annotations

import hashlib
import json
import uuid
from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from finintel.runtime.api import Dependency
from finintel.runtime.errors import IdempotencyConflict
from finintel.runtime.models import Ack, TaskDTO
from finintel.runtime.service import TaskDraft, TaskRuntime


class FakeMode(StrEnum):
    SUCCESS = "success"
    PARTIAL_SUCCESS = "partial_success"
    TRANSIENT_FAILURE = "transient_failure"
    TERMINAL_FAILURE = "terminal_failure"


class FakeTaskWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    work_ms: int = Field(default=100, ge=0, le=600_000)
    steps: int = Field(default=1, ge=1, le=1000)
    mode: FakeMode = FakeMode.SUCCESS


class FakeTaskAccepted(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: uuid.UUID
    state: str
    status_url: str


def build_fake_task_router(
    runtime: TaskRuntime,
    *,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(tags=["fake-test-harness"])
    write_auth = [Depends(require_session), Depends(require_csrf)]

    @router.post(
        "/fake/tasks",
        response_model=FakeTaskAccepted,
        status_code=202,
        operation_id="createFakeTask",
        dependencies=write_auth,
    )
    async def create_fake_task(
        body: FakeTaskWrite,
        x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1)],
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=128),
        ],
    ) -> JSONResponse:
        del x_csrf_token
        digest = hashlib.sha256(
            json.dumps(
                body.model_dump(mode="json"),
                separators=(",", ":"),
                sort_keys=True,
            ).encode()
        ).hexdigest()
        view = await runtime.create_task(
            TaskDraft(
                kind="runtime.fake",
                queue="batch_analysis",
                workflow_key="fake.compose",
                workflow_version="1",
                scope_key=idempotency_key,
                node_id="fake.e2e",
                semantic_inputs={"request_key": idempotency_key},
                config_signature="fake-compose-v1",
                input_manifest={
                    "request_digest": digest,
                    "fake_work_ms": body.work_ms,
                    "fake_steps": body.steps,
                    "fake_mode": body.mode.value,
                },
                external_side_effects=False,
                handler="fake",
            )
        )
        existing_digest = view.task.input_manifest.get("request_digest")
        if existing_digest != digest:
            raise IdempotencyConflict(
                "the idempotency key was already used for a different fake task"
            )
        status_url = f"/api/v1/tasks/{view.task.id}"
        return JSONResponse(
            status_code=202,
            content={
                "task_id": str(view.task.id),
                "state": view.task.state,
                "status_url": status_url,
            },
            headers={"Location": status_url},
        )

    @router.post(
        "/fake/tasks/{id}/pause",
        response_model=Ack,
        dependencies=write_auth,
    )
    async def pause_fake_task(
        id: uuid.UUID,
        x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1)],
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=128),
        ],
    ) -> Ack:
        del x_csrf_token, idempotency_key
        await runtime.request_pause(id, reason="fake_pause")
        return Ack()

    @router.post(
        "/fake/tasks/{id}/resume",
        response_model=TaskDTO,
        dependencies=write_auth,
    )
    async def resume_fake_task(
        id: uuid.UUID,
        x_csrf_token: Annotated[str, Header(alias="X-CSRF-Token", min_length=1)],
        idempotency_key: Annotated[
            str,
            Header(alias="Idempotency-Key", min_length=1, max_length=128),
        ],
    ) -> TaskDTO:
        del x_csrf_token, idempotency_key
        return (await runtime.resume(id)).dto()

    return router


__all__ = [
    "FakeMode",
    "FakeTaskAccepted",
    "FakeTaskWrite",
    "build_fake_task_router",
]
