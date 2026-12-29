"""已授权真实原稿的异步候选校对，保持原文、费用与版本证据。"""

from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, UUID, uuid5

from pydantic import Field
from sqlalchemy import String, func, select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.models import (
    AgentLimits,
    AgentOutcomeKind,
    AgentRequest,
    ApprovalSet,
    PromptAnchor,
    PromptEnvelope,
    RunMode,
)
from finintel.ai.resources import canonical_sha256
from finintel.ai.runtime import AgentRuntime
from finintel.ai.validation import SemanticContext
from finintel.call_diagnostics import diagnostic
from finintel.config.models import ASRNextLive, CorrectionPilot
from finintel.db.models import (
    AgentRun,
    Content,
    Document,
    DocumentVersion,
    GlossaryVersion,
    LiveSession,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    VersionCitation,
    VersionInput,
)
from finintel.pipeline_observation import observe_submission
from finintel.recording.retirement import session_processing_blocked
from finintel.runtime.models import EventTopic, TranscriptPayload
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState, is_terminal_task_state
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from .candidates import Term, apply_proposals, load_seed, relevant_terms
from .correction import CorrectionInput, _snapshot
from .pilot import bind_text_pilot
from .reading_layout import SourceLine
from .resend import prior_usage_blocks

KIND = "live_segment.correct"
HANDLER = "live_correct_real"
PROMPT = "PT-025"
MODEL_ROLE = "live_correction"
SEGMENT_REF = "s01"


class RealCorrection(CorrectionInput):
    session_id: UUID
    content_id: UUID
    neighbor_versions: dict[str, UUID] = Field(default_factory=dict)
    glossary_versions: tuple[UUID, ...] = ()
    seed_hash: str


def build_envelope(
    line: TranscriptSegment,
    raw: DocumentVersion,
    spec: RealCorrection,
    nearby: dict[str, str],
    selected: tuple[Term, ...],
    personal: tuple[Term, ...],
) -> PromptEnvelope:
    return PromptEnvelope(
        task_code=PROMPT,
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        payload={
            "segment_refs": [SEGMENT_REF],
            "segments": [
                {
                    "segment_ref": SEGMENT_REF,
                    "raw_text": raw.body,
                    "anchor_refs": [str(spec.anchor_id)],
                }
            ],
            "context": nearby,
        },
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
        glossary=tuple(
            {"term": entry.term, "aliases": list(entry.approved_aliases)} for entry in selected
        ),
        creator_context={
            "terms": [entry.term for entry in personal],
            "aliases": {entry.term: list(entry.approved_aliases) for entry in personal},
        },
    )


def task_id(raw_id: UUID) -> UUID:
    return uuid5(NAMESPACE_URL, f"finintel:live-correction:{raw_id}")


async def _session(db: AsyncSession, pilot: CorrectionPilot) -> LiveSession | None:
    rows = await db.execute(
        select(LiveSession, session_processing_blocked())
        .join(Content, Content.id == LiveSession.content_id)
        .where(
            LiveSession.id == pilot.session_id,
            Content.kind == "live",
            Content.archived_at.is_(None),
            Content.merged_into_id.is_(None),
        )
    )
    row = rows.one_or_none()
    if row is None:
        raise ValueError("校对场次不在授权范围")
    live, blocked = row
    return None if blocked else live


async def raw_anchor(
    db: AsyncSession, line: TranscriptSegment, raw: DocumentVersion, *, require_receipt: bool
) -> SourceAnchor | None:
    """校对按成功识别回执选原始引用。校时派生版本另行核验父版本。"""
    query = select(SourceAnchor).where(
        SourceAnchor.source_version_id == raw.id,
        SourceAnchor.artifact_id == line.artifact_id,
        SourceAnchor.part_no == line.part_no,
        SourceAnchor.start_ms == line.start_ms,
        SourceAnchor.end_ms == line.end_ms,
        SourceAnchor.precision == line.precision,
        SourceAnchor.quote_text == raw.body,
    )
    if require_receipt:
        query = query.join(
            Task, Task.result_manifest["anchor_id"].astext == SourceAnchor.id.cast(String)
        ).where(
            Task.content_id == line.content_id,
            Task.kind == "live_segment.asr",
            Task.state == "SUCCESS",
            Task.result_manifest.contains(
                {"raw_version_id": str(raw.id), "segment_id": str(line.id), "simulated": False}
            ),
        )
    return await db.scalar(query.order_by(SourceAnchor.id).limit(1))


