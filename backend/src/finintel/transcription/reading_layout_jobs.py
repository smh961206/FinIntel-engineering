"""Offline-first PT-026 jobs, using the ordinary AgentRuntime/Task and version store.

Real provider calls remain disabled until a separate budget/scope pilot is approved.
"""

from collections.abc import Sequence
from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import Boolean, Row, Text, and_, column, or_, select, values
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.models import (
    AgentLimits,
    AgentOutcomeKind,
    AgentRequest,
    ApprovalSet,
    PromptEnvelope,
    RunMode,
)
from finintel.ai.providers import FakeProvider
from finintel.ai.resources import canonical_sha256
from finintel.ai.runtime import AgentRuntime
from finintel.config.models import ASRNextLive, CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    Content,
    Document,
    DocumentVersion,
    LiveSession,
    PromptTemplate,
    PromptVersion,
    RecordingRun,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
    VersionInput,
)
from finintel.live_health import blocks_text_closeout
from finintel.pipeline_observation import observe_submission
from finintel.recording.audio_status import audio_dispatch_confirmed
from finintel.recording.retirement import processing_blocked, recording_files_retired
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.models import EventTopic, ResourcePayload
from finintel.runtime.service import TaskDraft, TaskRuntime, TaskView
from finintel.runtime.states import TASK_TERMINAL_STATES, TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from .pilot import bind_text_pilot
from .reading_layout import (
    SCHEMA_VERSION,
    WINDOW_SIZE,
    BoundarySelection,
    Candidate,
    SourceLine,
    candidates,
    compile_selection,
    complete_sentence_end,
    document_id,
    fixture_selection,
    input_digest,
    needs_semantic_selection,
    system_selection,
    target_lines,
    window_boundaries,
)
from .reading_query import audio_boundaries, line_query
from .real_correction import corrections_pending, remaining_corrections

KIND = "transcript.reading_layout"
PROMPT = "PT-026"
SIGNATURE = "PT-026:1.0.0:fake-v1"
MODEL_ROLE = "live_reading_layout"


