"""TaskWorker adapter for the bounded AI runtime."""

from __future__ import annotations

import uuid

from finintel.ai.models import AgentOutcomeKind, AgentRequest, AgentRunOutcome
from finintel.ai.results import AgentResultPublisher, PublishedResult, result_manifest
from finintel.ai.runtime import AgentRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.worker import (
    ExecutionContext,
    ExecutionOutcome,
    LeaseRevoked,
    WorkerExecutionError,
)


class AgentTaskHandler:
    def __init__(
        self,
        runtime: AgentRuntime,
        publisher: AgentResultPublisher,
    ) -> None:
        self.runtime = runtime
        self.publisher = publisher

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        raw_request = context.manifest.get("agent_request")
        if not isinstance(raw_request, dict):
            raise WorkerExecutionError(
                "AGENT_REQUEST_MISSING",
                "task manifest has no frozen agent_request",
                retryable=False,
                side_effect_state="none",
            )
        try:
            request = AgentRequest.model_validate(raw_request)
        except Exception as error:
            raise WorkerExecutionError(
                "AGENT_REQUEST_INVALID",
                f"frozen agent_request is invalid: {error}",
                retryable=False,
                side_effect_state="none",
            ) from error

        async def authority_check() -> None:
            context.lease.check()

        result = await self.runtime.run(
            request,
            context.claim,
            authority_check=authority_check,
        )
        if result.kind is AgentOutcomeKind.WAITING_BUDGET:
            return ExecutionOutcome(
                state=TaskState.WAITING_BUDGET,
                result_manifest={
                    **result_manifest(result),
                    "wait_reason": result.reason or "budget_waiting",
                },
            )
        if result.kind is AgentOutcomeKind.WAITING_AUTH:
            return ExecutionOutcome(
                state=TaskState.WAITING_AUTH,
                result_manifest={
                    **result_manifest(result),
                    "wait_reason": result.reason or "authorization_waiting",
                },
            )
        if result.kind is AgentOutcomeKind.CANCELLED:
            raise LeaseRevoked(result.reason or "agent_cancelled")
        if result.kind is AgentOutcomeKind.UNKNOWN_EXTERNAL:
            raise WorkerExecutionError(
                "AGENT_UNKNOWN_EXTERNAL_EFFECT",
                result.reason or "external provider outcome is unknown",
                retryable=True,
                side_effect_state="unknown",
            )
        if result.kind is AgentOutcomeKind.RETRYABLE_FAILURE:
            raise WorkerExecutionError(
                "AGENT_RETRYABLE_FAILURE",
                result.reason or "agent call failed before a known side effect",
                retryable=True,
                side_effect_state="not_sent",
            )
        if result.kind is AgentOutcomeKind.FAILURE:
            raise WorkerExecutionError(
                "AGENT_FAILED",
                result.reason or "agent failed validation",
                retryable=False,
                side_effect_state="not_sent",
            )
        if result.kind is AgentOutcomeKind.PARTIAL:
            return ExecutionOutcome(
                state=TaskState.PARTIAL_SUCCESS,
                result_manifest=result_manifest(result),
            )

        published = await self._publish_if_configured(context.manifest, result, context)
        return ExecutionOutcome(
            state=TaskState.SUCCESS,
            result_manifest=result_manifest(result, published=published),
        )

    async def _publish_if_configured(
        self,
        manifest: dict[str, object],
        result: AgentRunOutcome,
        context: ExecutionContext,
    ) -> PublishedResult:
        raw_document_id = manifest.get("result_document_id")
        if not isinstance(raw_document_id, str):
            raise WorkerExecutionError(
                "AGENT_RESULT_TARGET_REQUIRED",
                "validated AI output has no result_document_id",
                retryable=False,
                side_effect_state="not_sent",
            )
        raw_expected = manifest.get("expected_current_version_id")
        expected = uuid.UUID(raw_expected) if isinstance(raw_expected, str) else None
        roles = _input_roles(manifest.get("input_version_roles"))
        anchor_ids = _uuid_tuple(manifest.get("anchor_ids"))
        return await self.publisher.publish(
            claim=context.claim,
            result=result,
            document_id=uuid.UUID(raw_document_id),
            expected_current_version_id=expected,
            input_version_roles=roles,
            anchor_ids=anchor_ids,
            change_reason=f"AI validated result for {result.trace.agent_run_id}",
        )


def _input_roles(value: object) -> dict[uuid.UUID, str]:
    if not isinstance(value, dict):
        return {}
    result: dict[uuid.UUID, str] = {}
    for raw_id, raw_role in value.items():
        if isinstance(raw_id, str) and isinstance(raw_role, str):
            result[uuid.UUID(raw_id)] = raw_role
    return result


def _uuid_tuple(value: object) -> tuple[uuid.UUID, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(uuid.UUID(item) for item in value if isinstance(item, str))


__all__ = ["AgentTaskHandler"]