async def _asr_source(
    db: AsyncSession, content_id: UUID, line_id: UUID, raw_id: UUID, anchor_id: UUID
) -> UUID | None:
    return await db.scalar(
        select(Task.id)
        .where(
            Task.content_id == content_id,
            Task.kind == "live_segment.asr",
            Task.state == "SUCCESS",
            Task.result_manifest.contains(
                {
                    "raw_version_id": str(raw_id),
                    "segment_id": str(line_id),
                    "anchor_id": str(anchor_id),
                    "simulated": False,
                }
            ),
        )
        .limit(1)
    )


async def _neighbors(db: AsyncSession, line: TranscriptSegment) -> dict[str, tuple[UUID, str]]:
    rows = (
        await db.execute(
            select(TranscriptSegment, DocumentVersion)
            .join(Document, Document.id == TranscriptSegment.raw_document_id)
            .join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
            .where(
                TranscriptSegment.content_id == line.content_id,
                TranscriptSegment.part_no == line.part_no,
                TranscriptSegment.sequence_no.in_((line.sequence_no - 1, line.sequence_no + 1)),
                Document.state == "active",
                Document.kind == "raw_asr",
                Document.content_id == line.content_id,
            )
        )
    ).all()
    result = {}
    for segment, version in rows:
        if version.payload.get("simulated") is not False:
            continue
        if segment.sequence_no < line.sequence_no and segment.end_ms == line.start_ms:
            result["previous"] = (version.id, version.body[-300:])
        elif segment.sequence_no > line.sequence_no and segment.start_ms == line.end_ms:
            result["next"] = (version.id, version.body[:300])
    return result


async def _glossary_ids(db: AsyncSession, creator_id: UUID) -> tuple[UUID, ...]:
    result = []
    for owner in (None, creator_id):
        candidate = await db.scalar(
            select(GlossaryVersion.id)
            .where(GlossaryVersion.creator_id == owner, GlossaryVersion.state == "published")
            .order_by(GlossaryVersion.revision.desc())
            .limit(1)
        )
        if candidate:
            result.append(candidate)
    return tuple(result)


async def _dictionary(
    db: AsyncSession, creator_id: UUID, ids: tuple[UUID, ...], seed: tuple[Term, ...]
) -> tuple[tuple[Term, ...], tuple[Term, ...]]:
    global_terms = list(seed)
    creator_terms: list[Term] = []
    for key in ids:
        version = await db.get(GlossaryVersion, key)
        if (
            not version
            or version.state == "draft"
            or version.creator_id not in (None, creator_id)
            or version.checksum != canonical_sha256(version.entries)
        ):
            raise ValueError("词库版本或来源无法核验")
        terms = [Term.model_validate(item) for item in version.entries["terms"]]
        target = global_terms if version.creator_id is None else creator_terms
        if version.creator_id is None and version.entries.get("full_snapshot") is True:
            target.clear()
        target.extend(terms)
    return tuple(global_terms), tuple(creator_terms)


async def remaining_corrections(db: AsyncSession, content_id: UUID, pilot: CorrectionPilot) -> int:
    """显式试用剩余次数，长期任务不累计。"""
    scheduled = await db.scalar(
        select(func.count(Task.id)).where(
            Task.content_id == content_id,
            Task.kind == KIND,
            Task.input_manifest["runtime_handler"].astext == HANDLER,
        )
    )
    return pilot.max_calls - int(scheduled or 0)


