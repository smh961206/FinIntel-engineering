"""封存音频的实时 ASR 任务及事务发布。"""

from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, or_, select, true, update
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.budget import BudgetService, BudgetWaiting
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.errors import AIError, FailureStage, ProviderCallError, ProviderPriceUnknown
from finintel.ai.models import (
    AgentRunState,
    ASRAttemptEvidence,
    ASRRequest,
    ASRResponse,
    ProviderCapability,
    ProviderUsage,
)
from finintel.ai.providers import FakeProvider, ProviderRegistration, ProviderRegistry
from finintel.config.models import ASRNextLive
from finintel.db.models import (
    AgentRun,
    Content,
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
from finintel.live_policy import authorized_session
from finintel.pipeline_observation import observe_submission
from finintel.recording.retirement import recording_is_retired
from finintel.runtime.errors import RerunNotAllowed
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
from .checkpoint import DIGEST, receipt, stage, valid_call_evidence
from .failed_asr import verified_retry_sources
from .pilot import resolve_next_live


class Input(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    content_id: UUID
    artifact_id: UUID
    audio: AudioSegment
    sequence_no: int = Field(ge=0)
    signature: str


def _fake(
    providers: ProviderRegistry, registration: ProviderRegistration | None = None
) -> tuple[FakeProvider, str]:
    registration = registration or providers.registration(ProviderCapability.ASR)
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


def _provider(
    providers: ProviderRegistry, signature: str | None = None
) -> tuple[FakeProvider | DeepSeekASRProvider, str, ProviderRegistration]:
    requested_signature = signature
    if signature is None:
        registration = providers.registration(ProviderCapability.ASR)
    else:
        prefix, name, model, _ = signature.split(":", 3)
        if prefix != "pcm16-v1":
            raise ValueError("识别输入版本无效")
        registration = providers.registration(
            ProviderCapability.ASR, provider_name=name, model_id=model
        )
    provider = registration.provider
    if isinstance(provider, DeepSeekASRProvider) and registration.provider_name == "deepseek":
        signature = ":".join(
            (
                "pcm16-v1",
                registration.provider_name,
                registration.model_id,
                registration.config_version,
                str(provider.rate_per_hour),
                provider.price_version,
            )
        )
        # 历史任务仍使用原始 WAV，新任务才冻结可选增强版本。
        if requested_signature == signature + ":gain-v1" or (
            requested_signature is None and provider.preprocessing == "gain-v1"
        ):
            signature += ":gain-v1"
        return provider, signature, registration
    fake, fake_signature = _fake(providers, registration)
    return fake, fake_signature, registration


EMPTY_RECOVERY_MIN_RMS_DBFS = -60.0


def _empty_recovery_request(
    spec: Input,
    *,
    simulated: bool,
    preprocessing: str,
    next_live: ASRNextLive | None,
    manual: bool,
) -> ASRRequest | None:
    """仅普通实时任务可从原始 PCM 自动恢复一次；显式增益和历史重跑保持原义。"""
    if simulated or preprocessing != "pcm16-v1" or next_live is not None or manual:
        return None
    return spec.audio.request(
        audio_ref=f"artifact:{spec.artifact_id}",
        preprocessing_version="gain-v1",
        provider_config_hash=spec.signature,
        generation=0,
        timeout_seconds=60,
    )


def _needs_empty_recovery(response: ASRResponse) -> bool:
    """只有原声空响应且实际增益会改变采样时，才允许自动补调。"""
    if response.text.strip() or not response.audio_quality:
        return False
    rms = response.audio_quality.get("rms_dbfs")
    return (
        isinstance(rms, (int, float))
        and not isinstance(rms, bool)
        and rms >= EMPTY_RECOVERY_MIN_RMS_DBFS
        and response.audio_quality.get("gain_changes_pcm") is True
    )


def _known_usage(
    response: ASRResponse, *, simulated: bool, currency: str, duration: Decimal
) -> bool:
    """核验一次调用的回执，计费时长仍以供应商报告为准。"""
    return (
        response.simulated == simulated
        and response.cost_currency == currency
        and response.duration_seconds == duration
        and not response.attempts
        and valid_call_evidence(response)
    )


def _attempt_evidence(
    response: ASRResponse,
    *,
    role: Literal["initial", "empty_recovery"],
    preprocessing: Literal["pcm16-v1", "gain-v1"],
) -> ASRAttemptEvidence:
    if (
        response.provider_request_id is None
        or response.actual_cost is None
        or response.cost_currency is None
    ):
        raise ValueError("ASR 调用缺少已报告费用证据")
    return ASRAttemptEvidence(
        role=role,
        preprocessing=preprocessing,
        provider_request_id=response.provider_request_id,
        outcome="text" if response.text.strip() else "empty",
        duration_seconds=response.duration_seconds,
        usage=response.usage,
        actual_cost=response.actual_cost,
        cost_currency=response.cost_currency,
        audio_quality=response.audio_quality,
    )


def _merge_empty_recovery(initial: ASRResponse, recovered: ASRResponse) -> ASRResponse:
    """保留首次空响应和增强响应两笔实测，账本按合计请求数与金额结算。"""
    first = _attempt_evidence(initial, role="initial", preprocessing="pcm16-v1")
    second = _attempt_evidence(recovered, role="empty_recovery", preprocessing="gain-v1")
    assert initial.actual_cost is not None
    assert recovered.actual_cost is not None
    usage = ProviderUsage(
        input_tokens=initial.usage.input_tokens + recovered.usage.input_tokens,
        output_tokens=initial.usage.output_tokens + recovered.usage.output_tokens,
        audio_seconds=initial.usage.audio_seconds + recovered.usage.audio_seconds,
        pages=initial.usage.pages + recovered.usage.pages,
        requests=initial.usage.requests + recovered.usage.requests,
    )
    return ASRResponse(
        text=recovered.text,
        duration_seconds=recovered.duration_seconds,
        provider_request_id=recovered.provider_request_id,
        usage=usage,
        actual_cost=initial.actual_cost + recovered.actual_cost,
        cost_currency=recovered.cost_currency,
        simulated=recovered.simulated,
        audio_quality=recovered.audio_quality,
        attempts=(first, second),
    )


def _empty_recovery_outcome(text: str) -> tuple[TaskState, dict[str, object]]:
    """两次真实调用都结算为空，属于已完成的空识别结果而非任务异常。"""
    if text.strip():
        return TaskState.SUCCESS, {"empty_recovery": "recovered"}
    return TaskState.SUCCESS, {"empty_recovery": "still_empty"}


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
    review_guard: Callable[[AsyncSession], Awaitable[None]] | None = None,
) -> TaskView:
    _, signature, _ = _provider(providers)
    async with runtime.database.session() as db:
        content_id, _ = await _media(db, artifact_id, audio)
    spec = Input(
        content_id=content_id,
        artifact_id=artifact_id,
        audio=audio,
        sequence_no=sequence_no,
        signature=signature,
    )

    async def guard(db: AsyncSession) -> None:
        # 创建事务已锁住场次。接回后场次可用，旧录制仍可能已列入删除计划。
        if await recording_is_retired(db, audio.run_id):
            raise ValueError("录制已列入删除计划，停止投递音频")
        if review_guard:
            await review_guard(db)

    draft = TaskDraft(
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
    with observe_submission(draft):
        return await runtime.create_task(draft, guard=guard)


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
    task = await db.get(Task, task_id)
    manual = task.input_manifest.get("manual_live") if task else None
    if isinstance(manual, dict):
        line = await db.get(TranscriptSegment, existing, with_for_update=True) if existing else None
        doc = await db.get(Document, line.raw_document_id, with_for_update=True) if line else None
        if (
            not task
            or str(task.rerun_of_task_id) != manual["source"]
            or manual["stage"] != "asr"
            or not doc
            or not line
            or line.artifact_id != spec.artifact_id
            or line.sequence_no != spec.sequence_no
            or doc.state != "active"
            or doc.kind != "raw_asr"
            or str(doc.current_version_id) != manual["base"]
        ):
            raise ValueError("重转写基线变化")
    elif existing is not None:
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
    if not response.simulated:
        content = await db.get(Content, spec.content_id, with_for_update=True)
        if content is None or content.archived_at is not None or content.merged_into_id is not None:
            raise ValueError("真实识别结果的归属已变化")
    # 跨 run 的不同序号也不能抢占同一封存音频。
    await db.scalar(
        select(MediaArtifact.id).where(MediaArtifact.id == spec.artifact_id).with_for_update()
    )
    hold, segment_id = await _authority(db, spec, task.id)
    manual = task.input_manifest.get("manual_live")
    if isinstance(manual, dict):
        prior = await db.get(DocumentVersion, UUID(manual["base"]))
        if not prior or prior.origin != "source" or prior.input_hash != spec.audio.sha256:
            raise ValueError("原稿已变化")
        rev = await db.scalar(
            select(func.max(DocumentVersion.revision)).where(
                DocumentVersion.document_id == prior.document_id
            )
        )
        candidate = DocumentVersion(
            document_id=prior.document_id,
            revision=(rev or 0) + 1,
            parent_version_id=prior.id,
            origin="source",
            body=response.text,
            payload=response.model_dump(mode="json"),
            schema_version="raw_asr.v1",
            input_hash=spec.audio.sha256,
            agent_run_id=run_id,
            change_reason="独立重转写候选，未替换当前原稿",
        )
        db.add(candidate)
        await db.flush()
        ref = SourceAnchor(
            source_version_id=candidate.id,
            artifact_id=spec.artifact_id,
            media_segment_id=segment_id,
            part_no=1,
            start_ms=spec.audio.start_ms,
            end_ms=spec.audio.end_ms,
            precision="SEGMENT",
            quote_text=response.text,
        )
        db.add(ref)
        hold.released_at = datetime.now(UTC)
        await db.flush()
        return {
            "result_version_ids": [str(candidate.id)],
            "candidate": True,
            "anchor_id": str(ref.id),
            "ledger_id": str(ledger_id),
            "simulated": response.simulated,
        }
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
        "simulated": response.simulated,
    }


class ASRHandler:
    def __init__(
        self,
        providers: ProviderRegistry,
        budgets: BudgetService,
        *,
        real_sessions: tuple[UUID, ...] = (),
        next_live: ASRNextLive | None = None,
    ):
        self.providers = providers
        self.budgets = budgets
        self.real_sessions = real_sessions
        self.next_live = next_live

    async def _check_send(
        self,
        context: ExecutionContext,
        spec: Input,
        registration: ProviderRegistration,
        session_id: UUID | None,
        *,
        recovery: bool,
    ) -> None:
        """首调和补调均在发送前核对授权。是否可释放预留由调用方按首调进度决定。"""
        context.lease.check()
        if not isinstance(registration.provider, FakeProvider):
            async with context.runtime.database.session() as db:
                if recovery:
                    await _authority(db, spec, context.claim.task_id)
                if self.next_live is not None or self.budgets.account_mode:
                    still_allowed = (
                        await resolve_next_live(db, self.next_live)
                        if self.next_live
                        else await authorized_session(db, spec.content_id, "asr")
                    )
                    if still_allowed is None or still_allowed != session_id:
                        raise ProviderCallError(
                            "ASR_SCOPE_CHANGED",
                            "真实识别授权场次已变化",
                            stage=FailureStage.BEFORE_SEND,
                            retryable=False,
                        )
        authority = await context.runtime.heartbeat(context.claim)
        if not authority.valid:
            raise LeaseRevoked(authority.reason)
        context.lease.check()
        current = self.providers.registration(
            ProviderCapability.ASR,
            provider_name=registration.provider_name,
            model_id=registration.model_id,
        )
        if current is not registration:
            raise ProviderCallError(
                "ASR_CONFIG_CHANGED",
                "识别配置已变化",
                stage=FailureStage.BEFORE_SEND,
                retryable=False,
            )

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        try:
            spec = Input.model_validate(context.manifest["semantic_inputs"])
            provider, signature, registration = _provider(self.providers, spec.signature)
            simulated = isinstance(provider, FakeProvider)
            if signature != spec.signature or context.task_kind != "live_segment.asr":
                raise ValueError("ASR 配置或任务类型不匹配")
            preprocessing = "gain-v1" if signature.endswith(":gain-v1") else "pcm16-v1"
            manual = bool(context.manifest.get("manual_live"))
            request = spec.audio.request(
                audio_ref=f"artifact:{spec.artifact_id}",
                preprocessing_version=preprocessing,
                provider_config_hash=signature,
                generation=context.claim.task_id.int if manual else 0,
                timeout_seconds=60,
            )
            recovery_request = _empty_recovery_request(
                spec,
                simulated=simulated,
                preprocessing=preprocessing,
                next_live=self.next_live,
                manual=manual,
            )
            model_snapshot = {"signature": signature, "simulated": simulated}
            session_id: UUID | None = None
            provider_config_id = None
            if not simulated:
                if registration.provider_config_id is None:
                    raise ValueError("真实 ASR 缺少供应商登记编号")
                provider_config_id = UUID(registration.provider_config_id)
                model_snapshot.update(
                    {
                        "provider": registration.provider_name,
                        "model_id": registration.model_id,
                        "provider_config_id": registration.provider_config_id,
                        **(
                            {"runtime_revision": registration.runtime_revision}
                            if registration.runtime_revision is not None
                            else {}
                        ),
                        **(
                            {"credential_revision": registration.credential_revision}
                            if registration.credential_revision is not None
                            else {}
                        ),
                    }
                )
                if recovery_request is not None:
                    model_snapshot["empty_recovery"] = "gain-v1-once"
            run = AgentRun(
                task_attempt_id=context.claim.attempt_id,
                provider_config_id=provider_config_id,
                agent_kind="asr",
                model_snapshot=model_snapshot,
                input_manifest=spec.model_dump(mode="json"),
                state=AgentRunState.RUNNING,
            )
            async with context.runtime.database.session_factory.begin() as db:
                task = await db.get(Task, context.claim.task_id, with_for_update=True)
                attempt = await db.get(TaskAttempt, context.claim.attempt_id)
                await context.runtime._require_attempt_authority(db, task, attempt, context.claim)
                await _authority(db, spec, context.claim.task_id)
                if not simulated:
                    session_id = await db.scalar(
                        select(RecordingRun.session_id)
                        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
                        .join(Content, Content.id == LiveSession.content_id)
                        .where(
                            RecordingRun.id == spec.audio.run_id,
                            Content.archived_at.is_(None),
                            Content.merged_into_id.is_(None),
                            Content.id == spec.content_id,
                        )
                    )
                    allowed = self.real_sessions
                    if self.budgets.account_mode:
                        selected = await authorized_session(db, spec.content_id, "asr")
                        allowed = (selected,) if selected else ()
                    if self.next_live is not None:
                        selected = await resolve_next_live(db, self.next_live)
                        allowed = (selected,) if selected is not None else ()
                    if session_id is None or session_id not in allowed:
                        raise ValueError("场次不在真实识别授权范围内")
                    assert task
                    try:
                        if task.input_manifest != context.manifest:
                            raise ValueError("领取后冻结输入已变化")
                        parents = await verified_retry_sources(
                            db, task, session_id, spec.artifact_id
                        )
                    except (ValueError, RerunNotAllowed) as exc:
                        raise WorkerExecutionError(
                            "ASR_RETRY_SOURCE_INVALID",
                            "无法确认失败重试来源与未外发证据，需核对原任务",
                            retryable=False,
                            side_effect_state="unknown",
                        ) from exc
                    # 不同录制补登或配置变化不可让同一序号/媒体另起一条付费识别。
                    inputs = Task.input_manifest["semantic_inputs"]
                    collision = await db.scalar(
                        select(Task.id)
                        .where(
                            Task.id != context.claim.task_id,
                            Task.id.not_in(parents) if parents else true(),
                            Task.state.not_in(("SUCCESS", "FAILED", "CANCELLED"))
                            if context.manifest.get("manual_live")
                            else true(),
                            Task.kind == "live_segment.asr",
                            Task.content_id == spec.content_id,
                            or_(
                                inputs["sequence_no"].as_integer() == spec.sequence_no,
                                inputs["artifact_id"].astext == str(spec.artifact_id),
                            ),
                        )
                        .limit(1)
                    )
                    if collision is not None:
                        raise ValueError("识别输入已存在其他业务任务，需核对原任务")
                assert task
                assert attempt
                try:
                    previous = await receipt(db, task, attempt)
                except (ValueError, TypeError, KeyError) as exc:
                    raise WorkerExecutionError(
                        "ASR_CHECKPOINT_INVALID",
                        "缺少唯一的已结算响应或检查点不符，需核对原账单",
                        retryable=False,
                        side_effect_state="unknown",
                    ) from exc
                if previous:

                    async def replay(session: AsyncSession, locked: Task) -> dict[str, object]:
                        if await receipt(session, locked, attempt) != previous:
                            raise ValueError("响应检查点已变化")
                        return await _publish(session, locked, context, spec, *previous)

                    # 只按已核验的响应还原原调用结果，不能从本次增益配置推断曾经恢复。
                    saved = previous[0]
                    replay_state = TaskState.SUCCESS
                    replay_details: dict[str, object] = {"replayed": True}
                    if tuple(item.role for item in saved.attempts) == ("initial", "empty_recovery"):
                        replay_state, recovery = _empty_recovery_outcome(saved.text)
                        replay_details.update(recovery)
                    return ExecutionOutcome(replay_state, replay_details, publish=replay)
                db.add(run)
        except (AIError, KeyError, ValueError) as exc:
            message = str(exc)
            code = "ASR_INPUT_INVALID"
            if "识别输入已存在" in message or "原始识别已存在" in message:
                code = "ASR_SEQUENCE_CONFLICT"
            elif any(
                token in message
                for token in ("音频与封存", "音频未受任务保护", "音频归属", "音频时长")
            ):
                code = "ASR_MEDIA_INVALID"
            elif "授权" in message:
                code = "ASR_NOT_AUTHORIZED"
            raise WorkerExecutionError(
                code,
                message or "音频、任务输入或识别配置不可用",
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
                amount=estimate.amount * (2 if recovery_request is not None else 1),
                agent_run_id=run.id,
                asr_content_cap=(
                    spec.content_id,
                    self.next_live.limit_cny if self.next_live else None,
                )
                if not simulated and (self.next_live or self.budgets.account_mode)
                else None,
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
            # 租约撤销或进程异常时保留 submitted，由失联恢复在任务锁内核对。
            state = AgentRunState.UNKNOWN_EXTERNAL
            try:
                await self._check_send(context, spec, registration, session_id, recovery=False)
                initial_response = await self.providers.transcribe(
                    request,
                    provider_name=registration.provider_name,
                    model_id=registration.model_id,
                )
            except ProviderCallError as exc:
                before = exc.stage == FailureStage.BEFORE_SEND and not exc.cost_unknown
                if before:
                    await self.budgets.release_confirmed_not_sent(reservation.id)
                    state = (
                        AgentRunState.RETRYABLE_FAILURE if exc.retryable else AgentRunState.FAILED
                    )
                else:
                    await self.budgets.mark_unknown(reservation.id)
                raise WorkerExecutionError(
                    exc.code,
                    "识别失败",
                    retryable=exc.retryable,
                    side_effect_state="not_sent" if before else "unknown",
                    retry_after_seconds=exc.retry_after_seconds,
                ) from exc
            duration = Decimal(spec.audio.sample_count) / 16000
            initial_known = _known_usage(
                initial_response, simulated=simulated, currency=estimate.currency, duration=duration
            )
            if not initial_known or (
                isinstance(provider, FakeProvider) and provider.settings.unknown_actual_cost
            ):
                await self.budgets.mark_unknown(reservation.id)
                raise WorkerExecutionError(
                    "ASR_USAGE_UNKNOWN",
                    "识别费用待对账",
                    retryable=True,
                    side_effect_state="unknown",
                )
            response = initial_response
            recovery_attempted = False
            if recovery_request is not None and _needs_empty_recovery(initial_response):
                try:
                    await self._check_send(context, spec, registration, session_id, recovery=True)
                    recovered = await self.providers.transcribe(
                        recovery_request,
                        provider_name=registration.provider_name,
                        model_id=registration.model_id,
                    )
                except (AIError, ValueError) as exc:
                    # 首次调用已经提交并取得空响应，恢复调用失败时不能释放或只记一次。
                    await self.budgets.mark_unknown(reservation.id)
                    raise WorkerExecutionError(
                        "ASR_EMPTY_RECOVERY_UNKNOWN",
                        "空识别恢复请求费用待对账",
                        retryable=False,
                        side_effect_state="unknown",
                    ) from exc
                if (
                    not _known_usage(
                        recovered,
                        simulated=simulated,
                        currency=estimate.currency,
                        duration=duration,
                    )
                    or (recovered.provider_request_id or "").strip()
                    == (initial_response.provider_request_id or "").strip()
                ):
                    await self.budgets.mark_unknown(reservation.id)
                    raise WorkerExecutionError(
                        "ASR_USAGE_UNKNOWN",
                        "空识别恢复费用待对账",
                        retryable=False,
                        side_effect_state="unknown",
                    )
                response = _merge_empty_recovery(initial_response, recovered)
                recovery_attempted = True
            assert response.actual_cost is not None
            digest = await stage(context, response, run.id)
            usage = response.usage.model_dump(mode="json")
            if digest:
                usage[DIGEST] = digest
            ledger = await self.budgets.settle(
                reservation.id,
                actual_amount=response.actual_cost,
                provider=provider.provider_name,
                provider_request_id=response.provider_request_id,
                pricing_snapshot=estimate.pricing_snapshot,
                usage=usage,
                simulated=simulated,
            )
            state = AgentRunState.VALIDATED
        except AIError as exc:
            raise WorkerExecutionError(
                exc.code, "识别异常", retryable=False, side_effect_state="unknown"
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

        details: dict[str, object] = {}
        outcome = TaskState.SUCCESS
        if recovery_attempted:
            outcome, details = _empty_recovery_outcome(response.text)
        return ExecutionOutcome(outcome, details, publish=publish)