class Window(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    content_id: UUID
    part_no: int = Field(gt=0)
    window: int = Field(ge=0)
    digest: str
    prompt_version_ids: tuple[UUID, UUID, UUID]
    fake_output: BoundarySelection | None = None
    pilot_hash: str | None = None
    # 保留旧版无中断窗口的幂等键与输入快照。正文摘要仍只描述源版本。
    audio_gap_after: tuple[int, ...] = Field(default=(), exclude_if=lambda value: not value)

    async def matches(
        self, db: AsyncSession, lines: tuple[SourceLine, ...], *, lock: bool = False
    ) -> bool:
        if input_digest(lines) != self.digest:
            return False
        boundaries = await audio_boundaries(db, self.content_id, lock=lock)
        return self.audio_gap_after == window_boundaries(lines, boundaries)


async def read_window(
    db: AsyncSession,
    content_id: UUID,
    part_no: int,
    window: int,
    *,
    lock: bool = False,
) -> tuple[SourceLine, ...]:
    segment = TranscriptSegment
    first = max(0, window * WINDOW_SIZE - 1)
    last = (window + 1) * WINDOW_SIZE
    filters = (
        segment.content_id == content_id,
        segment.part_no == part_no,
        segment.sequence_no >= first,
        segment.sequence_no <= last,
    )
    if lock:
        await db.execute(
            select(segment.id).where(*filters).order_by(segment.sequence_no).with_for_update()
        )
    rows = (await db.execute(line_query(content_id).where(*filters))).mappings().all()
    return tuple(SourceLine.model_validate(row) for row in rows)


async def prompt_versions(db: AsyncSession) -> tuple[UUID, UUID, UUID]:
    rows = dict(
        (
            await db.execute(
                select(PromptTemplate.code, PromptVersion.id)
                .join(PromptVersion, PromptVersion.template_id == PromptTemplate.id)
                .where(
                    PromptTemplate.code.in_(("G-001", "F-001", PROMPT)),
                    PromptVersion.state == "published",
                )
            )
        ).all()
    )
    if set(rows) != {"G-001", "F-001", PROMPT}:
        raise ValueError("语义分段提示词版本未发布")
    return rows["G-001"], rows["F-001"], rows[PROMPT]


async def enqueue_reading_layout(
    runtime: TaskRuntime,
    content_id: UUID,
    part_no: int,
    window: int,
    *,
    fake_output: BoundarySelection | None = None,
    pilot: ReadingLayoutPilot | None = None,
) -> TaskView:
    """Explicit offline entry point; the normal task worker runs and publishes it."""
    if pilot is not None and fake_output is not None:
        raise ValueError("真实分段不能注入 Fake 结果")
    async with runtime.database.session() as db:
        if pilot is not None:
            await _authorize(db, content_id, pilot)
        lines = await read_window(db, content_id, part_no, window)
        breaks = window_boundaries(lines, await audio_boundaries(db, content_id))
        prompts = await prompt_versions(db)
    return await runtime.create_task(
        _layout_draft(content_id, part_no, window, lines, prompts, fake_output, pilot, breaks)
    )


def _layout_draft(
    content_id: UUID,
    part_no: int,
    window: int,
    lines: tuple[SourceLine, ...],
    prompts: tuple[UUID, UUID, UUID],
    fake_output: BoundarySelection | None,
    pilot: ReadingLayoutPilot | None,
    audio_gap_after: tuple[int, ...] = (),
) -> TaskDraft:
    if not target_lines(lines, window):
        raise ValueError("缺少目标逐字稿窗口")
    spec = Window(
        content_id=content_id,
        part_no=part_no,
        window=window,
        digest=input_digest(lines),
        prompt_version_ids=prompts,
        fake_output=fake_output,
        audio_gap_after=audio_gap_after,
        pilot_hash=canonical_sha256(pilot.model_dump(mode="json")) if pilot else None,
    )
    return TaskDraft(
        kind=KIND,
        queue="realtime_analysis",
        workflow_key="transcript_reading",
        workflow_version="1.0",
        scope_key=str(document_id(content_id, part_no, window)),
        node_id="semantic_boundaries",
        content_id=content_id,
        handler=KIND,
        semantic_inputs=spec.model_dump(mode="json"),
        config_signature=spec.pilot_hash or SIGNATURE,
        external_side_effects=pilot is not None
        and needs_semantic_selection(candidates(lines, window, audio_gap_after)),
    )


async def _authorize(db: AsyncSession, content_id: UUID, pilot: ReadingLayoutPilot) -> None:
    live = await db.get(LiveSession, pilot.session_id)
    content = await db.get(Content, content_id)
    if (
        not live
        or live.content_id != content_id
        or (live.ended_at is not None and await processing_blocked(db, live.id))
        or not content
        or content.archived_at
        or content.merged_into_id
    ):
        raise ValueError("分段授权场次或内容不符")


async def audio_drained(db: AsyncSession, live: LiveSession, completed: dict[UUID, str]) -> bool:
    """重启后由音频扫描器先复核终场清单，再允许无后文的尾窗入队。"""
    rows = list(
        await db.execute(
            select(RecordingRun, recording_files_retired()).where(
                RecordingRun.session_id == live.id
            )
        )
    )
    runs = [run for run, retired in rows if not retired]
    if rows and not runs:
        # 删除全部目录不能成为新的尾窗或付费总结触发条件。
        return False
    for run in runs:
        info = run.process_info
        if run.ended_at is None or info.get("deferred_archive"):
            return False
        if info.get("audio_batches") and (
            not audio_dispatch_confirmed(info) or completed.get(run.id) != info["manifest_sha256"]
        ):
            return False
    pending = await db.scalar(
        select(Task.id)
        .where(
            Task.content_id == live.content_id,
            Task.kind == "live_segment.asr",
            blocks_text_closeout(),
        )
        .limit(1)
    )
    return pending is None


async def _blocked_layouts(db: AsyncSession, content_id: UUID, drafts: list[TaskDraft]) -> set[str]:
    """按页一次匹配同场窗口和摘要。保留每个候选各自的外呼许可及版本键。"""
    if not drafts:
        return set()
    pending = values(
        column("scope", Text),
        column("digest", Text),
        column("draft_key", Text),
        column("external", Boolean),
        name="layout_candidates",
    ).data(
        [
            (
                draft.scope_key,
                draft.semantic_inputs["digest"],
                draft.idempotency_key(),
                draft.external_side_effects,
            )
            for draft in drafts
        ]
    )
    # 不按任务执行相关子查询。任一尝试未决，或换版重试遇到已结算失败，均拦截该候选。
    query = (
        select(pending.c.draft_key)
        .select_from(pending)
        .join(
            Task,
            and_(
                Task.kind == KIND,
                Task.content_id == content_id,
                Task.input_manifest["scope_key"].astext == pending.c.scope,
                Task.input_manifest["semantic_inputs"]["digest"].astext == pending.c.digest,
            ),
        )
        .outerjoin(TaskAttempt, TaskAttempt.task_id == Task.id)
        .outerjoin(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
        .outerjoin(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
        .where(
            or_(
                Task.state.not_in(TASK_TERMINAL_STATES),
                UsageReservation.state.in_(("reserved", "submitted", "unknown")),
                and_(
                    pending.c.external,
                    Task.idempotency_key != pending.c.draft_key,
                    Task.state.in_(("FAILED", "CANCELLED")),
                    Task.input_manifest["external_side_effects"].as_boolean(),
                    UsageReservation.state == "settled",
                ),
            )
        )
        .distinct()
    )
    return set(await db.scalars(query))


async def settled_layout_failure(db: AsyncSession, draft: TaskDraft) -> UUID | None:
    key = draft.idempotency_key()
    return (await _layout_failures(db, draft.content_id, [key])).get(key)


async def _layout_failures(
    db: AsyncSession, content_id: UUID | None, keys: list[str]
) -> dict[str, UUID]:
    """不同窗口单独核验证据，不能跨任务拼接账本或以已结算覆盖未决。"""
    if not keys:
        return {}
    rows = (
        await db.execute(
            select(
                Task.idempotency_key,
                Task.id.label("task_id"),
                Task.control_reason,
                Task.result_manifest["failure"]["side_effect_state"].astext.label("effect"),
                AgentRun.id.label("run_id"),
                AgentRun.agent_kind,
                AgentRun.state.label("run_state"),
                UsageReservation.id.label("reservation_id"),
                UsageReservation.state.label("reservation_state"),
                UsageLedger.quality,
                UsageLedger.usage["real_supplier_spend"].as_boolean().label("real_spend"),
            )
            .join(TaskAttempt, TaskAttempt.task_id == Task.id)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(
                Task.kind == KIND,
                Task.content_id == content_id,
                Task.state == "FAILED",
                Task.control_reason.in_(
                    ("READING_LAYOUT_INVALID", "READING_LAYOUT_FAILED", "READING_PRIOR_USAGE")
                ),
                Task.idempotency_key.in_(keys),
                UsageReservation.state != "released",
            )
        )
    ).all()
    by_key: dict[str, list[Row[Any]]] = {}
    for row in rows:
        by_key.setdefault(row.idempotency_key, []).append(row)
    return {
        key: task
        for key, entries in by_key.items()
        if (task := _confirmed_failure(entries)) is not None
    }


def _confirmed_failure(rows: Sequence[Row[Any]]) -> UUID | None:
    if len(rows) not in (1, 2) or len({row.reservation_id for row in rows}) != len(rows):
        return None
    # 旧任务在编译时拒绝断点，新任务在运行时校验并最多修复一次。
    first = rows[0]
    if first.run_state == "WAITING_BUDGET":
        # 第一轮已结算但未通过，第二轮在预留前被拒绝。旧版恢复等待时曾将
        # 同一笔已有回执误标为 READING_PRIOR_USAGE。只有单笔确切回执可补偿。
        if (
            len(rows) != 1
            or first.quality != "reported"
            or (first.control_reason, first.effect)
            not in (("READING_LAYOUT_FAILED", "confirmed"), ("READING_PRIOR_USAGE", "unknown"))
        ):
            return None
    elif first.control_reason == "READING_LAYOUT_FAILED":
        if first.run_state != "FAILED" or first.effect != "confirmed":
            return None
    elif first.control_reason != "READING_LAYOUT_INVALID" or first.run_state != "VALIDATED":
        return None
    if any(
        row.run_id != first.run_id
        or row.agent_kind != PROMPT
        or row.reservation_state != "settled"
        or row.quality not in ("reported", "reconciled")
        or row.real_spend is not True
        for row in rows
    ):
        return None
    task_id: UUID = first.task_id
    return task_id


async def scan_reading_layouts(
    runtime: TaskRuntime,
    pilot: ReadingLayoutPilot,
    after: UUID | None,
    *,
    correction: CorrectionPilot | None = None,
    account_mode: bool = False,
    completed_manifests: dict[UUID, str] | None = None,
) -> UUID | None:
    """Each approved live window waits for following context; closing flushes the tail."""
    async with runtime.database.session() as db:
        live = await db.get(LiveSession, pilot.session_id)
        if live is None or (live.ended_at is not None and await processing_blocked(db, live.id)):
            return None
        content_id = live.content_id
        await _authorize(db, content_id, pilot)
        paired = correction if correction and correction.session_id == live.id else None
        can_schedule: bool | None = True if account_mode else None
        ended = live.ended_at is not None
        if ended and completed_manifests is not None:
            ended = live.state in ("CLOSED", "INTERRUPTED") and await audio_drained(
                db, live, completed_manifests
            )
        query = (
            select(TranscriptSegment.id, TranscriptSegment.part_no, TranscriptSegment.sequence_no)
            .where(TranscriptSegment.content_id == content_id)
            .order_by(TranscriptSegment.id)
            .limit(25)
        )
        if after:
            query = query.where(TranscriptSegment.id > after)
        rows = (await db.execute(query)).all()
        keys = {(part, seq // WINDOW_SIZE) for _, part, seq in rows[:24]}
        candidates: list[tuple[TaskDraft, tuple[SourceLine, ...]]] = []
        ready: list[TaskDraft] = []
        prompts = None
        boundaries = None
        for part, window in keys:
            lines = await read_window(db, content_id, part, window)
            targets = target_lines(lines, window)
            if not targets or not any(line.text.strip() for line in targets):
                continue
            if not ended and not any(
                line.sequence_no >= (window + 1) * WINDOW_SIZE for line in lines
            ):
                continue
            doc = await db.get(Document, document_id(content_id, part, window))
            version = (
                await db.get(DocumentVersion, doc.current_version_id)
                if doc and doc.current_version_id
                else None
            )
            if version and (
                version.origin == "human"
                or (
                    version.input_hash == input_digest(lines)
                    and not version.payload.get("simulated")
                )
            ):
                continue
            # 冻结刚核对过的窗口，避免二次读取混入尚未校对的新邻文。
            if prompts is None:
                prompts = await prompt_versions(db)
                boundaries = await audio_boundaries(db, content_id)
            draft = _layout_draft(
                content_id,
                part,
                window,
                lines,
                prompts,
                None,
                pilot,
                window_boundaries(lines, boundaries),
            )
            candidates.append((draft, lines))
        blocked = await _blocked_layouts(db, content_id, [item[0] for item in candidates])
        failures = (
            await _layout_failures(
                db,
                content_id,
                [
                    item[0].idempotency_key()
                    for item in candidates
                    if item[0].idempotency_key() not in blocked
                ],
            )
            if ended
            else {}
        )
        for draft, lines in candidates:
            if draft.idempotency_key() in blocked:
                continue
            if paired:
                if can_schedule is None:
                    can_schedule = await remaining_corrections(db, content_id, paired) > 0
                if await corrections_pending(db, content_id, lines, can_schedule=can_schedule):
                    continue
            if failed := failures.get(draft.idempotency_key()):
                draft = replace(
                    draft,
                    external_side_effects=False,
                    semantic_inputs={**draft.semantic_inputs, "boundary_after": str(failed)},
                )
            ready.append(draft)
    for draft in ready:
        with observe_submission(draft):
            await runtime.create_task(draft)
    return rows[23][0] if len(rows) > 24 else None


def build_reading_envelope(
    lines: tuple[SourceLine, ...], options: tuple[Candidate, ...], spec: Window
) -> PromptEnvelope:
    texts = {line.id: line.text for line in lines}
    # 上下文保留整段原文。只向模型发放能够通过编译校验的断点编号。
    selectable = tuple(option for option in options if complete_sentence_end(option))
    return PromptEnvelope(
        task_code=PROMPT,
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        payload={
            "segments": [
                {
                    "sequence_no": line.sequence_no,
                    "text": line.text,
                    "target": line.sequence_no // WINDOW_SIZE == spec.window,
                }
                for line in lines
                if not (
                    (
                        line.sequence_no < spec.window * WINDOW_SIZE
                        and line.sequence_no in spec.audio_gap_after
                    )
                    or (
                        line.sequence_no >= (spec.window + 1) * WINDOW_SIZE
                        and line.sequence_no - 1 in spec.audio_gap_after
                    )
                )
            ],
            "candidates": [
                {
                    "boundary_ref": option.boundary_ref,
                    "kind": option.kind,
                    "required": option.required,
                    "before": texts[option.segment_id][max(0, option.offset - 18) : option.offset],
                    "after": texts[option.segment_id][option.offset : option.offset + 18],
                }
                for option in selectable
            ],
            "boundary_refs": [option.boundary_ref for option in selectable],
        },
    )


class ReadingLayoutHandler:
    def __init__(
        self,
        runtime: AgentRuntime,
        pilot: ReadingLayoutPilot | None = None,
        *,
        next_live: ASRNextLive | None = None,
    ) -> None:
        self.next_live = next_live
        self.runtime = runtime
        self.pilot = pilot

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        context.lease.check()
        try:
            raw_inputs = context.manifest["semantic_inputs"]
            if not isinstance(raw_inputs, dict):
                raise ValueError("分段任务缺少输入")
            inputs = dict(raw_inputs)
            boundary_after = inputs.pop("boundary_after", None)
            spec = Window.model_validate(inputs)
            pilot = self.pilot if spec.pilot_hash else None
            if pilot and (self.next_live is not None or pilot.session_id == "account"):
                async with self.runtime.database.session() as db:
                    pilot = await bind_text_pilot(db, pilot, self.next_live, spec.content_id)
            simulated = spec.pilot_hash is None
            role = "fast" if simulated else MODEL_ROLE
            registration = self.runtime.providers.registration_for_role(role)
            if context.task_kind != KIND or (
                simulated and type(registration.provider) is not FakeProvider
            ):
                raise ValueError("分段任务或离线供应商不符")
            if not simulated and (
                pilot is None
                or spec.pilot_hash != canonical_sha256(pilot.model_dump(mode="json"))
                or context.manifest.get("config_signature") != spec.pilot_hash
                or not isinstance(registration.provider, DeepSeekCorrectionProvider)
                or spec.fake_output is not None
            ):
                raise ValueError("真实语义分段授权或模型不符")
            task = await context.runtime.get_task(context.claim.task_id)
            if task.task.content_id != spec.content_id:
                raise ValueError("语义分段任务归属错误")
            async with self.runtime.database.session() as db:
                if pilot:
                    await _authorize(db, spec.content_id, pilot)
                    resend_ledger = str(task.task.result_manifest.get("resend_ledger_id") or "")
                    prior_rows = list(
                        (
                            await db.execute(
                                select(
                                    UsageReservation.state,
                                    UsageLedger.id,
                                    UsageLedger.quality,
                                )
                                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                                .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                                .outerjoin(
                                    UsageLedger,
                                    UsageLedger.reservation_id == UsageReservation.id,
                                )
                                .where(
                                    TaskAttempt.task_id == context.claim.task_id,
                                    UsageReservation.state.in_(
                                        ("reserved", "submitted", "unknown", "settled")
                                    ),
                                )
                            )
                        ).all()
                    )
                    blocking = [
                        row
                        for row in prior_rows
                        if not (
                            row[0] == "settled"
                            and row[2] in ("reported", "reconciled")
                            and resend_ledger
                            and str(row[1]) == resend_ledger
                        )
                    ]
                    if blocking:
                        raise WorkerExecutionError(
                            "READING_PRIOR_USAGE",
                            "已有分段费用需对账",
                            retryable=False,
                            side_effect_state="unknown",
                        )
                lines = await read_window(db, spec.content_id, spec.part_no, spec.window)
                if not await spec.matches(db, lines):
                    raise TaskSuperseded("逐字稿窗口版本或音频缺口已变化")
            if boundary_after is not None:
                if not pilot:
                    raise ValueError("须为已结算的真实分段")
                draft = _layout_draft(
                    spec.content_id,
                    spec.part_no,
                    spec.window,
                    lines,
                    spec.prompt_version_ids,
                    None,
                    pilot,
                    spec.audio_gap_after,
                )
                async with self.runtime.database.session() as db:
                    failed_id = await settled_layout_failure(db, draft)
                    if not failed_id or str(failed_id) != boundary_after:
                        raise ValueError("分段费用或原任务状态变化")
            options = candidates(lines, spec.window, spec.audio_gap_after)
            if not options:
                return ExecutionOutcome(TaskState.SUCCESS, {"empty": True, "simulated": simulated})
            sample = spec.fake_output or fixture_selection(options) if simulated else None
            if sample:
                compile_selection(options, sample)
            envelope = build_reading_envelope(lines, options, spec)
            frozen = await self.runtime.prompts.historical_snapshot(PROMPT, spec.prompt_version_ids)
            request = AgentRequest(
                task_code=PROMPT,
                model_role=role,
                mode=RunMode.PIPELINE,
                envelope=envelope,
                limits=AgentLimits(max_rounds=2, max_tool_calls=0),
                approvals=ApprovalSet(
                    task_allowed_tools=frozenset(),
                    user_authorized_tools=frozenset(),
                    provider_capabilities=frozenset(),
                ),
                input_version_ids=tuple(dict.fromkeys(line.version_id for line in lines)),
                fake_chat_outputs=(
                    ({"decision": "final", "output": sample.model_dump(mode="json")},)
                    if sample
                    else ()
                ),
                reading_content_cap=(spec.content_id, pilot.limit_cny, pilot.max_calls)
                if pilot
                else None,
            )
        except (ValueError, TypeError, KeyError) as exc:
            raise WorkerExecutionError(
                "READING_LAYOUT_INPUT_INVALID",
                "语义分段输入失效或未获授权",
                retryable=False,
                side_effect_state="none",
            ) from exc

        async def check() -> None:
            context.lease.check()
            async with self.runtime.database.session() as db:
                if pilot:
                    if (
                        self.pilot
                        and (self.next_live or self.pilot.session_id == "account")
                        and await bind_text_pilot(db, self.pilot, self.next_live, spec.content_id)
                        != pilot
                    ):
                        raise TaskSuperseded("语义分段场次授权已变化")
                    await _authorize(db, spec.content_id, pilot)
                    current = await read_window(db, spec.content_id, spec.part_no, spec.window)
                    if not await spec.matches(db, current):
                        raise TaskSuperseded("语义分段源版本或音频缺口已变化")

        async def before_send() -> None:
            await context.runtime.record_side_effect_state(context.claim, "submitted")

        run_id = None
        provider_confirmed = False
        local = boundary_after is not None or (
            not simulated and not needs_semantic_selection(options)
        )
        if local:
            await check()
            annotations = compile_selection(options, system_selection(options))
        else:
            result = await self.runtime.run(
                request,
                context.claim,
                authority_check=check,
                before_send=before_send if pilot else None,
                frozen_snapshot=frozen,
            )
            if result.trace.reservation_ids and not result.trace.cost_unknown:
                await context.runtime.record_side_effect_state(context.claim, "confirmed")
                provider_confirmed = True
            # 修复轮预算不足时，已入账的首轮不能通过重新排队再调用一次。
            if result.kind == AgentOutcomeKind.WAITING_BUDGET and not result.trace.reservation_ids:
                return ExecutionOutcome(
                    TaskState.WAITING_BUDGET,
                    {
                        "wait_reason": result.reason
                        if result.reason
                        and result.reason.startswith(("account_", "creator_", "system_"))
                        else "budget_waiting"
                    },
                )
            if (
                result.kind != AgentOutcomeKind.VALIDATED
                or not result.output
                or result.trace.simulated_cost != simulated
                or result.trace.prompt_version_ids != spec.prompt_version_ids
            ):
                raise WorkerExecutionError(
                    "READING_LAYOUT_FAILED",
                    "分段结果未通过验证",
                    retryable=False,
                    side_effect_state=(
                        "unknown"
                        if result.trace.cost_unknown
                        else "confirmed"
                        if provider_confirmed
                        else "not_sent"
                    ),
                )
            try:
                annotations = compile_selection(
                    options, BoundarySelection.model_validate(result.output)
                )
            except ValueError as exc:
                raise WorkerExecutionError(
                    "READING_LAYOUT_INVALID",
                    "分段断点校验失败",
                    retryable=False,
                    side_effect_state="confirmed" if provider_confirmed else "none",
                ) from exc

            run_id = result.trace.agent_run_id

        async def publish(db: AsyncSession, task: Task) -> dict[str, object]:
            # Scope and the lease are rechecked by the shared worker transaction.
            if task.content_id != spec.content_id:
                raise ValueError("分段归属变化")
            content = await db.get(Content, spec.content_id, with_for_update=True)
            if not content or content.archived_at or content.merged_into_id:
                raise ValueError("分段内容不可用")
            if pilot:
                await _authorize(db, spec.content_id, pilot)
            latest = await read_window(db, spec.content_id, spec.part_no, spec.window, lock=True)
            if not await spec.matches(db, latest, lock=True):
                raise TaskSuperseded("迟到分段结果已过期")
            identity = document_id(spec.content_id, spec.part_no, spec.window)
            doc = await db.get(Document, identity, with_for_update=True)
            if doc is None:
                doc = Document(id=identity, kind="transcript", content_id=spec.content_id)
                db.add(doc)
                await db.flush()
            elif (
                doc.kind != "transcript"
                or doc.content_id != spec.content_id
                or doc.state != "active"
            ):
                raise ValueError("派生逐字稿身份冲突")
            parent = (
                await db.get(DocumentVersion, doc.current_version_id)
                if doc.current_version_id
                else None
            )
            manual = context.manifest.get("manual_live")
            if isinstance(manual, dict) and manual["base"] != (str(parent.id) if parent else None):
                raise ValueError("排版基线已变化")
            if (
                boundary_after is not None
                and parent
                and parent.input_hash == spec.digest
                and not parent.payload.get("simulated")
            ):
                raise TaskSuperseded("已有当前窗口排版，取消迟到的系统补偿")
            if parent and (
                parent.schema_version != SCHEMA_VERSION
                or parent.origin == "human"
                or (simulated and not parent.payload.get("simulated"))
            ):
                raise ValueError("不能覆盖人工或其它版本")
            if (
                parent
                and parent.input_hash == spec.digest
                and parent.payload.get("prompt_version_ids")
                != list(map(str, spec.prompt_version_ids))
                and await prompt_versions(db) != spec.prompt_version_ids
            ):
                raise ValueError("旧提示词结果不能覆盖更新的排版版本")
            # 人工重算可与系统补偿选出相同断点，仍须保留新版本的实际来源和运行。
            origin = "system" if local else "ai"
            if (
                parent
                and parent.input_hash == spec.digest
                and parent.origin == origin
                and tuple(parent.payload.get("audio_gap_after", ())) == spec.audio_gap_after
                and parent.payload.get("boundary_after") == boundary_after
                and parent.payload.get("annotations") == annotations
                and parent.payload.get("simulated") == simulated
                and parent.payload.get("prompt_version_ids")
                == list(map(str, spec.prompt_version_ids))
            ):
                return {"result_version_ids": [str(parent.id)], "simulated": simulated}
            revision = DocumentVersion(
                document_id=doc.id,
                revision=parent.revision + 1 if parent else 1,
                parent_version_id=parent.id if parent else None,
                origin=origin,
                input_hash=spec.digest,
                schema_version=SCHEMA_VERSION,
                payload={
                    **({"boundary_after": boundary_after} if boundary_after else {}),
                    **(
                        {"audio_gap_after": list(spec.audio_gap_after)}
                        if spec.audio_gap_after
                        else {}
                    ),
                    "annotations": annotations,
                    "simulated": simulated,
                    "prompt_version_ids": list(map(str, spec.prompt_version_ids)),
                },
                agent_run_id=run_id,
            )
            db.add(revision)
            await db.flush()
            doc.current_version_id = revision.id
            for version in dict.fromkeys(line.version_id for line in latest):
                db.add(
                    VersionInput(
                        version_id=revision.id, input_version_id=version, role="reading_source"
                    )
                )
            await context.runtime.events.append(
                db,
                topic=EventTopic.DOCUMENT_UPDATED,
                object_id=doc.id,
                payload=ResourcePayload(resource_id=doc.id, revision=revision.revision).model_dump(
                    mode="json"
                ),
            )
            return {"result_version_ids": [str(revision.id)], "simulated": simulated}

        return ExecutionOutcome(
            TaskState.SUCCESS,
            {
                "side_effect_state": "confirmed" if provider_confirmed else "none",
                **(
                    {"reading_mode": "settled_fallback" if boundary_after else "deterministic"}
                    if local
                    else {}
                ),
            },
            publish=publish,
        )