async def corrections_pending(
    db: AsyncSession, content_id: UUID, lines: tuple[SourceLine, ...], *, can_schedule: bool
) -> bool:
    """只等待本窗口及邻文，不让一处校对故障阻塞整场。"""
    raw = {
        task_id(line.raw_version_id): line
        for line in lines
        if line.corrected_version_id is None and line.text.strip()
    }
    if not raw:
        return False
    tasks = await db.execute(
        select(Task.id, Task.state).where(
            Task.content_id == content_id, Task.kind == KIND, Task.id.in_(raw)
        )
    )
    for key, state in tasks:
        # 成功时必定发布校对版本。若读到的仍为原稿，下一轮重读已提交版本。
        if state == TaskState.SUCCESS or not is_terminal_task_state(state):
            return True
        del raw[key]
    # ASR 已提交但校对扫描器可能尚未看见该原稿。
    if can_schedule:
        for line in raw.values():
            if await _asr_source(db, content_id, line.id, line.raw_version_id, line.anchor_id):
                return True
    return False


async def scan_real_correction(
    runtime: TaskRuntime,
    pilot: CorrectionPilot,
    seed: tuple[Term, ...],
    after: UUID | None = None,
    *,
    account_mode: bool = False,
) -> UUID | None:
    """每轮最多八段；同一原稿版本的确定任务 ID 防止扫描竞态重付费。"""
    drafts: list[TaskDraft] = []
    async with runtime.database.session() as db:
        session = await _session(db, pilot)
        if session is None:
            return None
        remaining = (
            None if account_mode else await remaining_corrections(db, session.content_id, pilot)
        )
        if remaining is not None and remaining <= 0:
            return None
        # 分页单位是分片。引用是一对多关系，直接联表会挤占同页其他分片。
        rows = select(TranscriptSegment, DocumentVersion).join(
            Document, Document.id == TranscriptSegment.raw_document_id
        )
        rows = rows.join(DocumentVersion, DocumentVersion.id == Document.current_version_id)
        rows = rows.where(
            TranscriptSegment.content_id == session.content_id,
            TranscriptSegment.corrected_document_id.is_(None),
            Document.state == "active",
            DocumentVersion.body != "",
            DocumentVersion.payload["simulated"].as_boolean().is_(False),
            Document.content_id == session.content_id,
            Document.kind == "raw_asr",
        )
        if after is not None:
            cursor = await db.get(TranscriptSegment, after)
            if cursor is not None and cursor.content_id == session.content_id:
                rows = rows.where(
                    tuple_(TranscriptSegment.part_no, TranscriptSegment.sequence_no)
                    > (cursor.part_no, cursor.sequence_no)
                )
        page = (
            await db.execute(
                rows.order_by(TranscriptSegment.part_no, TranscriptSegment.sequence_no).limit(8)
            )
        ).all()
        # 一页最多八段，仅取已有的确定任务 ID。实际创建仍走任务运行时的幂等核验。
        ids = [task_id(raw.id) for _, raw in page if raw.body.strip()]
        existing = set(await db.scalars(select(Task.id).where(Task.id.in_(ids)))) if ids else set()
        for line, raw in page:
            if remaining is not None and len(drafts) >= remaining:
                break
            if not raw.body.strip() or task_id(raw.id) in existing:
                continue
            # 确认原稿由同一场已成功的真实 ASR Task 发布。
            anchor = await raw_anchor(db, line, raw, require_receipt=True)
            if anchor is None:
                continue
            spec = RealCorrection(
                session_id=session.id,
                content_id=session.content_id,
                segment_id=line.id,
                raw_version_id=raw.id,
                anchor_id=anchor.id,
                neighbor_versions={
                    side: pair[0] for side, pair in (await _neighbors(db, line)).items()
                },
                glossary_versions=await _glossary_ids(db, session.creator_id),
                seed_hash=canonical_sha256([entry.model_dump(mode="json") for entry in seed]),
            )
            drafts.append(
                TaskDraft(
                    task_id=task_id(raw.id),
                    kind=KIND,
                    queue="realtime_analysis",
                    workflow_key="live_segment",
                    workflow_version="0.5",
                    scope_key=str(line.id),
                    node_id="correct",
                    content_id=session.content_id,
                    handler=HANDLER,
                    semantic_inputs=spec.model_dump(mode="json"),
                    config_signature=canonical_sha256(
                        {
                            "prompt": PROMPT,
                            "pilot": pilot.model_dump(mode="json"),
                            "seed": spec.seed_hash,
                        }
                    ),
                    external_side_effects=True,
                )
            )
    for draft in drafts:
        try:
            with observe_submission(draft):
                await runtime.create_task(draft)
        except IntegrityError:
            async with runtime.database.session() as db:
                if draft.task_id is None or await db.get(Task, draft.task_id) is None:
                    raise
    return page[-1][0].id if len(page) == 8 else None


