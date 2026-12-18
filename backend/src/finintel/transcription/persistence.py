"""封存音频的实时 ASR 任务。仅接入本机 Fake，真实网关仍关闭。"""

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.budget import BudgetService, BudgetWaiting
from finintel.ai.errors import AIError, FailureStage, ProviderCallError, ProviderPriceUnknown
from finintel.ai.models import AgentRunState, ASRResponse, ProviderCapability
from finintel.ai.providers import FakeProvider, ProviderRegistry
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    RecordingRun,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
)
from finintel.runtime.models import EventTopic, TranscriptPayload
from finintel.runtime.service import TaskDraft, TaskRuntime, TaskView
from finintel.runtime.states import TaskState
from finintel.runtime.worker import (
    ExecutionContext,
    ExecutionOutcome,
    LeaseRevoked,
    WorkerExecutionError,
)

from .audio import AudioSegment
from .checkpoint import DIGEST, receipt, stage


class Input(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    content_id: UUID
    artifact_id: UUID
    audio: AudioSegment
    sequence_no: int = Field(ge=0)
    signature: str


def _fake(providers: ProviderRegistry) -> tuple[FakeProvider, str]:
    registration = providers.registration(ProviderCapability.ASR)
    provider = registration.provider
    if type(provider) is not FakeProvider or registration.provider_name != "fake":
        raise ValueError("当前仅允许离线 Fake ASR")
    signature = ":".join(
        (
            "pcm16-v1",
            registration.provider_name,
            registration.model_id,
            registration.config_version,
            str(provider.settings.unit_cost),
            provider.settings.currency,
        )
    )
    return provider, signature


async def _media(db: AsyncSession, artifact_id: UUID, audio: AudioSegment) -> tuple[UUID, UUID]:
    row = (
        await db.execute(
            select(MediaArtifact.content_id, MediaSegment.id)
            .select_from(MediaArtifact)
            .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
            .join(MediaSegment, MediaSegment.artifact_id == MediaArtifact.id)
            .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
            .join(LiveSession, LiveSession.id == RecordingRun.session_id)
            .where(
                MediaArtifact.id == artifact_id,
                MediaArtifact.released_at.is_(None),
                MediaArtifact.content_id == LiveSession.content_id,
                MediaArtifact.part_no == 1,
                MediaBlob.state == "ready",
                MediaBlob.sha256 == audio.sha256,
                MediaBlob.size_bytes == 44 + 2 * audio.sample_count,
                MediaSegment.track == "audio",
                MediaSegment.run_id == audio.run_id,
                MediaSegment.sequence_no == audio.seq,
                MediaSegment.start_ms == audio.start_ms,
                MediaSegment.end_ms == audio.end_ms,
            )
        )
    ).one_or_none()
    if row is None:
        raise ValueError("音频与封存记录不符")
    return row[0], row[1]


async def enqueue_asr(
    runtime: TaskRuntime,
    providers: ProviderRegistry,
    *,
    artifact_id: UUID,
    audio: AudioSegment,
    sequence_no: int,
) -> TaskView:
    _, signature = _fake(providers)
    async with runtime.database.session() as db:
        content_id, _ = await _media(db, artifact_id, audio)
    spec = Input(
        content_id=content_id,
        artifact_id=artifact_id,
        audio=audio,
        sequence_no=sequence_no,
        signature=signature,
    )
    return await runtime.create_task(
        TaskDraft(
            kind="live_segment.asr",
            queue="realtime_asr",
            workflow_key="live_segment",
            workflow_version=runtime.config.dags.version if runtime.config else "0.5",
            scope_key=f"{content_id}:1:{sequence_no}",
            node_id="asr",
            semantic_inputs=spec.model_dump(mode="json"),
            config_signature=signature,
            content_id=content_id,
            handler="live_asr",
            hold_artifact_id=artifact_id,
            external_side_effects=True,
        )
    )


async def _authority(db: AsyncSession, spec: Input, task_id: UUID) -> tuple[MediaHold, UUID]:
    hold = await db.scalar(
        select(MediaHold)
        .where(
            MediaHold.task_id == task_id,
            MediaHold.reason == "asr",
            MediaHold.artifact_id == spec.artifact_id,
            MediaHold.released_at.is_(None),
        )
        .with_for_update()
    )
    if hold is None:
        raise ValueError("音频未受任务保护")
    content_id, segment_id = await _media(db, spec.artifact_id, spec.audio)
    if content_id != spec.content_id:
        raise ValueError("音频归属已变化")
    existing = await db.scalar(
        select(TranscriptSegment.id).where(
            TranscriptSegment.content_id == content_id,
            TranscriptSegment.part_no == 1,
            (TranscriptSegment.sequence_no == spec.sequence_no)
            | (TranscriptSegment.artifact_id == spec.artifact_id),
        )
    )
    if existing is not None:
        raise ValueError("原始识别已存在，禁止覆盖")
    return hold, segment_id


async def _publish(
    db: AsyncSession,
    task: Task,
    context: ExecutionContext,
    spec: Input,
    response: ASRResponse,
    run_id: UUID,
    ledger_id: UUID,
) -> dict[str, object]:
    if task.content_id != spec.content_id or task.input_manifest != context.manifest:
        raise ValueError("任务输入已变化")
    # 跨 run 的不同序号也不能抢占同一封存音频。
    await db.scalar(
        select(MediaArtifact.id).where(MediaArtifact.id == spec.artifact_id).with_for_update()
    )
    hold, segment_id = await _authority(db, spec, task.id)
    doc = Document(kind="raw_asr", content_id=spec.content_id)
    db.add(doc)
    await db.flush()
    version = DocumentVersion(
        document_id=doc.id,
        revision=1,
        origin="source",
        body=response.text,
        payload=response.model_dump(mode="json"),
        schema_version="raw_asr.v1",
        input_hash=spec.audio.sha256,
        agent_run_id=run_id,
    )
    db.add(version)
    await db.flush()
    doc.current_version_id = version.id
    audio = spec.audio
    anchor = SourceAnchor(
        source_version_id=version.id,
        artifact_id=spec.artifact_id,
        media_segment_id=segment_id,
        part_no=1,
        start_ms=audio.start_ms,
        end_ms=audio.end_ms,
        precision="SEGMENT",
        quote_text=response.text,
    )
    line = TranscriptSegment(
        content_id=spec.content_id,
        artifact_id=spec.artifact_id,
        raw_document_id=doc.id,
        part_no=1,
        sequence_no=spec.sequence_no,
        start_ms=audio.start_ms,
        end_ms=audio.end_ms,
        precision="SEGMENT",
    )
    db.add_all([anchor, line])
    hold.released_at = datetime.now(UTC)
    await db.flush()
    payload = TranscriptPayload(
        content_id=spec.content_id,
        version_id=version.id,
        anchor_id=anchor.id,
        start_ms=audio.start_ms,
        end_ms=audio.end_ms,
    )
    await context.runtime.events.append(
        db,
        topic=EventTopic.TRANSCRIPT_SEGMENT_CREATED,
        object_id=line.id,
        payload=payload.model_dump(mode="json"),
    )
    return {
        "segment_id": str(line.id),
        "raw_version_id": str(version.id),
        "result_version_ids": [str(version.id)],
        "anchor_id": str(anchor.id),
        "ledger_id": str(ledger_id),
        "simulated": True,
    }


class ASRHandler:
    def __init__(self, providers: ProviderRegistry, budgets: BudgetService):
        self.providers = providers
        self.budgets = budgets

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        try:
            spec = Input.model_validate(context.manifest["semantic_inputs"])
            provider, signature = _fake(self.providers)
            if signature != spec.signature or context.task_kind != "live_segment.asr":
                raise ValueError("ASR 配置或任务类型不匹配")
            request = spec.audio.request(
                audio_ref=f"artifact:{spec.artifact_id}",
                preprocessing_version="pcm16-v1",
                provider_config_hash=signature,
                generation=0,
                timeout_seconds=60,
            )
            run = AgentRun(
                task_attempt_id=context.claim.attempt_id,
                agent_kind="asr",
                model_snapshot={"signature": signature, "simulated": True},
                input_manifest=spec.model_dump(mode="json"),
                state=AgentRunState.RUNNING,
            )
            async with context.runtime.database.session_factory.begin() as db:
                task = await db.get(Task, context.claim.task_id, with_for_update=True)
                attempt = await db.get(TaskAttempt, context.claim.attempt_id)
                await context.runtime._require_attempt_authority(db, task, attempt, context.claim)
                await _authority(db, spec, context.claim.task_id)
                assert task
                assert attempt
                previous = await receipt(db, task, attempt)
                if previous:

                    async def replay(session: AsyncSession, locked: Task) -> dict[str, object]:
                        if await receipt(session, locked, attempt) != previous:
                            raise ValueError("响应检查点已变化")
                        return await _publish(session, locked, context, spec, *previous)

                    return ExecutionOutcome(TaskState.SUCCESS, {"replayed": True}, publish=replay)
                db.add(run)
        except (AIError, KeyError, ValueError) as exc:
            raise WorkerExecutionError(
                "ASR_INPUT_INVALID",
                "音频、任务输入或识别配置不可用",
                retryable=False,
                side_effect_state="not_sent",
            ) from exc
        state = AgentRunState.FAILED
        try:
            try:
                estimate = provider.estimate_asr(request)
            except ProviderPriceUnknown:
                state = AgentRunState.WAITING_BUDGET
                return ExecutionOutcome(TaskState.WAITING_BUDGET, {"wait_reason": "unknown_price"})
            if estimate.currency != self.budgets.limits.currency:
                raise WorkerExecutionError(
                    "ASR_CURRENCY_MISMATCH",
                    "预算币种不一致",
                    retryable=False,
                    side_effect_state="not_sent",
                )
            context.lease.check()
            reservation = await self.budgets.reserve(
                request_key=f"asr:{context.claim.attempt_id}:{request.request_key}",
                amount=estimate.amount,
                agent_run_id=run.id,
            )
            if isinstance(reservation, BudgetWaiting):
                state = AgentRunState.WAITING_BUDGET
                return ExecutionOutcome(
                    TaskState.WAITING_BUDGET, {"wait_reason": reservation.reason}
                )
            try:
                await context.runtime.record_side_effect_state(context.claim, "submitted")
            except BaseException:
                await self.budgets.release_before_send(reservation.id)
                raise
            await self.budgets.mark_submitted(reservation.id)
            # 预算锁等待期间可能已失去权限，发送前按数据库时间复核。
            authority = await context.runtime.heartbeat(context.claim)
            if not authority.valid:
                state = AgentRunState.UNKNOWN_EXTERNAL
                raise LeaseRevoked(authority.reason)
            # 提交与调用之间不得因注册表默认项切换而访问其他适配器。
            if self.providers.registration(ProviderCapability.ASR).provider is not provider:
                await self.budgets.release_confirmed_not_sent(reservation.id)
                raise WorkerExecutionError(
                    "ASR_CONFIG_CHANGED",
                    "识别配置已变化",
                    retryable=False,
                    side_effect_state="not_sent",
                )
            try:
                response = await self.providers.transcribe(request)
            except ProviderCallError as exc:
                before = exc.stage == FailureStage.BEFORE_SEND and not exc.cost_unknown
                if before:
                    await self.budgets.release_confirmed_not_sent(reservation.id)
                    if exc.retryable:
                        state = AgentRunState.RETRYABLE_FAILURE
                else:
                    await self.budgets.mark_unknown(reservation.id)
                    state = AgentRunState.UNKNOWN_EXTERNAL
                raise WorkerExecutionError(
                    exc.code,
                    "离线识别失败",
                    retryable=exc.retryable,
                    side_effect_state="not_sent" if before else "unknown",
                ) from exc
            if (
                not response.simulated
                or response.actual_cost is None
                or provider.settings.unknown_actual_cost
                or response.cost_currency != estimate.currency
            ):
                await self.budgets.mark_unknown(reservation.id)
                state = AgentRunState.UNKNOWN_EXTERNAL
                raise WorkerExecutionError(
                    "ASR_USAGE_UNKNOWN",
                    "识别费用待对账",
                    retryable=True,
                    side_effect_state="unknown",
                )
            digest = await stage(context, response, run.id)
            usage = response.usage.model_dump(mode="json")
            if digest:
                usage[DIGEST] = digest
            ledger = await self.budgets.settle(
                reservation.id,
                actual_amount=response.actual_cost,
                provider="fake",
                provider_request_id=response.provider_request_id,
                pricing_snapshot=estimate.pricing_snapshot,
                usage=usage,
                simulated=True,
            )
            if response.duration_seconds != Decimal(spec.audio.sample_count) / 16000:
                raise ValueError("音频时长不一致")
            state = AgentRunState.VALIDATED
        except AIError as exc:
            raise WorkerExecutionError(
                exc.code, "离线识别异常", retryable=False, side_effect_state="unknown"
            ) from exc
        finally:
            async with context.runtime.database.session_factory.begin() as db:
                await db.execute(
                    update(AgentRun)
                    .where(AgentRun.id == run.id, AgentRun.state == "RUNNING")
                    .values(state=state.value, finished_at=datetime.now(UTC))
                )

        async def publish(db: AsyncSession, task: Task) -> dict[str, object]:
            return await _publish(db, task, context, spec, response, run.id, ledger.id)

        return ExecutionOutcome(TaskState.SUCCESS, {}, publish=publish)
