"""独立提示词评测任务：冻结 A/B 版本，保护正式数据与付费试用授权。"""

import re
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from time import perf_counter
from typing import Any, Literal, cast
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import ColumnElement, and_, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.errors import (
    AgentLimitExceeded,
    AIError,
    PromptTemplateUnsafe,
    PromptVariableError,
    ProviderNotFound,
)
from finintel.ai.models import (
    AgentLimits,
    AgentOutcomeKind,
    AgentRequest,
    ApprovalSet,
    PromptEnvelope,
    RunMode,
)
from finintel.ai.prompts import PromptSnapshot, _version_hash
from finintel.ai.resources import AIResources, canonical_sha256
from finintel.ai.runtime import AgentRuntime
from finintel.ai.scene_routing import MAX_ROUTE_OUTPUT_TOKENS
from finintel.ai.validation import SemanticContext
from finintel.config.models import AnalysisPilot, CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    PromptTemplate,
    PromptVersion,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.live_policy import LIVE_REVIEW_KINDS, authorized_session
from finintel.recording.retirement import session_processing_blocked
from finintel.runtime.models import TaskReviewDetail as ReviewResult
from finintel.runtime.models import TaskReviewSide as ReviewSide
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError
from finintel.summary_phases import EDITIONS, PROFILE_PHASES, REPLAY_PHASES
from finintel.transcription.candidates import load_seed, preserves_meaning, relevant_terms
from finintel.transcription.reading_layout import candidates
from finintel.transcription.reading_layout_jobs import (
    Window,
    _authorize,
    build_reading_envelope,
    read_window,
)
from finintel.transcription.real_correction import (
    RealCorrection,
    _asr_source,
    _dictionary,
    _neighbors,
    _session,
    build_envelope,
)

REVIEW_KIND = "prompt.test"
REAL_KINDS = LIVE_REVIEW_KINDS
REVIEW_KINDS = (REVIEW_KIND, *REAL_KINDS.values())
Mode = Literal["replay", "provider"]


class ReviewWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    candidate_version_id: UUID
    baseline_version_id: UUID
    task_code: str = Field(pattern=r"^PT-[0-9]{3}$")
    mode: Mode
    sample_version_ids: tuple[UUID, ...] = Field(default=(), max_length=100)
    review_model: Literal["flash", "pro"] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    source_run_id: UUID | None = None
    envelope: PromptEnvelope | None = None
    baseline_output: dict[str, Any] | None = None
    candidate_output: dict[str, Any] | None = None
    model_label: str | None = Field(default=None, max_length=128)
    max_cost_cny: Decimal | None = Field(default=None, gt=0, max_digits=24, decimal_places=8)
    max_output_tokens: int | None = Field(
        default=None, strict=True, ge=1, le=MAX_ROUTE_OUTPUT_TOKENS, exclude_if=lambda v: v is None
    )

    @model_validator(mode="after")
    def validate_mode(self) -> "ReviewWrite":
        if self.mode == "replay":
            if (
                self.envelope is None
                or self.envelope.task_code != self.task_code
                or self.baseline_output is None
                or self.candidate_output is None
                or not self.model_label
                or not self.model_label.strip()
                or self.review_model is not None
                or self.source_run_id is not None
                or self.max_cost_cny is not None
                or self.max_output_tokens is not None
            ):
                raise ValueError("离线回放须提供样本 envelope、两组输出与模型说明")
        elif (
            self.source_run_id is None
            or self.max_cost_cny is None
            or self.envelope is not None
            or self.baseline_output is not None
            or self.candidate_output is not None
            or self.model_label is not None
            or self.sample_version_ids
            or self.task_code not in REAL_KINDS
        ):
            raise ValueError("真实 A/B 须选择已支持的历史运行并明确本次费用上限")
        if len(set(self.sample_version_ids)) != len(self.sample_version_ids):
            raise ValueError("历史样本版本不得重复")
        if len(self.model_dump_json()) > 250_000:
            raise ValueError("评测样本超过 250 KB")
        return self