class RealCorrectionHandler:
    def __init__(
        self,
        runtime: AgentRuntime,
        pilot: CorrectionPilot,
        seed_path: Path,
        *,
        next_live: ASRNextLive | None = None,
    ) -> None:
        self.runtime = runtime
        self.pilot = pilot
        self.seed = load_seed(seed_path)
        self.next_live = next_live

    async def _inputs(
        self, db: AsyncSession, spec: RealCorrection, *, lock: bool = False
    ) -> tuple[
        TranscriptSegment,
        DocumentVersion,
        dict[str, str],
        tuple[Term, ...],
        tuple[Term, ...],
        dict[str, str],
    ]:
        bound = await bind_text_pilot(db, self.pilot, self.next_live, spec.content_id)
        if bound is None:
            raise ValueError("真实识别授权场次已变化")
        session = await _session(db, bound)
        if session is None:
            raise ValueError("校对场次不在授权范围")
        if (session.id, session.content_id) != (
            spec.session_id,
            spec.content_id,
        ):
            raise ValueError("真实校对授权或基线不匹配")
        if lock:
            content = await db.get(Content, spec.content_id, with_for_update=True)
            if (
                content is None
                or content.archived_at is not None
                or content.merged_into_id is not None
            ):
                raise ValueError("校对内容已归档或归并")
        line, raw, _, _ = await _snapshot(
            db, spec.content_id, spec, lock=lock, allow_calibrated=True
        )
        if (
            raw.payload.get("simulated") is not False
            or not raw.body.strip()
            or (line.corrected_document_id is not None and spec.base_version_id is None)
        ):
            raise ValueError("校对必须依据尚未校对的非空真实原稿")
        if await _asr_source(db, spec.content_id, line.id, raw.id, spec.anchor_id) is None:
            # 校时生成的原文版本沿用原始 AgentRun，必须能反查该分片的成功任务。
            prior = (
                await db.get(DocumentVersion, raw.parent_version_id)
                if raw.parent_version_id
                else None
            )
            if not (
                prior
                and prior.document_id == raw.document_id
                and prior.agent_run_id
                and prior.agent_run_id == raw.agent_run_id
                and prior.input_hash == raw.input_hash
                and prior.body == raw.body
                and prior.payload == raw.payload
                and spec.base_version_id
                and await db.scalar(
                    select(Task.id)
                    .join(TaskAttempt, TaskAttempt.task_id == Task.id)
                    .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
                    .where(
                        AgentRun.id == prior.agent_run_id,
                        Task.content_id == spec.content_id,
                        Task.kind == "live_segment.asr",
                        Task.state == "SUCCESS",
                        Task.result_manifest.contains(
                            {
                                "raw_version_id": str(prior.id),
                                "segment_id": str(line.id),
                                "simulated": False,
                            }
                        ),
                    )
                )
            ):
                raise ValueError("缺少真实识别任务成功凭据")
        if spec.seed_hash != canonical_sha256(
            [entry.model_dump(mode="json") for entry in self.seed]
        ):
            raise ValueError("词库种子版本已变化")
        neighbors = await _neighbors(db, line)
        context = {}
        for side, version_id in spec.neighbor_versions.items():
            if side not in neighbors or neighbors[side][0] != version_id:
                raise ValueError("相邻原稿证据已变化")
            context[side] = neighbors[side][1]
        global_terms, creator_terms = await _dictionary(
            db, session.creator_id, spec.glossary_versions, self.seed
        )
        selected, personal, approved = relevant_terms(
            raw.body, context, global_terms, creator_terms
        )
        return line, raw, context, selected, personal, approved

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        try:
            from finintel.quality_upstream import split_inputs, verify_text

            inputs, quality = split_inputs(context.manifest)
            spec = RealCorrection.model_validate(inputs)
            manual = context.manifest.get("manual_live")
            frozen = None
            if isinstance(manual, dict):
                source = (await context.runtime.get_task(context.claim.task_id)).task
                if (
                    manual["stage"] != "correction"
                    or str(source.rerun_of_task_id) != manual["source"]
                    or not spec.base_version_id
                    or manual["base"] != str(spec.base_version_id)
                ):
                    raise ValueError("校对来源不匹配")
                frozen = await self.runtime.prompts.published_snapshot(PROMPT)
                if sorted(map(str, (v.id for v in frozen.versions))) != sorted(
                    manual["prompt_ids"]
                ):
                    raise ValueError("校对模板已变化")
            elif quality is not None:
                frozen = await self.runtime.prompts.published_snapshot(PROMPT)
                if [str(v.id) for v in frozen.versions] != quality.get("prompt_ids"):
                    raise ValueError("校对提示词已变化")
            elif spec.base_version_id:
                raise ValueError("自动任务禁止替换校对版本")
            registration = self.runtime.providers.registration_for_role(MODEL_ROLE)
            pilot = self.pilot.model_copy(update={"session_id": spec.session_id}).model_dump(
                mode="json"
            )
            signature = context.manifest.get("config_signature")
            config = {"prompt": PROMPT, "pilot": pilot, "seed": spec.seed_hash}
            legacy_noop = False
            if quality is not None and signature != canonical_sha256(config):
                raise ValueError("限定重算必须采用当前配置")
            if signature != canonical_sha256(config):
                # 只识别旧签名：避免把升级前已排队的免费任务变成付费请求。
                old_flags = [
                    flag
                    for flag in (False, True)
                    if signature
                    == canonical_sha256({**config, "pilot": {**pilot, "auto_apply": flag}})
                ]
                if not old_flags:
                    raise ValueError("校对授权快照不匹配")
                policy = context.manifest.get("chat_policy")
                legacy_noop = manual is None and not (
                    policy["route"].get("auto_apply", False)
                    if isinstance(policy, dict)
                    else old_flags[0]
                )
            if (
                context.task_kind != KIND
                or (
                    not manual
                    and quality is None
                    and context.claim.task_id != task_id(spec.raw_version_id)
                )
                or not isinstance(registration.provider, DeepSeekCorrectionProvider)
                or registration.provider.pilot != self.pilot
            ):
                raise ValueError("校对模型或授权不匹配")
            async with self.runtime.database.session() as db:
                rounds = 2
                if quality is not None:
                    await verify_text(db, quality, spec)
                line, raw, nearby, selected, personal, approved = await self._inputs(db, spec)
                current_task = (await context.runtime.get_task(context.claim.task_id)).task
                if quality is not None:
                    from finintel import quality_correction_retry as once

                    if once.KEY in context.manifest or any(
                        str(spec.segment_id) == ids[0] for ids in once.FROZEN.values()
                    ):
                        await once.check_replacement(db, current_task, context.claim.attempt_no)
                        rounds = 1
                if await prior_usage_blocks(
                    db,
                    context.claim.task_id,
                    current_task.result_manifest,
                    attempt_no=context.claim.attempt_no,
                    prompt=PROMPT,
                ):
                    raise WorkerExecutionError(
                        "CORRECTION_PRIOR_USAGE",
                        "已有校对费用或未完成预留，需核对后恢复",
                        retryable=False,
                        side_effect_state="unknown",
                    )
            envelope = build_envelope(line, raw, spec, nearby, selected, personal)
            request = AgentRequest(
                task_code=PROMPT,
                mode=RunMode.PIPELINE,
                model_role=MODEL_ROLE,
                envelope=envelope,
                input_version_ids=(raw.id, *spec.neighbor_versions.values()),
                limits=AgentLimits(max_rounds=rounds, max_tool_calls=0),
                approvals=ApprovalSet(
                    task_allowed_tools=frozenset(),
                    user_authorized_tools=frozenset(),
                    provider_capabilities=frozenset(),
                ),
                correction_content_cap=(
                    spec.content_id,
                    self.pilot.limit_cny,
                    self.pilot.max_calls,
                ),
            )
        except (ValueError, KeyError, TypeError) as exc:
            raise WorkerExecutionError(
                "CORRECTION_INPUT_INVALID",
                "校对输入、授权或词库无效",
                retryable=False,
                side_effect_state="not_sent",
            ) from exc

        async def publish_version(
            db: AsyncSession,
            task: Task,
            *,
            output: dict[str, Any],
            proposals: dict[str, Any],
            agent_run_id: UUID | None,
            origin: str,
            change_reason: str,
            local_noop: bool = False,
        ) -> dict[str, object]:
            if task.content_id != spec.content_id or task.input_manifest != context.manifest:
                raise ValueError("校对任务输入变化")
            line, raw, _, _, _, _ = await self._inputs(db, spec, lock=True)
            if quality is not None:
                await verify_text(db, quality, spec)
            prior = (
                await db.get(DocumentVersion, spec.base_version_id)
                if spec.base_version_id
                else None
            )
            if prior:
                existing = await db.get(Document, prior.document_id)
                if not existing or existing.current_version_id != prior.id:
                    raise ValueError("校对基线变化")
                doc = existing
            else:
                doc = Document(content_id=spec.content_id, kind="transcript")
                db.add(doc)
                await db.flush()
                line.corrected_document_id = doc.id
            payload: dict[str, Any] = {
                "task_code": PROMPT,
                "simulated": False,
                "segment": output,
                "proposals": proposals,
                "glossary_versions": [str(key) for key in spec.glossary_versions],
            }
            if local_noop:
                payload["local_noop"] = True
            version = DocumentVersion(
                document_id=doc.id,
                revision=prior.revision + 1 if prior else 1,
                parent_version_id=spec.base_version_id,
                origin=origin,
                body=output["corrected_text"],
                payload=payload,
                input_hash=canonical_sha256(spec.model_dump(mode="json")),
                schema_version="transcript-correction.v1",
                agent_run_id=agent_run_id,
                change_reason=change_reason,
            )
            db.add(version)
            await db.flush()
            doc.current_version_id = version.id
            db.add(VersionInput(version_id=version.id, input_version_id=raw.id, role="raw_asr"))
            for key in spec.neighbor_versions.values():
                db.add(
                    VersionInput(
                        version_id=version.id, input_version_id=key, role="correction_context"
                    )
                )
            db.add(VersionCitation(version_id=version.id, anchor_id=spec.anchor_id, position=0))
            event = TranscriptPayload(
                content_id=spec.content_id,
                anchor_id=spec.anchor_id,
                version_id=version.id,
                start_ms=line.start_ms,
                end_ms=line.end_ms,
            )
            await context.runtime.events.append(
                db,
                topic=EventTopic.TRANSCRIPT_SEGMENT_CORRECTED,
                object_id=line.id,
                payload=event.model_dump(mode="json"),
            )
            return {
                "result_version_ids": [str(version.id)],
                "anchor_id": str(spec.anchor_id),
                "simulated": False,
                "accepted_edits": len(output["edits"]),
            }

        if legacy_noop:
            local = {
                "segment_ref": SEGMENT_REF,
                "corrected_text": raw.body,
                "edits": [],
                "uncertain_terms": [],
            }
            validated = {"segments": [local]}
            path = "schemas/ai/transcript-correction.schema.json"
            self.runtime.validator.validate_output(
                validated, schema=self.runtime.resources.schema(path)
            )
            self.runtime.validator.semantic(
                "PT-002",
                validated,
                SemanticContext(
                    envelope=envelope, base_version_ref=None, approvals=request.approvals
                ),
                schema_path=path,
            )
            local["segment_ref"] = str(line.id)

            async def publish_local(db: AsyncSession, task: Task) -> dict[str, object]:
                return await publish_version(
                    db,
                    task,
                    output=local,
                    proposals={"segment_ref": SEGMENT_REF, "proposals": []},
                    agent_run_id=None,
                    origin="system",
                    change_reason="未启用自动采纳，保留原稿",
                    local_noop=True,
                )

            return ExecutionOutcome(
                TaskState.SUCCESS,
                {"accepted_edits": 0, "local_noop": True},
                publish=publish_local,
            )

        async def check() -> None:
            context.lease.check()
            async with self.runtime.database.session() as db:
                await self._inputs(db, spec)
                if quality is not None:
                    await verify_text(db, quality, spec)

        async def before_send() -> None:
            await context.runtime.record_side_effect_state(context.claim, "submitted")

        result = await self.runtime.run(
            request,
            context.claim,
            authority_check=check,
            before_send=before_send,
            frozen_snapshot=frozen,
        )
        if result.trace.reservation_ids and not result.trace.cost_unknown:
            await context.runtime.record_side_effect_state(context.claim, "confirmed")
        if result.kind == AgentOutcomeKind.WAITING_BUDGET:
            return ExecutionOutcome(
                TaskState.WAITING_BUDGET,
                {
                    "wait_reason": result.reason
                    if result.reason
                    and result.reason.startswith(("account_", "creator_", "system_"))
                    else "correction_budget_waiting"
                },
            )
        if (
            result.kind != AgentOutcomeKind.VALIDATED
            or not result.output
            or result.trace.simulated_cost
        ):
            reason = result.reason or ""
            code = "CORRECTION_FAILED"
            if reason.startswith("agent decision is invalid"):
                code = "CORRECTION_DECISION_INVALID"
            elif "unknown_ref" in reason:
                code = "CORRECTION_REFERENCE_INVALID"
            elif reason.startswith("provider finish_reason="):
                code = "CORRECTION_OUTPUT_INCOMPLETE"
            raise WorkerExecutionError(
                code,
                diagnostic(result.reason, "真实校对候选未通过验证"),
                retryable=False,
                side_effect_state="unknown" if result.trace.cost_unknown else "confirmed",
            )
        model_output = result.output
        output = apply_proposals(SEGMENT_REF, raw.body, model_output, approved, nearby)
        validated = {"segments": [output]}
        path = "schemas/ai/transcript-correction.schema.json"
        self.runtime.validator.validate_output(
            validated, schema=self.runtime.resources.schema(path)
        )
        self.runtime.validator.semantic(
            "PT-002",
            validated,
            SemanticContext(envelope=envelope, base_version_ref=None, approvals=request.approvals),
            schema_path=path,
        )
        # 模型只见本次单片的短引用，持久化时由宿主还原正式分片 ID。
        output["segment_ref"] = str(line.id)

        async def publish(db: AsyncSession, task: Task) -> dict[str, object]:
            return await publish_version(
                db,
                task,
                output=output,
                proposals=model_output,
                agent_run_id=result.trace.agent_run_id,
                origin="ai",
                change_reason="受控实时财经校对",
            )

        return ExecutionOutcome(TaskState.SUCCESS, {}, publish=publish)
