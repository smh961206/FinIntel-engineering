"""Fenced publication of validated AI proposals as immutable document versions."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import func, select

from finintel.ai.errors import ResultVersionConflict, StaleResult
from finintel.ai.models import AgentOutcomeKind, AgentRunOutcome, AgentRunState
from finintel.ai.strict_json import strict_dumps
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    Task,
    TaskAttempt,
    VersionCitation,
    VersionInput,
)
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic, ResourcePayload
from finintel.runtime.service import ClaimedAttempt
from finintel.runtime.states import AttemptState, TaskControl, TaskState

IMMUTABLE_SOURCE_DOCUMENT_KINDS = frozenset({"raw_asr", "platform_caption", "raw_ocr", "article"})


@dataclass(frozen=True, slots=True)
class PublishedResult:
    document_id: uuid.UUID
    version_id: uuid.UUID
    revision: int
    agent_run_id: uuid.UUID


class AgentResultPublisher:
    """Promote only a validated proposal under the current attempt fence."""

    def __init__(self, database: Database, *, events: DomainEventWriter | None = None) -> None:
        self.database = database
        self.events = events or DomainEventWriter()

    async def publish(
        self,
        *,
        claim: ClaimedAttempt,
        result: AgentRunOutcome,
        document_id: uuid.UUID,
        expected_current_version_id: uuid.UUID | None,
        input_version_roles: dict[uuid.UUID, str] | None = None,
        anchor_ids: tuple[uuid.UUID, ...] = (),
        change_reason: str,
    ) -> PublishedResult:
        if result.kind is not AgentOutcomeKind.VALIDATED or result.output is None:
            raise StaleResult("only a fully validated result can be published")
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await uow.session.scalar(
                select(Task).where(Task.id == claim.task_id).with_for_update()
            )
            attempt = await uow.session.scalar(
                select(TaskAttempt)
                .where(
                    TaskAttempt.id == claim.attempt_id,
                    TaskAttempt.task_id == claim.task_id,
                )
                .with_for_update()
            )
            run = await uow.session.scalar(
                select(AgentRun).where(AgentRun.id == result.trace.agent_run_id).with_for_update()
            )
            if task is None or attempt is None or run is None:
                raise StaleResult("task, attempt or agent run no longer exists")
            if run.task_attempt_id != attempt.id or run.state != AgentRunState.VALIDATED.value:
                raise StaleResult("agent run is not a validated result for this attempt")
            if (
                task.state != TaskState.RUNNING.value
                or task.control != TaskControl.NONE.value
                or task.dispatch_generation != claim.dispatch_generation
                or attempt.state != AttemptState.RUNNING.value
                or attempt.fence != claim.fence
            ):
                raise StaleResult("the result no longer owns the current task attempt authority")
            latest_fence = await uow.session.scalar(
                select(func.max(TaskAttempt.fence)).where(TaskAttempt.task_id == task.id)
            )
            if latest_fence != claim.fence:
                raise StaleResult("a newer attempt fence already exists")
            lease_valid = await uow.session.scalar(
                select(
                    func.clock_timestamp() < func.coalesce(TaskAttempt.lease_expires_at, func.now())
                )
                .select_from(TaskAttempt)
                .where(TaskAttempt.id == attempt.id)
            )
            if not lease_valid:
                raise StaleResult("the result attempt lease has expired")
            document = await uow.session.scalar(
                select(Document).where(Document.id == document_id).with_for_update()
            )
            if document is None:
                raise ResultVersionConflict("target document does not exist")
            if document.kind in IMMUTABLE_SOURCE_DOCUMENT_KINDS:
                raise ResultVersionConflict(
                    f"AI results cannot overwrite immutable source document kind {document.kind}"
                )
            if document.current_version_id != expected_current_version_id:
                raise ResultVersionConflict("target document changed after the AI input was frozen")
            revision = (
                int(
                    await uow.session.scalar(
                        select(func.coalesce(func.max(DocumentVersion.revision), 0)).where(
                            DocumentVersion.document_id == document.id
                        )
                    )
                    or 0
                )
                + 1
            )
            schema_id = result.schema_id or str(run.input_manifest.get("schema_id", "unknown"))
            version = DocumentVersion(
                document_id=document.id,
                revision=revision,
                parent_version_id=document.current_version_id,
                origin="ai",
                body=strict_dumps(result.output),
                payload=result.output,
                schema_version=schema_id,
                input_hash=str(run.input_manifest.get("envelope_hash", "")),
                agent_run_id=run.id,
                change_reason=change_reason,
            )
            uow.session.add(version)
            await uow.session.flush()
            for input_version_id, role in (input_version_roles or {}).items():
                if input_version_id == version.id:
                    raise ResultVersionConflict("a result cannot use itself as an input")
                uow.session.add(
                    VersionInput(
                        version_id=version.id,
                        input_version_id=input_version_id,
                        role=role,
                    )
                )
            for position, anchor_id in enumerate(dict.fromkeys(anchor_ids)):
                uow.session.add(
                    VersionCitation(
                        version_id=version.id,
                        anchor_id=anchor_id,
                        position=position,
                    )
                )
            document.current_version_id = version.id
            await uow.session.flush()
            await self.events.append(
                uow.session,
                topic=EventTopic.DOCUMENT_UPDATED,
                object_id=document.id,
                payload=ResourcePayload(
                    resource_id=document.id,
                    revision=revision,
                    version_id=version.id,
                ).model_dump(mode="json"),
            )
            await uow.commit()
            return PublishedResult(
                document_id=document.id,
                version_id=version.id,
                revision=revision,
                agent_run_id=run.id,
            )


def result_manifest(
    result: AgentRunOutcome,
    *,
    published: PublishedResult | None = None,
) -> dict[str, object]:
    manifest: dict[str, object] = {
        "agent_run_id": str(result.trace.agent_run_id),
        "agent_outcome": result.kind.value,
        "rounds": result.trace.rounds,
        "tool_calls": result.trace.tool_calls,
        "repair_attempts": result.trace.repair_attempts,
        "token_usage": result.trace.token_usage.model_dump(mode="json"),
        "reservation_ids": [str(item) for item in result.trace.reservation_ids],
        "tool_call_ids": [str(item) for item in result.trace.tool_call_ids],
        "prompt_version_ids": [str(item) for item in result.trace.prompt_version_ids],
        "simulated_cost": result.trace.simulated_cost,
        "cost_unknown": result.trace.cost_unknown,
        "missing_inputs": list(result.limitations),
        "result_version_ids": [str(published.version_id)] if published is not None else [],
        "reason": result.reason,
        "completed_at": datetime.now(UTC).isoformat(),
    }
    if published is not None:
        manifest["result_resource_url"] = f"/api/v1/documents/{published.document_id}"
    return manifest


__all__ = [
    "IMMUTABLE_SOURCE_DOCUMENT_KINDS",
    "AgentResultPublisher",
    "PublishedResult",
    "result_manifest",
]
