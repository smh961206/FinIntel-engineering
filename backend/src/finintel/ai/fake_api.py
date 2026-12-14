"""Fake-only browser harness that exercises the formal Agent Runtime."""

from __future__ import annotations

import hashlib
import json
import uuid
from datetime import UTC, datetime
from enum import StrEnum
from typing import Annotated

from fastapi import APIRouter, Depends, Header
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from finintel.ai.models import (
    AgentLimits,
    AgentRequest,
    ApprovalSet,
    PromptAnchor,
    PromptEnvelope,
    RunMode,
)
from finintel.db.models import Document
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.api import Dependency
from finintel.runtime.errors import IdempotencyConflict
from finintel.runtime.fake_api import FakeTaskAccepted
from finintel.runtime.service import TaskDraft, TaskRuntime


class FakeAIScenario(StrEnum):
    SUCCESS = "success"
    BUDGET_EXHAUSTED = "budget_exhausted"
    UNKNOWN_COST = "unknown_cost"


class FakeAITaskWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str = Field(
        default="总结 Fake 知识库中的示例观点。",
        min_length=1,
        max_length=500,
    )
    scenario: FakeAIScenario = FakeAIScenario.SUCCESS


def build_fake_ai_task_router(
    runtime: TaskRuntime,
    database: Database,
    *,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(tags=["fake-test-harness"])
    write_auth = [Depends(require_session), Depends(require_csrf)]

    @router.post(
        "/fake/ai-tasks",
        response_model=FakeTaskAccepted,
        status_code=202,
        operation_id="createFakeAITask",
        dependencies=write_auth,
    )
    async def create_fake_ai_task(
        body: FakeAITaskWrite,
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
        document_id = uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"finintel-fake-ai:{idempotency_key}",
        )
        await _ensure_answer_document(database, document_id)
        agent_request = _agent_request(body, document_id=document_id)
        handler = "ai_unknown" if body.scenario is FakeAIScenario.UNKNOWN_COST else "ai"
        view = await runtime.create_task(
            TaskDraft(
                kind="ai.fake",
                queue="batch_analysis",
                workflow_key="fake.ai",
                workflow_version="1",
                scope_key=idempotency_key,
                node_id="fake.ai.e2e",
                semantic_inputs={
                    "task_code": agent_request.task_code,
                    "scenario": body.scenario.value,
                    "question_hash": hashlib.sha256(body.question.encode()).hexdigest(),
                },
                config_signature="fake-ai-compose-v1",
                input_manifest={
                    "request_digest": digest,
                    "agent_request": agent_request.model_dump(mode="json"),
                    "result_document_id": str(document_id),
                    "expected_current_version_id": None,
                    "external_side_effects": True,
                },
                external_side_effects=True,
                handler=handler,
            )
        )
        if view.task.input_manifest.get("request_digest") != digest:
            raise IdempotencyConflict(
                "the idempotency key was already used for a different AI fake task"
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

    return router


async def _ensure_answer_document(database: Database, document_id: uuid.UUID) -> None:
    async with UnitOfWork(database.session_factory) as uow:
        if await uow.session.get(Document, document_id) is None:
            uow.session.add(Document(id=document_id, kind="answer"))
            await uow.flush()
        await uow.commit()


def _agent_request(
    body: FakeAITaskWrite,
    *,
    document_id: uuid.UUID,
) -> AgentRequest:
    answer = {
        "sections": [
            {
                "heading": "Fake 知识库结果",
                "text": f"{body.question} 这是确定性 Fake 输出，不代表真实财经事实。",
                "anchor_refs": ["a1"],
                "evidence_refs": [],
                "kind": "ai_analysis",
            }
        ],
        "limitations": ["Fake Provider/Tool 输出，仅用于 M0 集成验收。"],
        "followups": [],
    }
    outputs: tuple[dict[str, object] | str, ...] = (
        {
            "decision": "tool",
            "tool_name": "calculate",
            "arguments": {
                "operation": "sum",
                "input_refs": ["a1", "a2"],
                "options": {
                    "baseline": None,
                    "method": "arithmetic",
                    "rule_ref": None,
                },
            },
        },
        {"decision": "final", "output": answer},
    )
    limit_values: dict[str, object] = {
        "max_rounds": 4,
        "max_tool_calls": 2,
        "max_input_tokens": 30_000,
        "max_output_tokens": 2500,
        "max_total_tokens": 80_000,
        "deadline_seconds": 20,
        "max_repairs": 1,
    }
    if body.scenario is FakeAIScenario.BUDGET_EXHAUSTED:
        limit_values.update(
            {
                "max_output_tokens": 1_000_000,
                "max_total_tokens": 1_100_000,
            }
        )
    now = datetime.now(UTC)
    return AgentRequest(
        task_code="PT-020",
        model_role="fast",
        mode=RunMode.KNOWLEDGE,
        envelope=PromptEnvelope(
            task_code="PT-020",
            mode=RunMode.KNOWLEDGE,
            as_of=now,
            knowledge_cutoff=now,
            payload={
                "question": body.question,
                "retrieval_results": [],
                "result_document_id": str(document_id),
            },
            anchors=(
                PromptAnchor(
                    ref="a1",
                    text="起始值100",
                    location={"start_ms": 0, "end_ms": 10},
                ),
                PromptAnchor(
                    ref="a2",
                    text="结束值110",
                    location={"start_ms": 10, "end_ms": 20},
                ),
            ),
        ),
        limits=AgentLimits.model_validate(limit_values),
        approvals=ApprovalSet(
            task_allowed_tools=frozenset({"calculate"}),
            user_authorized_tools=frozenset({"calculate"}),
            provider_capabilities=frozenset({"knowledge", "compute"}),
        ),
        fake_chat_outputs=outputs,
        extra_metadata={"ref_values": {"a1": "100", "a2": "110"}},
    )


__all__ = [
    "FakeAIScenario",
    "FakeAITaskWrite",
    "build_fake_ai_task_router",
]
