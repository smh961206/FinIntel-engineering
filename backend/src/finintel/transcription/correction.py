"""校对任务仅回放内部样本。发布时重新检查原稿、校对版本和锚点。"""

from datetime import UTC, datetime
from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import (
    AgentLimits,
    AgentOutcomeKind,
    AgentRequest,
    ApprovalSet,
    PromptAnchor,
    PromptEnvelope,
    RunMode,
)
from finintel.ai.providers import FakeProvider
from finintel.ai.resources import canonical_sha256
from finintel.ai.runtime import AgentRuntime
from finintel.db.models import (
    Document,
    DocumentVersion,
    SourceAnchor,
    Task,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)
from finintel.runtime.models import EventTopic, TranscriptPayload
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError


class CorrectionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    segment_id: UUID
    raw_version_id: UUID
    base_version_id: UUID | None = None
    anchor_id: UUID


class Correction(CorrectionInput):
    task_code: Literal["PT-001", "PT-002"]
    output: dict[str, Any]


def correction_draft(content_id: UUID, spec: Correction) -> TaskDraft:
    return TaskDraft(
        kind="live_segment.correct",
        queue="realtime_analysis",
        workflow_key="live_segment",
        workflow_version="0.5",
        scope_key=str(spec.segment_id),
        node_id="correct",
        content_id=content_id,
        handler="live_correct",
        semantic_inputs={"content_id": str(content_id), "correction": spec.model_dump(mode="json")},
        config_signature=f"{spec.task_code}:1.0.0:fake-v1",
    )


async def _snapshot(
    db: AsyncSession,
    content_id: UUID,
    spec: CorrectionInput,
    *,
    lock: bool,
    allow_calibrated: bool = False,
) -> tuple[TranscriptSegment, DocumentVersion, Document | None, DocumentVersion | None]:
    line = await db.get(TranscriptSegment, spec.segment_id, with_for_update=lock)
    if not line or line.content_id != content_id:
        raise ValueError("原稿归属不符")
    raw_doc = await db.get(Document, line.raw_document_id, with_for_update=lock)
    raw = await db.get(DocumentVersion, spec.raw_version_id)
    anchor = await db.get(SourceAnchor, spec.anchor_id)
    if (
        not raw_doc
        or raw_doc.state != "active"
        or raw_doc.kind != "raw_asr"
        or raw_doc.content_id != content_id
        or raw_doc.current_version_id != spec.raw_version_id
        or not raw
        or raw.document_id != raw_doc.id
        or not anchor
        or anchor.source_version_id != raw.id
        or anchor.quote_text != raw.body
        or anchor.precision != line.precision
        or (anchor.part_no, anchor.start_ms, anchor.end_ms)
        != (line.part_no, line.start_ms, line.end_ms)
    ):
        raise ValueError("证据不属于该分片或原文已变化")
    if not line.corrected_document_id:
        if spec.base_version_id is not None:
            raise ValueError("缺少指定基线")
        return line, raw, None, None
    doc = await db.get(Document, line.corrected_document_id, with_for_update=lock)
    if (
        not doc
        or doc.content_id != content_id
        or doc.state != "active"
        or doc.kind != "transcript"
        or not spec.base_version_id
        or doc.current_version_id != spec.base_version_id
    ):
        raise ValueError("校对版本已变化")
    base = await db.get(DocumentVersion, spec.base_version_id)
    if not base or base.document_id != doc.id:
        raise ValueError("不可自动覆盖不兼容版本")
    if base.origin != "ai":
        local_noop = (
            allow_calibrated
            and base.origin == "system"
            and base.parent_version_id is None
            and base.schema_version == "transcript-correction.v1"
            and base.payload.get("local_noop") is True
            and base.agent_run_id is None
        )
        parent = (
            await db.get(DocumentVersion, base.parent_version_id)
            if allow_calibrated and base.origin == "system" and base.parent_version_id
            else None
        )
        if not local_noop and not (
            parent
            and parent.origin == "ai"
            and parent.document_id == doc.id
            and parent.schema_version == base.schema_version == "transcript-correction.v1"
            and parent.body == base.body
            and parent.payload == base.payload
            and parent.agent_run_id
            and base.agent_run_id is None
        ):
            raise ValueError("不可自动覆盖人工或不兼容版本")
    source = await db.get(VersionInput, (base.id, raw.id, "raw_asr"))
    citation = await db.get(VersionCitation, (base.id, 0))
    if not source or not citation or citation.anchor_id != spec.anchor_id:
        raise ValueError("校对基线与原稿证据不匹配")
    return line, raw, doc, base