class ReviewSpec(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    template_id: UUID
    request: ReviewWrite
    baseline_ids: tuple[UUID, UUID, UUID]
    candidate_ids: tuple[UUID, UUID, UUID]
    baseline_hashes: tuple[str, str, str]
    candidate_hashes: tuple[str, str, str]
    content_id: UUID | None = None
    text_session_id: UUID | None = Field(default=None, exclude_if=lambda v: v is None)
    summary_phase: Literal["综述", "补充", "详述", "概览", "分章分页", "中间归并"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )


async def frozen_snapshots(
    db: AsyncSession, resources: AIResources, spec: ReviewSpec
) -> tuple[PromptSnapshot, PromptSnapshot]:
    def build(ids: tuple[UUID, UUID, UUID], hashes: tuple[str, str, str]) -> PromptSnapshot:
        rows = tuple(versions[id] for id in ids)
        if tuple(_version_hash(v) for v in rows) != hashes:
            raise ValueError("评测版本内容已变化")
        return PromptSnapshot(
            task=rows[2],
            global_layer=rows[0],
            finance_layer=rows[1],
            template=resources.manifest.template(spec.request.task_code),
        )

    ids = set(spec.baseline_ids + spec.candidate_ids)
    rows = (
        await db.execute(
            select(PromptTemplate.code, PromptVersion)
            .join(PromptVersion, PromptVersion.template_id == PromptTemplate.id)
            .where(PromptVersion.id.in_(ids))
        )
    ).all()
    versions = {version.id: version for _, version in rows}
    if set(versions) != ids:
        raise ValueError("评测版本已不存在")
    codes = {version.id: code for code, version in rows}
    request = spec.request
    changes = [
        (old, new)
        for old, new in zip(spec.baseline_ids, spec.candidate_ids, strict=True)
        if old != new
    ]
    # 回滚会追加新版。允许原基线退役、已排队的候选被丢弃，仍须只替换同一模板的一层。
    if (
        tuple(codes[id] for id in spec.baseline_ids) != ("G-001", "F-001", request.task_code)
        or any(versions[id].state not in ("published", "retired") for id in spec.baseline_ids)
        or changes != [(request.baseline_version_id, request.candidate_version_id)]
        or versions[request.baseline_version_id].template_id != spec.template_id
        or versions[request.candidate_version_id].template_id != spec.template_id
    ):
        raise ValueError("评测基线、候选或模板归属不一致")
    return build(spec.baseline_ids, spec.baseline_hashes), build(
        spec.candidate_ids, spec.candidate_hashes
    )


async def current_snapshot(
    db: AsyncSession, resources: AIResources, task_code: str
) -> PromptSnapshot:
    rows = dict(
        (
            await db.execute(
                select(PromptTemplate.code, PromptVersion)
                .join(PromptVersion, PromptVersion.template_id == PromptTemplate.id)
                .where(
                    PromptTemplate.code.in_(("G-001", "F-001", task_code)),
                    PromptVersion.state == "published",
                )
            )
        ).all()
    )
    if set(rows) != {"G-001", "F-001", task_code}:
        raise ValueError("缺少已发布的任务或公共层版本")
    return PromptSnapshot(
        rows[task_code], rows["G-001"], rows["F-001"], resources.manifest.template(task_code)
    )


def review_source_blocked() -> ColumnElement[bool]:
    """候选、建单和执行复核使用相同的直播删除范围，独立回放不依赖历史任务。"""
    return (
        select(LiveSession.id)
        .where(LiveSession.content_id == Task.content_id, session_processing_blocked())
        .correlate(Task)
        .exists()
    )


async def source_task(db: AsyncSession, run_id: UUID, task_code: str) -> tuple[AgentRun, Task]:
    row = (
        await db.execute(
            select(AgentRun, Task)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .join(Task, Task.id == TaskAttempt.task_id)
            .where(
                AgentRun.id == run_id,
                AgentRun.agent_kind == task_code,
                ~Task.kind.in_(REVIEW_KINDS),
                ~review_source_blocked(),
            )
        )
    ).one_or_none()
    if row is None or row.Task.content_id is None or row.AgentRun.state != "VALIDATED":
        raise ValueError("历史运行不存在、未通过验证、没有正式内容归属或本场录制已删除")
    return row.AgentRun, row.Task


async def build_spec(
    db: AsyncSession, resources: AIResources, template: PromptTemplate, body: ReviewWrite
) -> ReviewSpec:
    baseline = await current_snapshot(db, resources, body.task_code)
    index = {"G-001": 0, "F-001": 1, body.task_code: 2}.get(template.code)
    if index is None or baseline.versions[index].id != body.baseline_version_id:
        raise ValueError("评测场景或发布基线已变化")
    candidate = await db.get(PromptVersion, body.candidate_version_id)
    if (
        candidate is None
        or candidate.template_id != template.id
        or candidate.state not in ("draft", "retired")
    ):
        raise ValueError("请选择当前模板的草稿或历史版本")
    candidate_rows = list(baseline.versions)
    candidate_rows[index] = candidate
    content_id = None
    phase = None
    text_session_id = None
    if body.source_run_id:
        source_code = "PT-010" if body.task_code == "PT-027" else body.task_code
        source, task = await source_task(db, body.source_run_id, source_code)
        content_id = task.content_id
        if source_code in {"PT-025", "PT-026"}:
            if content_id is None:
                raise ValueError("缺少校对或分段内容")
            text_session_id = (
                await db.execute(
                    select(LiveSession.id).where(
                        LiveSession.content_id == content_id,
                        LiveSession.ended_at.is_not(None),
                        LiveSession.state.in_(("CLOSED", "INTERRUPTED")),
                    )
                )
            ).scalar_one_or_none()
            if text_session_id is None:
                raise ValueError("只能选择已结束的校对或分段场次")
        if source_code in {"PT-003", "PT-004", "PT-010"}:
            meta = task.input_manifest["semantic_inputs"]
            if (
                task.input_manifest.get("runtime_handler") != "live.analysis"
                or meta.get("code") != source_code
            ):
                raise ValueError("不接受非正式分析样本")
            if source_code == "PT-010" and body.task_code == "PT-010":
                recorded = source.model_snapshot.get("request_profile")
                if recorded is not None and (
                    not isinstance(recorded, str) or recorded not in PROFILE_PHASES
                ):
                    raise ValueError("未知总结画像")
                phase = (
                    source.input_manifest.get("analysis_payload", {}).get("edition")
                    or meta.get("edition")
                    or PROFILE_PHASES.get(str(recorded))
                )
                if phase not in REPLAY_PHASES:
                    raise ValueError("请选择分阶段整场总结样本")
            live = await db.get(LiveSession, UUID(meta["session_id"]))
            if (
                not live
                or live.content_id != content_id
                or live.state != "CLOSED"
                or not live.ended_at
            ):
                raise ValueError("只允许回放已关闭的直播")

    if body.sample_version_ids:
        found = set(
            (
                await db.scalars(
                    select(DocumentVersion.id).where(
                        DocumentVersion.id.in_(body.sample_version_ids)
                    )
                )
            ).all()
        )
        if found != set(body.sample_version_ids):
            raise ValueError("历史样本版本不存在")
    return ReviewSpec(
        summary_phase=phase,
        text_session_id=text_session_id,
        template_id=template.id,
        request=body,
        baseline_ids=cast(tuple[UUID, UUID, UUID], tuple(v.id for v in baseline.versions)),
        candidate_ids=cast(tuple[UUID, UUID, UUID], tuple(v.id for v in candidate_rows)),
        baseline_hashes=cast(
            tuple[str, str, str], tuple(_version_hash(v) for v in baseline.versions)
        ),
        candidate_hashes=cast(
            tuple[str, str, str], tuple(_version_hash(v) for v in candidate_rows)
        ),
        content_id=content_id,
    )


def validate_domain(template: str, envelope: PromptEnvelope, output: dict[str, Any]) -> None:
    """保留受控试用发布前的额外领域不变量。"""
    if template == "PT-004":
        entries = output["entries"]
        refs = [r for e in entries for r in e["anchor_refs"]]
        if refs != [a.ref for a in envelope.anchors] or any(
            e["state"] != "closed" for e in entries
        ):
            raise ValueError("最终时间轴缺少有序闭合的引用")
    if template == "PT-003":
        new_refs = {a.ref for a in envelope.anchors}
        used: list[str] = []
        for op in output["operations"]:
            if op["op"] not in envelope.payload["allowed_operations"]:
                raise ValueError("不允许的时间轴操作")
            used.extend(r for r in op.get("entry", op).get("anchor_refs", []) if r in new_refs)
        if set(used) != new_refs or len(used) != len(new_refs):
            raise ValueError("增量时间轴未完整引用新增片段")
    if template == "PT-010" and "edition" in envelope.payload:
        from finintel.timeline.edition import validate_edition
        from finintel.timeline.hierarchy import SummaryNode

        phase = envelope.payload["edition"]
        if phase not in EDITIONS or not output["sections"]:
            raise ValueError("缺少有效阶段或章节")
        validate_edition(output, SummaryNode((), envelope.payload, True))
        if output.get("brief_evidence_refs") or any(
            section.get("kind") != "creator_statement"
            or section.get("evidence_refs")
            or not section.get("anchor_refs")
            for section in output["sections"]
        ):
            raise ValueError("逐字稿仅支持有原文依据的博主陈述")
        originals = {a.text.strip() for a in envelope.anchors}
        if any(section["text"].strip() in originals for section in output["sections"]):
            raise ValueError("不可直接复述逐字稿")
    if template == "PT-025":
        segments = envelope.payload["segments"]
        if len(segments) != 1 or output["segment_ref"] != segments[0]["segment_ref"]:
            raise ValueError("候选校对返回了样本外分片")
        raw = segments[0]["raw_text"]
        for proposal in output["proposals"]:
            if proposal["original"] not in raw:
                raise ValueError("候选原词不在真实原稿")
            if not proposal["uncertain"] and not preserves_meaning(
                raw, raw.replace(proposal["original"], proposal["replacement"], 1)
            ):
                raise ValueError("校对候选可能改变原意，须保留疑词")
            if not proposal["uncertain"] and re.findall(r"\d+", proposal["original"]) != re.findall(
                r"\d+", proposal["replacement"]
            ):
                raise ValueError("候选校对未经依据修改数字")
    if template == "PT-026":
        options = envelope.payload["candidates"]
        refs = [item["boundary_ref"] for item in options]
        sentences, paragraphs = output["sentence_end_refs"], output["paragraph_end_refs"]
        for chosen in (sentences, paragraphs):
            if len(set(chosen)) != len(chosen) or any(ref not in refs for ref in chosen):
                raise ValueError("重复或未知语义断点")
            if chosen != sorted(chosen, key=refs.index):
                raise ValueError("断点顺序错误")
        allowed = {
            item["boundary_ref"]
            for item in options
            if item.get("kind") == "terminal" or item.get("required") is True
        }
        if not set(sentences) <= allowed:
            raise ValueError("句子只能在句末标点或不可跨越的中断边界结束")
        if not set(paragraphs) <= set(sentences):
            raise ValueError("段落必须结束于完整句子")
        if not {item["boundary_ref"] for item in options if item["required"]} <= set(paragraphs):
            raise ValueError("缺少必须的断点")


NO_TOOLS = ApprovalSet(
    task_allowed_tools=frozenset(),
    user_authorized_tools=frozenset(),
    provider_capabilities=frozenset(),
)


type _ModelIdentity = tuple[str, str, str, str | None, int | None, int | None]


class PromptReviewHandler:
    def __init__(
        self,
        runtime: AgentRuntime,
        seed_path: Path,
        analysis_pilot: AnalysisPilot | None = None,
        *,
        correction_pilot: CorrectionPilot | None = None,
        reading_pilot: ReadingLayoutPilot | None = None,
    ) -> None:
        self.analysis_pilot = analysis_pilot
        self.correction_pilot = correction_pilot
        self.reading_pilot = reading_pilot
        self.runtime = runtime
        self.seed_path = seed_path

    def _model_identity(self, role: str) -> _ModelIdentity:
        registration = self.runtime.providers.registration_for_role(role)
        return (
            registration.provider_name,
            registration.model_id,
            registration.config_version,
            registration.provider_config_id,
            registration.runtime_revision,
            registration.credential_revision,
        )

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        context.lease.check()
        spec = ReviewSpec.model_validate(context.manifest["semantic_inputs"])
        async with self.runtime.database.session() as db:
            # 即使历史授权或输入已经失效，也不能把已有预留误报为未发送。
            if spec.request.mode == "provider":
                prior = await db.scalar(
                    select(UsageReservation.id)
                    .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                    .where(
                        TaskAttempt.task_id == context.claim.task_id,
                        UsageReservation.state.in_(("reserved", "submitted", "unknown", "settled")),
                    )
                    .limit(1)
                )
                if prior:
                    raise WorkerExecutionError(
                        "PROMPT_REVIEW_PRIOR_USAGE",
                        "历史评测已经有费用或预留，请对账后新建评测",
                        retryable=False,
                        side_effect_state="unknown",
                    )
            try:
                baseline, candidate = await frozen_snapshots(db, self.runtime.resources, spec)
            except ValueError as error:
                raise WorkerExecutionError(
                    "PROMPT_REVIEW_SNAPSHOT_INVALID",
                    str(error)[:500],
                    retryable=False,
                    side_effect_state="not_sent" if spec.request.mode == "provider" else "none",
                ) from error
        body = spec.request
        if body.mode == "replay":
            if context.task_kind != REVIEW_KIND:
                raise ValueError("离线评测任务类型不符")
            assert body.envelope is not None
            assert body.baseline_output is not None
            assert body.candidate_output is not None
            if not body.baseline_output or not body.candidate_output:
                raise WorkerExecutionError(
                    "PROMPT_REVIEW_INCOMPLETE",
                    "离线回放缺少基线或候选输出",
                    retryable=False,
                    side_effect_state="none",
                )
            samples = body.sample_version_ids
            old = self.replay_side(
                baseline, body.envelope, body.baseline_output, body.model_label or ""
            )
            new = self.replay_side(
                candidate, body.envelope, body.candidate_output, body.model_label or ""
            )
        else:
            if context.task_kind != REAL_KINDS[body.task_code]:
                raise ValueError("真实评测任务类型不符")
            try:
                request = await self.provider_request(spec)
                # 两侧使用同一份冻结输入。候选不支持该阶段时，在基线计费前退出。
                self.runtime.compiler.compile(candidate, request.envelope)
                model_identity = self._model_identity(request.model_role)
            except (AIError, ValueError, KeyError, TypeError) as error:
                raise WorkerExecutionError(
                    "PROMPT_REVIEW_SOURCE_UNAVAILABLE",
                    str(error)[:500],
                    retryable=False,
                    side_effect_state="not_sent",
                ) from error
            samples = request.input_version_ids
            old = await self.provider_side(context, spec, baseline, request, model_identity, "基线")
            new = await self.provider_side(
                context, spec, candidate, request, model_identity, "候选"
            )
            if old.agent_run_id == new.agent_run_id:
                raise WorkerExecutionError(
                    "PROMPT_REVIEW_INCOMPLETE",
                    "基线和候选不能使用同一运行，请核对两侧记录",
                    retryable=False,
                    side_effect_state="unknown",
                )
        report = ReviewResult(
            mode=body.mode,
            task_code=body.task_code,
            sample_version_ids=samples,
            baseline=old,
            candidate=new,
            safe_to_review=old.valid and new.valid and bool(samples),
        )
        return ExecutionOutcome(
            # 任务交付的是双侧评测报告。发布仍须单独核验 safe_to_review 和冻结证据。
            TaskState.SUCCESS,
            {
                "prompt_review": report.model_dump(mode="json"),
                "result_resource_url": f"/prompts/{spec.template_id}",
            },
        )

    def replay_side(
        self, snapshot: PromptSnapshot, envelope: PromptEnvelope, output: dict[str, Any], model: str
    ) -> ReviewSide:
        start = perf_counter()
        reason = None
        try:
            compiled = self.runtime.compiler.compile(snapshot, envelope)
        except (AIError, ValueError, KeyError, TypeError) as error:
            raise WorkerExecutionError(
                "PROMPT_REVIEW_COMPILE_FAILED",
                str(error)[:500],
                retryable=False,
                side_effect_state="none",
            ) from error
        try:
            self.runtime.validator.validate_output(output, schema=compiled.output_schema)
            self.runtime.validator.semantic(
                snapshot.template.code,
                output,
                SemanticContext(
                    envelope,
                    envelope.payload.get("base_version_ref"),
                    NO_TOOLS,
                    template_body=snapshot.task.body,
                ),
                schema_path=snapshot.template.output_schema,
            )
            validate_domain(snapshot.template.code, envelope, output)
        except (AIError, ValueError, KeyError, TypeError) as error:
            reason = str(error)[:500]
        return ReviewSide(
            valid=reason is None,
            output=output,
            reason=reason,
            elapsed_ms=round((perf_counter() - start) * 1000),
            model=model,
        )

    async def provider_request(self, spec: ReviewSpec) -> AgentRequest:
        body = spec.request
        assert body.source_run_id is not None
        if body.task_code in ("PT-003", "PT-004", "PT-010"):
            from finintel.timeline.review import analysis_request

            if self.analysis_pilot is None:
                raise ValueError("当前 Worker 未授权直播分析")
            return await analysis_request(self.runtime, spec, self.analysis_pilot)
        if body.task_code == "PT-027":
            from finintel.timeline.partial_report import partial_report_review_request

            if self.analysis_pilot is None:
                raise ValueError("当前 Worker 未授权直播分析")
            return await partial_report_review_request(self.runtime, spec, self.analysis_pilot)
        role = "live_correction" if body.task_code == "PT-025" else "live_reading_layout"
        registration = self.runtime.providers.registration_for_role(role)
        if not isinstance(registration.provider, DeepSeekCorrectionProvider):
            raise ValueError("当前 Worker 未配置该场景的真实评测授权")
        # Flash 路由按模型共用注册与并发池。授权场次和限额必须分别来自业务阶段。
        pilot = self.correction_pilot if body.task_code == "PT-025" else self.reading_pilot
        if pilot is None:
            raise ValueError("当前 Worker 未配置该阶段的文字评测授权")
        return await self.text_request(spec, pilot)

    async def text_request(
        self, spec: ReviewSpec, pilot: CorrectionPilot | ReadingLayoutPilot
    ) -> AgentRequest:
        """预检与 Worker 每次外发前均从原任务核验单场授权和输入。"""
        body = spec.request
        if (
            body.mode != "provider"
            or body.source_run_id is None
            or body.task_code not in ("PT-025", "PT-026")
        ):
            raise ValueError("缺少真实校对或分段评测来源")
        role = "live_correction" if body.task_code == "PT-025" else "live_reading_layout"
        async with self.runtime.database.session() as db:
            run, task = await source_task(db, body.source_run_id, body.task_code)
            if task.content_id != spec.content_id:
                raise ValueError("历史样本归属已变化")
            assert task.content_id is not None
            if pilot.session_id == "account":
                expected_kind, expected_handler = (
                    ("live_segment.correct", "live_correct_real")
                    if body.task_code == "PT-025"
                    else ("transcript.reading_layout", "transcript.reading_layout")
                )
                if (
                    spec.text_session_id is None
                    or task.kind != expected_kind
                    or task.input_manifest.get("runtime_handler") != expected_handler
                    or run.model_snapshot.get("provider") != "deepseek"
                ):
                    raise ValueError("评测必须绑定单场正式文字任务")
                authorized_id = await authorized_session(
                    db, task.content_id, "correction" if body.task_code == "PT-025" else "reading"
                )
                if authorized_id != spec.text_session_id:
                    raise ValueError("本场文字处理授权已失效")
                pilot = pilot.model_copy(update={"session_id": authorized_id})
            if isinstance(pilot.session_id, str) or (
                spec.text_session_id is not None and pilot.session_id != spec.text_session_id
            ):
                raise ValueError("自动处理未授权历史样本评测")
            live = await db.get(LiveSession, pilot.session_id)
            if (
                live is None
                or live.content_id != task.content_id
                or live.ended_at is None
                or live.state not in ("CLOSED", "INTERRUPTED")
            ):
                raise ValueError("仅允许已经结束且目前仍获试用授权的场次")
            source_as_of = datetime.fromisoformat(str(run.input_manifest["as_of"]))
            correction_cap = reading_cap = None
            if body.task_code == "PT-025" and isinstance(pilot, CorrectionPilot):
                if await _session(db, pilot) is None:
                    raise ValueError("本场录制已删除，无法使用历史校对样本")
                source = RealCorrection.model_validate(task.input_manifest["semantic_inputs"])
                line = await db.get(TranscriptSegment, source.segment_id)
                raw = await db.get(DocumentVersion, source.raw_version_id)
                doc = await db.get(Document, line.raw_document_id) if line else None
                anchor = await db.get(SourceAnchor, source.anchor_id)
                if (
                    source.session_id != live.id
                    or source.content_id != live.content_id
                    or line is None
                    or line.content_id != live.content_id
                    or doc is None
                    or doc.content_id != live.content_id
                    or doc.kind != "raw_asr"
                    or doc.state != "active"
                    or raw is None
                    or raw.document_id != line.raw_document_id
                    or anchor is None
                    or anchor.source_version_id != raw.id
                    or anchor.quote_text != raw.body
                    or raw.payload.get("simulated") is not False
                    or await _asr_source(db, source.content_id, line.id, raw.id, anchor.id) is None
                ):
                    raise ValueError("历史校对原稿证据无法核验")
                neighbors = await _neighbors(db, line)
                nearby = {}
                for side, version_id in source.neighbor_versions.items():
                    if side not in neighbors or neighbors[side][0] != version_id:
                        raise ValueError("历史相邻原稿版本已变化")
                    nearby[side] = neighbors[side][1]
                seed = load_seed(self.seed_path)

                if source.seed_hash != canonical_sha256(
                    [entry.model_dump(mode="json") for entry in seed]
                ):
                    raise ValueError("历史词库种子已变化")
                terms, creator = await _dictionary(
                    db, live.creator_id, source.glossary_versions, seed
                )
                selected, personal, _ = relevant_terms(raw.body, nearby, terms, creator)
                envelope = build_envelope(line, raw, source, nearby, selected, personal)
                inputs = (raw.id, *source.neighbor_versions.values())
                correction_cap = (task.content_id, pilot.limit_cny, pilot.max_calls)
            elif body.task_code == "PT-026" and isinstance(pilot, ReadingLayoutPilot):
                await _authorize(db, task.content_id, pilot)
                window = Window.model_validate(task.input_manifest["semantic_inputs"])
                if window.content_id != task.content_id:
                    raise ValueError("历史语义分段归属不匹配")
                lines = await read_window(db, window.content_id, window.part_no, window.window)
                if not await window.matches(db, lines):
                    raise ValueError("历史语义分段窗口已变化，请核对版本和音频缺口")
                options = candidates(lines, window.window, window.audio_gap_after)
                envelope = build_reading_envelope(lines, options, window)
                inputs = tuple(dict.fromkeys(line.version_id for line in lines))
                reading_cap = (task.content_id, pilot.limit_cny, pilot.max_calls)
            else:
                raise ValueError("真实评测模型与授权场景不匹配")
        envelope = envelope.model_copy(update={"as_of": source_as_of})
        # 同文也可能对应不同的原稿、相邻片或分段版本。与业务运行的有序清单逐项核对。
        if (
            not inputs
            or run.input_manifest.get("input_version_ids") != [str(v) for v in inputs]
            or canonical_sha256(envelope.model_dump(mode="json"))
            != run.input_manifest.get("envelope_hash")
        ):
            raise ValueError("无法精确重建历史输入，请选择其他样本")
        return AgentRequest(
            task_code=body.task_code,
            model_role=role + (".pro" if body.review_model == "pro" else ""),
            mode=RunMode.PIPELINE,
            envelope=envelope,
            input_version_ids=inputs,
            approvals=NO_TOOLS,
            limits=AgentLimits(max_rounds=1, max_tool_calls=0),
            correction_content_cap=correction_cap,
            reading_content_cap=reading_cap,
        )

    async def provider_side(
        self,
        context: ExecutionContext,
        spec: ReviewSpec,
        snapshot: PromptSnapshot,
        request: AgentRequest,
        model_identity: _ModelIdentity,
        label: Literal["基线", "候选"],
    ) -> ReviewSide:
        start = perf_counter()
        max_cost = spec.request.max_cost_cny
        assert max_cost is not None

        submitted = False

        def check_model() -> None:
            try:
                identity = self._model_identity(request.model_role)
            except ProviderNotFound as error:
                raise AgentLimitExceeded("评测模型已不可用") from error
            if identity != model_identity:
                raise AgentLimitExceeded("评测模型配置已变化")

        async def check() -> None:
            context.lease.check()
            try:
                current = await self.provider_request(spec)
            except (ProviderNotFound, ValueError, KeyError, TypeError) as error:
                # AgentRuntime 在预留后仍会复核。走其明确未发送的释放和运行终止路径。
                raise AgentLimitExceeded("历史样本或授权无法复核") from error
            if current != request:
                raise AgentLimitExceeded("历史样本或授权发生变化")
            check_model()

        async def before_send() -> None:
            nonlocal submitted
            async with self.runtime.database.session() as db:
                reserved = await db.scalar(
                    select(func.coalesce(func.sum(UsageReservation.estimated_amount), 0))
                    .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                    .where(
                        TaskAttempt.task_id == context.claim.task_id,
                        UsageReservation.state.in_(("reserved", "submitted", "unknown", "settled")),
                    )
                )
            if reserved is None or reserved > max_cost:
                raise AgentLimitExceeded("超过本次评测费用上限")
            await context.runtime.record_side_effect_state(context.claim, "submitted")
            check_model()
            submitted = True

        try:
            result = await self.runtime.run(
                request,
                context.claim,
                authority_check=check,
                before_send=before_send,
                frozen_snapshot=snapshot,
            )
        except (
            AgentLimitExceeded,
            ProviderNotFound,
            PromptVariableError,
            PromptTemplateUnsafe,
        ) as error:
            if submitted:
                raise WorkerExecutionError(
                    "PROMPT_REVIEW_UNKNOWN_USAGE",
                    f"{label}已提交，请先对账",
                    retryable=False,
                    side_effect_state="unknown",
                ) from error
            raise WorkerExecutionError(
                "PROMPT_REVIEW_SOURCE_UNAVAILABLE",
                str(error)[:500],
                retryable=False,
                side_effect_state="confirmed" if label == "候选" else "not_sent",
            ) from error
        trace = result.trace
        if trace.cost_unknown or result.kind == AgentOutcomeKind.UNKNOWN_EXTERNAL:
            raise WorkerExecutionError(
                "PROMPT_REVIEW_UNKNOWN_USAGE",
                f"{label}调用费用未知，请先对账",
                retryable=False,
                side_effect_state="unknown",
            )
        # 只有运行时解析出的明确拒绝可作为候选结论。基线无输出仍不发起候选调用。
        refusal = (
            result.kind == AgentOutcomeKind.PARTIAL
            and result.output is None
            and bool(result.reason and result.reason.strip())
            and result.limitations == (result.reason,)
        )
        valid = result.kind == AgentOutcomeKind.VALIDATED and bool(result.output)
        if trace.simulated_cost or not (valid or (label == "候选" and refusal)):
            raise WorkerExecutionError(
                "PROMPT_REVIEW_INCOMPLETE",
                f"{label}未获得可比输出：{result.reason or result.kind.value}"[:500],
                retryable=False,
                side_effect_state="confirmed"
                if label == "候选" or trace.reservation_ids
                else "not_sent",
            )
        reason = result.reason
        if valid and result.output is not None:
            try:
                validate_domain(request.task_code, request.envelope, result.output)
            except (ValueError, KeyError, TypeError) as error:
                reason, valid = str(error), False
        # 保留未结算和缺账本的预留，避免只看已结算的子集便放行下一侧。
        versions = spec.baseline_ids if label == "基线" else spec.candidate_ids
        async with self.runtime.database.session() as db:
            receipts = list(
                await db.execute(
                    select(UsageReservation.id, UsageLedger.budget_amount)
                    .select_from(UsageReservation)
                    .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                    .outerjoin(
                        UsageLedger,
                        and_(
                            UsageLedger.reservation_id == UsageReservation.id,
                            UsageReservation.state == "settled",
                            UsageLedger.usage.contains(
                                {"simulated": False, "real_supplier_spend": True}
                            ),
                        ),
                    )
                    .where(
                        AgentRun.task_attempt_id == context.claim.attempt_id,
                        AgentRun.id == trace.agent_run_id,
                        AgentRun.agent_kind == request.task_code,
                        AgentRun.state == ("PARTIAL" if refusal else "VALIDATED"),
                        AgentRun.input_manifest["prompt_version_ids"] == [str(v) for v in versions],
                        AgentRun.input_manifest["input_version_ids"]
                        == [str(v) for v in request.input_version_ids],
                        UsageReservation.state != "released",
                    )
                )
            )
        if (
            not receipts
            or len(receipts) != len(trace.reservation_ids)
            or len(receipts) != len(set(trace.reservation_ids))
            or any(amount is None for _, amount in receipts)
            or {key for key, _ in receipts} != set(trace.reservation_ids)
        ):
            raise WorkerExecutionError(
                "PROMPT_REVIEW_UNKNOWN_USAGE",
                f"{label}调用缺少可核对的结算凭据，请先对账",
                retryable=False,
                side_effect_state="unknown",
            )
        return ReviewSide(
            valid=valid,
            output=result.output,
            reason=reason,
            elapsed_ms=round((perf_counter() - start) * 1000),
            model=model_identity[1],
            agent_run_id=result.trace.agent_run_id,
            input_tokens=result.trace.token_usage.input_tokens,
            output_tokens=result.trace.token_usage.output_tokens,
            cost_cny=str(sum(amount for _, amount in receipts)),
        )