def _request(
    spec: Correction, line: TranscriptSegment, raw: DocumentVersion, base: DocumentVersion | None
) -> AgentRequest:
    inputs = (raw.id,) if not base else (raw.id, base.id)
    segment = {
        "segment_ref": str(line.id),
        "raw_text": raw.body,
        "anchor_refs": [str(spec.anchor_id)],
    }
    if base:
        segment["previous_correction"] = base.body
    envelope = PromptEnvelope(
        task_code=spec.task_code,
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        payload={"segment_refs": [str(line.id)], "segments": [segment]},
        anchors=(
            PromptAnchor(
                ref=str(spec.anchor_id),
                text=raw.body,
                location={
                    "part_no": line.part_no,
                    "start_ms": line.start_ms,
                    "end_ms": line.end_ms,
                },
            ),
        ),
    )
    return AgentRequest(
        task_code=spec.task_code,
        mode=RunMode.PIPELINE,
        model_role="fast",
        envelope=envelope,
        input_version_ids=inputs,
        limits=AgentLimits(max_rounds=1),
        approvals=ApprovalSet(
            task_allowed_tools=frozenset(),
            user_authorized_tools=frozenset(),
            provider_capabilities=frozenset(),
        ),
        fake_chat_outputs=({"decision": "final", "output": spec.output},),
    )


class CorrectionHandler:
    def __init__(self, runtime: AgentRuntime) -> None:
        self.runtime = runtime

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        context.lease.check()
        try:
            registration = self.runtime.providers.registration_for_role("fast")
            if (
                type(registration.provider) is not FakeProvider
                or registration.provider_name != "fake"
                or context.task_kind != "live_segment.correct"
            ):
                raise ValueError("只允许离线校对")
            data = context.manifest["semantic_inputs"]
            if not isinstance(data, dict):
                raise ValueError("缺少校对输入")
            spec = Correction.model_validate(data["correction"])
            content_id = UUID(data["content_id"])
            task = await context.runtime.get_task(context.claim.task_id)
            if task.task.content_id != content_id:
                raise ValueError("校对任务归属错误")
            async with self.runtime.database.session() as db:
                line, raw, _, base = await _snapshot(db, content_id, spec, lock=False)
                request = _request(spec, line, raw, base)
        except (ValueError, KeyError, TypeError, AttributeError) as exc:
            raise WorkerExecutionError(
                "INVALID_CORRECTION_INPUT",
                "校对基线或输入已失效",
                retryable=False,
                side_effect_state="none",
            ) from exc

        async def check() -> None:
            context.lease.check()

        result = await self.runtime.run(request, context.claim, authority_check=check)
        if result.kind == AgentOutcomeKind.WAITING_BUDGET:
            return ExecutionOutcome(TaskState.WAITING_BUDGET, {"wait_reason": "budget_waiting"})
        if (
            result.kind != AgentOutcomeKind.VALIDATED
            or not result.output
            or not result.trace.simulated_cost
        ):
            raise WorkerExecutionError(
                "CORRECTION_FAILED",
                "校对结果未通过验证",
                retryable=result.kind == AgentOutcomeKind.RETRYABLE_FAILURE,
                side_effect_state="unknown" if result.trace.cost_unknown else "none",
            )
        output = result.output["segments"][0]

        async def publish(db: AsyncSession, task: Task) -> dict[str, object]:
            if task.content_id != content_id or task.input_manifest != context.manifest:
                raise ValueError("校对任务输入已变化")
            line, raw, doc, base = await _snapshot(db, content_id, spec, lock=True)
            if doc is None:
                doc = Document(content_id=content_id, kind="transcript")
                db.add(doc)
                await db.flush()
                line.corrected_document_id = doc.id
            version = DocumentVersion(
                document_id=doc.id,
                revision=base.revision + 1 if base else 1,
                parent_version_id=spec.base_version_id,
                origin="ai",
                body=output["corrected_text"],
                payload={"task_code": spec.task_code, "simulated": True, "segment": output},
                input_hash=canonical_sha256(data),
                schema_version="transcript-correction.v1",
                agent_run_id=result.trace.agent_run_id,
                change_reason=f"{spec.task_code} 离线校对",
            )
            db.add(version)
            await db.flush()
            doc.current_version_id = version.id
            db.add(VersionInput(version_id=version.id, input_version_id=raw.id, role="raw_asr"))
            db.add(VersionCitation(version_id=version.id, anchor_id=spec.anchor_id, position=0))
            await db.flush()
            payload = TranscriptPayload(
                content_id=content_id,
                anchor_id=spec.anchor_id,
                version_id=version.id,
                start_ms=line.start_ms,
                end_ms=line.end_ms,
            )
            await context.runtime.events.append(
                db,
                topic=EventTopic.TRANSCRIPT_SEGMENT_CORRECTED,
                object_id=line.id,
                payload=payload.model_dump(mode="json"),
            )
            return {
                "result_version_ids": [str(version.id)],
                "anchor_id": str(spec.anchor_id),
                "simulated": True,
            }

        return ExecutionOutcome(TaskState.SUCCESS, {}, publish=publish)
