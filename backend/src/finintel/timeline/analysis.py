"""单场授权的实时增量与独立下播重建，扫描和执行都从本场重新装配输入。"""

from dataclasses import dataclass, replace
from typing import Any, Literal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.bootstrap import AIStack
from finintel.ai.errors import ProviderNotFound
from finintel.ai.models import AgentLimits, AgentOutcomeKind, AgentRequest, RunMode
from finintel.ai.prompt_governance import without_legacy_requirements
from finintel.ai.prompts import PromptSnapshot
from finintel.ai.resources import canonical_sha256
from finintel.ai.summary_stages import compact_summary_refs
from finintel.call_diagnostics import diagnostic
from finintel.config.models import AnalysisPilot
from finintel.db.local_retry import local_transaction
from finintel.db.models import (
    AgentRun,
    Content,
    Creator,
    LiveSession,
    PlatformAccount,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.live_policy import authorized_session, monitoring_or_recovery
from finintel.pipeline_observation import observe_submission
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError
from finintel.transcription.resend import has_resend_approval

from . import edition
from .closeout import pending_text
from .delta import Batch, TimelineOperationError
from .final_coalesce import final_timeline_entries
from .final_policy import (
    FINAL_TIMELINE_ASSEMBLY,
    FINAL_TIMELINE_POLICY,
    LEGACY_FINAL_TIMELINE_ASSEMBLY,
)
from .final_store import (
    LIVE_EXCERPT_HEADING,
    current,
    has_complete_timeline_inputs,
    needs_final_timeline,
    publish_report,
    rebuild_timeline,
    rebuild_timeline_entries,
)
from .generation import prepare
from .heading import concise_timeline_output
from .hierarchy import SummaryNode, next_node, node_count
from .late_tail import may_summarize
from .live_summary import apply_single_live_window
from .live_window import next_window
from .page_recovery import recover_page_draft, reusable_pages, successful_page
from .persistence import active_session_content, publish
from .recovery import pending_topic_sources, topic_digest, topic_draft, topic_window_hash
from .revision import TimelineInputChanged
from .summary_plan import (
    Pending,
    collect_entries,
    leaf_needs_prepartition,
    plan_transcript_tasks,
    recoverable_transcript_jobs,
    resolve_node,
    settled_failures,
    summary_receipts,
)
from .summary_view import ASSEMBLY_NOTE
from .transcript_final import (
    NO_TOOLS,
    WORKFLOW,
    FrozenInput,
    ReplayReport,
    TranscriptUnavailable,
    analysis_envelope,
    assemble_report,
    excerpt_page,
    freeze_report,
    page_payload,
    ready_coverage,
    summary_payload,
    validate_page,
    validate_summary,
    windows,
)
from .trigger import covers_increment

KIND = "live.analysis"
SUMMARY_ONLY_SOURCE = "final-transcript-tasks-v1"
_ACTIVE_TASK_STATES = frozenset(
    {
        "PENDING",
        "QUEUED",
        "RUNNING",
        "WAITING_DEPENDENCY",
        "WAITING_BUDGET",
        "WAITING_AUTH",
        "RETRY_WAITING",
    }
)


def _version_ids(value: object) -> tuple[UUID, UUID, UUID] | None:
    if not isinstance(value, list) or len(value) != 3:
        return None
    try:
        left, middle, right = (UUID(str(item)) for item in value)
    except ValueError:
        return None
    return left, middle, right


async def eligible(
    db: AsyncSession,
    session: UUID,
    *,
    lock: bool = False,
    backlog: Literal["timeline", "summary"] | None = None,
) -> UUID | None:
    q = (
        active_session_content(session)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .where(
            Creator.active,
            Creator.archived_at.is_(None),
            PlatformAccount.archived_at.is_(None),
            monitoring_or_recovery(summary=backlog == "summary")
            if backlog
            else PlatformAccount.live_enabled,
            LiveSession.room_id == func.coalesce(PlatformAccount.room_id, PlatformAccount.web_rid),
            PlatformAccount.room_binding_state == "VERIFIED",
            LiveSession.creator_id == Creator.id,
            Content.creator_id == Creator.id,
        )
    )
    if lock:
        # 授权修改先锁博主再锁账号。禁止由 JOIN 的执行计划决定行锁顺序。
        # 授权只读，与录制器争用时立即退让。最后重查实际绑定及全部权限。
        binding = (
            await db.execute(
                select(LiveSession.creator_id, LiveSession.account_id).where(
                    LiveSession.id == session
                )
            )
        ).one_or_none()
        if not binding:
            return None
        creator, account = binding
        for model, key in ((Creator, creator), (PlatformAccount, account)):
            if not await db.scalar(
                select(model.id).where(model.id == key).with_for_update(read=True, nowait=True)
            ):
                return None
        q = q.where(Creator.id == creator, PlatformAccount.id == account).with_for_update(
            of=(LiveSession, Content), nowait=True
        )
    return await db.scalar(q)


@dataclass(frozen=True)
class Plan:
    draft: TaskDraft
    snapshot: PromptSnapshot
    content: UUID
    batch: Batch | None = None
    frozen: FrozenInput | None = None
    finals: tuple[dict[str, Any], ...] = ()
    base: UUID | None = None
    node: SummaryNode | None = None
    chapters: tuple[dict[str, Any], ...] = ()
    leaf_chapters: tuple[dict[str, Any], ...] = ()

    source_runs: tuple[str, ...] = ()
    reproject: ReplayReport | None = None
    overview: dict[str, Any] | None = None
    prior_steps: dict[str, dict[str, Any]] | None = None
    parallel_leaf: bool = False
    page_index: int | None = None

    async def request(
        self, stack: AIStack, ctx: ExecutionContext, pilot: AnalysisPilot
    ) -> AgentRequest:
        cap = (self.content, pilot.limit_cny, pilot.max_calls)
        if self.batch:
            req = await prepare(stack.runtime, ctx, self.batch, simulated=False)
            payload = without_legacy_requirements(
                req.envelope.payload, self.snapshot.task.variables
            )
            req = req.model_copy(
                update={"envelope": req.envelope.model_copy(update={"payload": payload})}
            )
            req = apply_single_live_window(req, self.snapshot.task.body)
            if "quality_batch" in self.draft.semantic_inputs:
                from .quality_refs import compact_request

                req = compact_request(req, self.batch.anchor_ids, self.draft)
            return req.model_copy(
                update={
                    "model_role": "live_analysis",
                    "analysis_content_cap": cap,
                }
            )
        assert self.frozen
        coverage = self.frozen.coverage
        code = self.snapshot.template.code
        if code == "PT-004":
            lines = windows(coverage)[
                len(self.finals) if self.page_index is None else self.page_index
            ]
            payload = page_payload(lines)
        else:
            assert self.node
            lines, payload = self.node.lines, self.node.payload
        versions = {
            key for line in lines for key in (line.raw_version_id, line.corrected_version_id) if key
        }
        envelope = analysis_envelope(self.snapshot, coverage, lines, payload)
        if compact_summary_refs(payload):
            envelope = edition.compact_envelope(envelope)
        return AgentRequest(
            task_code=code,
            model_role="live_analysis",
            mode=RunMode.PIPELINE,
            envelope=envelope,
            limits=AgentLimits(
                # 这里只约束执行结构与输入规模；模型、thinking、输出上限、
                # 超时及累计保护由运行时读取提示词工程的已发布场景设置。
                max_rounds=2,
                max_input_tokens=46000,
            ),
            approvals=NO_TOOLS,
            input_version_ids=tuple(sorted(versions)),
            analysis_content_cap=cap,
        )


async def _may_send_analysis(db: AsyncSession, task: Task, attempt_no: int, code: object) -> bool:
    """普通回执不能授权重发。一次批准仅绑定上次尝试的一笔真实对账。"""
    rows = list(
        await db.execute(
            select(
                UsageReservation.state,
                UsageLedger.id,
                UsageLedger.quality,
                UsageLedger.usage.contains({"real_supplier_spend": True, "simulated": False}),
                TaskAttempt.attempt_no,
                AgentRun.agent_kind,
            )
            .select_from(UsageReservation)
            .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(
                TaskAttempt.task_id == task.id,
                UsageReservation.state.in_(("reserved", "submitted", "unknown", "settled")),
            )
            .limit(2)
        )
    )
    if "resend_ledger_id" not in task.result_manifest:
        return not rows
    if len(rows) != 1:
        return False
    state, ledger, quality, real, previous, kind = rows[0]
    if (
        state != "settled"
        or quality != "reconciled"
        or real is not True
        or not ledger
        or str(ledger) != task.result_manifest["resend_ledger_id"]
        or previous != attempt_no - 1
        or kind != code
    ):
        return False
    return await has_resend_approval(db, task.id, ledger)


class AnalysisHandler:
    def __init__(self, stack: AIStack, pilot: AnalysisPilot):
        self.stack = stack
        self.pilot = pilot

    def session(self, selected: UUID | None) -> UUID:
        if self.pilot.session_id == "account":
            if not selected:
                raise ValueError("长期分析需要指定场次")
            return selected
        if selected and selected != self.pilot.session_id:
            raise ValueError("超出单场授权")
        return self.pilot.session_id

    async def allowed(
        self, db: AsyncSession, session: UUID, live: bool, *, lock: bool = False
    ) -> UUID | None:
        content = await eligible(
            db,
            session,
            lock=lock,
            backlog=("timeline" if live else "summary")
            if self.pilot.session_id == "account"
            else None,
        )
        if (
            content
            and self.pilot.session_id == "account"
            and await authorized_session(db, content, "timeline" if live else "summary") != session
        ):
            return None
        return content

    async def report_snapshots(
        self, session: UUID, content: UUID
    ) -> tuple[PromptSnapshot, PromptSnapshot]:
        """同一场总结沿用开始时的提示词版本，发布新版本不重启正在处理的计划。"""
        pinned: tuple[tuple[UUID, UUID, UUID], tuple[UUID, UUID, UUID]] | None = None
        async with self.stack.runtime.database.session() as db:
            _, head = await current(db, session, content)
            if head and isinstance(head.payload.get("prompt_versions"), dict):
                versions = head.payload["prompt_versions"]
                left = _version_ids(versions.get("PT-004"))
                right = _version_ids(versions.get("PT-010"))
                if left and right:
                    pinned = left, right
            if pinned is None:
                records = list(
                    await db.scalars(
                        select(Task)
                        .where(
                            Task.content_id == content,
                            Task.kind.in_(("live.summary", "live.analysis")),
                            Task.workflow_key == WORKFLOW,
                        )
                        .order_by(Task.created_at.desc(), Task.id.desc())
                        .limit(50)
                    )
                )
                for record in records:
                    value = record.input_manifest.get("report_prompt_versions")
                    if isinstance(value, dict):
                        left = _version_ids(value.get("PT-004"))
                        right = _version_ids(value.get("PT-010"))
                        if left and right:
                            pinned = left, right
                            break
                if pinned is None:
                    for record in records:
                        spec = record.input_manifest.get("semantic_inputs") or {}
                        digest = spec.get("digest") if isinstance(spec, dict) else None
                        if not isinstance(digest, str):
                            continue
                        found: dict[str, tuple[UUID, UUID, UUID]] = {}
                        for code in ("PT-004", "PT-010"):
                            run = await db.scalar(
                                select(AgentRun)
                                .join(
                                    TaskAttempt,
                                    TaskAttempt.id == AgentRun.task_attempt_id,
                                )
                                .join(Task, Task.id == TaskAttempt.task_id)
                                .where(
                                    Task.content_id == content,
                                    Task.workflow_key == WORKFLOW,
                                    Task.input_manifest["semantic_inputs"]["digest"].astext
                                    == digest,
                                    AgentRun.agent_kind == code,
                                )
                                .order_by(AgentRun.created_at.desc())
                                .limit(1)
                            )
                            ids = (
                                run.input_manifest.get("prompt_version_ids")
                                if run is not None
                                else None
                            )
                            if isinstance(ids, list) and len(ids) == 3:
                                parsed = _version_ids(ids)
                                if parsed is not None:
                                    found[code] = parsed
                        if set(found) == {"PT-004", "PT-010"}:
                            pinned = found["PT-004"], found["PT-010"]
                            break
        if pinned is not None:
            try:
                rebuild = await self.stack.prompts.historical_snapshot("PT-004", pinned[0])
                summary = await self.stack.prompts.historical_snapshot("PT-010", pinned[1])
                if (
                    rebuild.global_layer.id == summary.global_layer.id
                    and rebuild.finance_layer.id == summary.finance_layer.id
                ):
                    return rebuild, summary
            except (KeyError, TypeError, ValueError):
                pinned = None
        return (
            await self.stack.prompts.published_snapshot("PT-004"),
            await self.stack.prompts.published_snapshot("PT-010"),
        )

    async def plan(
        self,
        *,
        live: bool,
        selected: UUID | None = None,
        expected: dict[str, Any] | None = None,
    ) -> Plan | None:
        session = self.session(selected)
        async with self.stack.runtime.database.session() as db:
            content = await self.allowed(db, session, live)
            if not content:
                return None
            window = (
                await next_window(
                    db, session, simulated=False, account_mode=self.pilot.session_id == "account"
                )
                if live
                else None
            )
            if not live and await db.scalar(
                select(LiveSession.state).where(LiveSession.id == session)
            ) not in ("FINALIZING", "CLOSED"):
                return None

        prompt_manifest: dict[str, object] = {}

        def draft(code: str, digest: str, page: int, base: UUID | None) -> TaskDraft:
            return TaskDraft(
                kind=KIND
                if self.pilot.session_id != "account"
                else ("live.topics" if live else "live.summary"),
                handler=KIND,
                queue="realtime_analysis" if live else "batch_analysis",
                workflow_key="live_timeline" if live else WORKFLOW,
                workflow_version="1",
                scope_key=str(session),
                node_id=code,
                content_id=content,
                semantic_inputs={
                    "session_id": str(session),
                    "code": code,
                    "digest": digest,
                    "page": page,
                    "base": str(base) if base else None,
                },
                input_manifest=dict(prompt_manifest),
                config_signature="live-analysis-v3" if live else "live-analysis-tree-v4",
                external_side_effects=True,
            )

        if live:
            if not window:
                return None
            batch = window.replay({"base_version_ref": str(window.base) if window.base else None})
            snapshot = await self.stack.prompts.published_snapshot("PT-003")
            digest = topic_digest(batch, [str(v.id) for v in snapshot.versions])
            prompt_manifest["topic_window_hash"] = topic_window_hash(batch)
            return Plan(draft("PT-003", digest, 0, window.base), snapshot, content, batch=batch)
        rebuild, summary = await self.report_snapshots(session, content)
        try:
            frozen = await freeze_report(
                self.stack,
                session,
                rebuild=rebuild,
                summary=summary,
            )
        except TranscriptUnavailable:
            # 详情投影会把该终态显示为 UNAVAILABLE；扫描器不再把预期输入缺失
            # 当作异常反复抛栈，也不创建无法产出报告的付费任务。
            return None
        prompt_manifest["report_prompt_versions"] = {
            "PT-004": [str(v.id) for v in frozen.rebuild.versions],
            "PT-010": [str(v.id) for v in frozen.summary.versions],
        }
        if frozen.coverage.content_id != content:
            raise ValueError("场次已变更")
        finals: list[dict[str, Any]] = []
        async with self.stack.runtime.database.session() as db:
            _, head = await current(db, session, content)
            if (
                head
                and await needs_final_timeline(db, content)
                # 逐任务下播总结不生成最终时间轴输入，报告保留实时主题。
                # 只有报告确实携带完整有序锚点时才允许派发本地重建。
                and has_complete_timeline_inputs(frozen.coverage, head.payload.get("timeline"))
                and await self.allowed(db, session, True) == content
            ):
                # 已发布报告的本地时间轴修复不依赖提示词摘要仍等于当前版本。
                # 例如仅升级大主题归并策略时，可直接重放报告时间轴，不重新调用模型。
                local = draft("PT-010", head.input_hash, 0, head.id)
                return Plan(
                    replace(
                        local,
                        external_side_effects=False,
                        semantic_inputs={
                            **local.semantic_inputs,
                            "timeline_rebuild": str(head.id),
                            "timeline_rebuild_revision": "final-v2",
                        },
                    ),
                    frozen.summary,
                    content,
                    frozen=frozen,
                    base=head.id,
                )
            if head and head.input_hash == frozen.digest:
                payload = head.payload
                if (
                    head.agent_run_id
                    or "projection" in payload
                    or payload.get("simulated") is not False
                    or ASSEMBLY_NOTE not in payload["report"]["limitations"]
                ):
                    return None
                prior_report = ReplayReport.model_validate(
                    {k: payload[k] for k in ReplayReport.model_fields}
                )
                if (
                    prior_report.coverage != frozen.coverage
                    or prior_report.input_hash != frozen.digest
                    or canonical_sha256(prior_report.model_dump(mode="json"))
                    != payload["view"]["version"]
                ):
                    return None
                local = draft("PT-010", frozen.digest, 0, head.id)
                return Plan(
                    replace(
                        local,
                        external_side_effects=False,
                        semantic_inputs={**local.semantic_inputs, "reproject": str(head.id)},
                    ),
                    frozen.summary,
                    content,
                    base=head.id,
                    reproject=prior_report,
                )
            if self.pilot.session_id == "account" and not await may_summarize(db, frozen, head):
                return None
            base = head.id if head else None
            structured = edition.MARKER in frozen.summary.task.body
            records = list(
                await db.scalars(
                    select(Task).where(
                        Task.content_id == content,
                        Task.kind.in_(("live.summary", "live.analysis")),
                        Task.input_manifest["semantic_inputs"]["digest"].astext == frozen.digest,
                    )
                )
            )
            # 首次派发前再次核对冻结期间有无新增转写或校对，纯排版独立推进。
            started = any(
                spec.get("session_id") == str(session)
                and spec.get("code") in ("PT-004", "PT-010")
                and spec.get("base") == (str(base) if base else None)
                for spec in (task.input_manifest["semantic_inputs"] for task in records)
            )
            if not started and await db.scalar(pending_text(content)):
                return None
            legacy_timeline = any(
                (task.input_manifest.get("semantic_inputs") or {}).get("code") == "PT-004"
                for task in records
            )
            summary_only = structured and self.pilot.session_id == "account" and not legacy_timeline
            if self.pilot.session_id == "account" and not legacy_timeline and not structured:
                # 新自动场次不得因模板回退意外重启旧付费 PT-004。旧链和明确试点仍按原协议。
                raise ValueError("自动总结模板缺少逐字稿分章能力，已阻止旧时间轴调用")
            if (
                not legacy_timeline
                and "专题版 v1.3." in frozen.summary.task.body
                and all(
                    task.input_manifest["semantic_inputs"].get("summary_stage") for task in records
                )
            ):
                from .summary_tasks import automatic_summary, next_stage

                first = replace(draft("PT-010", frozen.digest, 0, base), kind="live.summary")
                if summary_only:
                    first = automatic_summary(first, frozen, records)
                truncated, invalid, reported = await summary_receipts(db, records)
                return next_stage(
                    first, frozen, base, records, settled=truncated | invalid, reported=reported
                )
            pages = windows(frozen.coverage)
            jobs = [draft("PT-004", frozen.digest, i, base) for i in range(len(pages))]
            jobs.extend(
                draft("PT-010", frozen.digest, i, base) for i in range(node_count(len(pages)))
            )
            tasks = {t.idempotency_key: t for t in records}
            truncated, invalid = await settled_failures(db, records)
            recovered = (
                await reusable_pages(db, self.stack, frozen)
                if jobs[0].kind == "live.summary"
                and any(
                    j.idempotency_key() not in tasks
                    or tasks[j.idempotency_key()].control_reason == "PUBLICATION_FAILED"
                    for j in jobs[: len(pages)]
                )
                else {}
            )
            rebuild_needed = await needs_final_timeline(db, content)
        final_timeline_job = replace(
            draft("PT-004", frozen.digest, 0, base),
            node_id="final_timeline",
            external_side_effects=False,
            semantic_inputs={
                "session_id": str(session),
                "code": "PT-004",
                "digest": frozen.digest,
                "page": 0,
                "base": str(base) if base else None,
                "assemble_timeline": FINAL_TIMELINE_ASSEMBLY,
            },
        )

        def synthesize(
            job: TaskDraft,
            node: SummaryNode,
            chapters: tuple[dict[str, Any], ...],
            prior_runs: tuple[str, ...],
        ) -> Plan:
            step = edition.plan_edition(frozen, job, node, chapters, tasks, truncated, invalid)
            output_job = step.pending.job
            if step.local_fallback:
                output_job = edition.assembly_fallback(output_job)
            return Plan(
                output_job,
                frozen.summary,
                content,
                frozen=frozen,
                finals=tuple(finals),
                base=base,
                node=node if step.local_fallback else step.pending.node,
                source_runs=prior_runs + step.runs,
                chapters=chapters,
                overview=None if step.local_fallback else step.overview,
            )

        if summary_only:
            pages = windows(frozen.coverage)

            def summary_job(page: int) -> TaskDraft:
                original = draft("PT-010", frozen.digest, page, base)
                return replace(
                    original,
                    semantic_inputs={
                        **original.semantic_inputs,
                        "source_mode": SUMMARY_ONLY_SOURCE,
                    },
                )

            jobs = [summary_job(i) for i in range(node_count(len(pages)))]
            tasks = {t.idempotency_key: t for t in records}
            jobs = await recoverable_transcript_jobs(db, jobs, tasks)
            finals = []
            step = plan_transcript_tasks(frozen.coverage, jobs, tasks, truncated, invalid)
            if step is None:
                return None
            if not step.pending:
                return synthesize(step.job, step.node, step.chapters, step.source_runs)
            return Plan(
                step.job,
                frozen.summary,
                content,
                frozen=frozen,
                base=base,
                node=step.node,
                source_runs=step.source_runs,
                chapters=step.chapters,
                parallel_leaf=step.parallel_leaf,
            )

        source_runs: list[str] = []
        if structured and head:
            prior_report = ReplayReport.model_validate(
                {k: head.payload[k] for k in ReplayReport.model_fields}
            )
            if prior_report.coverage == frozen.coverage:
                # 模板更新本身不触发其他历史场次付费。只接受发布时明确授权的报告基线。
                if frozen.summary.task.variables.get("regenerate_version_id") != str(head.id):
                    return None
                if prior_report.prompt_versions["PT-004"] != tuple(
                    v.id for v in frozen.rebuild.versions
                ):
                    raise ValueError("重建版本已变更")
                finals.append(
                    {
                        "entries": list(prior_report.timeline),
                        "coverage_notes": list(prior_report.coverage_notes),
                    }
                )
                node = SummaryNode(
                    frozen.coverage.lines,
                    summary_payload(frozen.coverage, tuple(finals), frozen.coverage.lines),
                    True,
                )
                return synthesize(jobs[-1], node, prior_report.chapters, tuple(source_runs))

        saved: list[dict[str, Any]] = []
        supplements: list[dict[str, Any]] = []
        for job in jobs:
            if job.node_id == "PT-004":
                prior = successful_page(tasks, job)
                cached = recovered.get(len(finals))
                if cached and (not prior or prior.control_reason == "PUBLICATION_FAILED"):
                    source_runs.append(cached["run_id"])
                    finals.append(cached["output"])
                    continue
                if not prior or prior.state != TaskState.SUCCESS:
                    return Plan(
                        job, frozen.rebuild, content, frozen=frozen, finals=tuple(finals), base=base
                    )
                source_runs.append(prior.result_manifest["run_id"])
                finals.append(prior.result_manifest["output"])
                continue
            # 最终时间轴只依赖已经校验的 PT-004 分窗，不等待 PT-010 报告。
            # 先发布大主题版本，再创建耗时的整场总结与详述任务。
            if rebuild_needed:
                assembly_spec = final_timeline_job.semantic_inputs
                if expected is not None and expected.get("assemble_timeline"):
                    if any(
                        expected.get(key) != assembly_spec.get(key)
                        for key in ("session_id", "code", "digest", "page", "base")
                    ):
                        return None
                    return Plan(
                        replace(final_timeline_job, semantic_inputs=dict(expected)),
                        frozen.rebuild,
                        content,
                        frozen=frozen,
                        finals=tuple(finals),
                        base=base,
                        source_runs=tuple(source_runs),
                    )
                attempts = sorted(
                    (
                        task
                        for task in tasks.values()
                        if task.input_manifest.get("node_id") == "final_timeline"
                        and (task.input_manifest.get("semantic_inputs") or {}).get(
                            "assemble_timeline"
                        )
                        in (FINAL_TIMELINE_ASSEMBLY, LEGACY_FINAL_TIMELINE_ASSEMBLY)
                    ),
                    key=lambda task: (task.created_at, task.id),
                )
                if not attempts:
                    return Plan(
                        final_timeline_job,
                        frozen.rebuild,
                        content,
                        frozen=frozen,
                        finals=tuple(finals),
                        base=base,
                        source_runs=tuple(source_runs),
                    )
                previous = attempts[-1]
                if previous.state == TaskState.SUCCESS:
                    pass
                elif str(previous.state) in _ACTIVE_TASK_STATES:
                    return Plan(
                        replace(
                            final_timeline_job,
                            semantic_inputs=dict(previous.input_manifest["semantic_inputs"]),
                        ),
                        frozen.rebuild,
                        content,
                        frozen=frozen,
                        finals=tuple(finals),
                        base=base,
                        source_runs=tuple(source_runs),
                    )
                elif len(attempts) < 2:
                    # 覆盖或草稿输入在入队后变化时，旧任务会取消；用新身份重试一次。
                    return Plan(
                        replace(
                            final_timeline_job,
                            semantic_inputs={
                                **assembly_spec,
                                "assembly_after": str(previous.id),
                            },
                        ),
                        frozen.rebuild,
                        content,
                        frozen=frozen,
                        finals=tuple(finals),
                        base=base,
                        source_runs=tuple(source_runs),
                    )
                else:
                    return None
            if len(finals) == len(pages) and len(pages) > 1 and structured:
                leaves = jobs[len(pages) : len(pages) * 2]
                active = sum(
                    1
                    for leaf in leaves
                    if (prior := tasks.get(leaf.idempotency_key())) is not None
                    and str(prior.state) in _ACTIVE_TASK_STATES
                )
                if expected is not None:
                    for index, leaf in enumerate(leaves):
                        if leaf.semantic_inputs != expected:
                            continue
                        leaf_node = SummaryNode(
                            pages[index],
                            summary_payload(frozen.coverage, (finals[index],), pages[index]),
                            False,
                        )
                        leaf_node.payload["content_meta"]["scope"] = "局部，禁止推断整场"
                        return Plan(
                            leaf,
                            frozen.summary,
                            content,
                            frozen=frozen,
                            finals=tuple(finals),
                            base=base,
                            node=leaf_node,
                            source_runs=tuple(source_runs),
                            parallel_leaf=True,
                        )
                if active >= 2:
                    return None
                for index, leaf in enumerate(leaves):
                    if leaf.idempotency_key() in tasks:
                        continue
                    leaf_node = SummaryNode(
                        pages[index],
                        summary_payload(frozen.coverage, (finals[index],), pages[index]),
                        False,
                    )
                    leaf_node.payload["content_meta"]["scope"] = "局部，禁止推断整场"
                    if leaf_needs_prepartition(leaf_node):
                        # 首次调用前先落入 resolve_node 拆窗，不能先付费得到截断。
                        continue
                    return Plan(
                        leaf,
                        frozen.summary,
                        content,
                        frozen=frozen,
                        finals=tuple(finals),
                        base=base,
                        node=leaf_node,
                        source_runs=tuple(source_runs),
                        parallel_leaf=True,
                    )
            node = next_node(frozen.coverage, tuple(finals), tuple(saved))
            if node.root and structured:
                return synthesize(
                    job,
                    node,
                    tuple(saved[: len(pages)] + supplements),
                    tuple(source_runs),
                )
            result = resolve_node(
                frozen.coverage,
                job,
                node,
                tasks,
                truncated,
                supplements,
                merged_input=len(saved) >= len(pages),
                invalid=invalid,
            )
            if isinstance(result, Pending):
                return Plan(
                    result.job,
                    frozen.summary,
                    content,
                    frozen=frozen,
                    finals=tuple(finals),
                    base=base,
                    node=result.node,
                    source_runs=tuple(source_runs),
                    chapters=tuple(saved[: len(pages)] + supplements) if result.node.root else (),
                )
            saved.append(result)
        return None

    async def scan(
        self, runtime: TaskRuntime, *, live: bool, selected: UUID | None = None
    ) -> UUID | None:
        if not live:
            await runtime.release_waiting_tasks()
        created: list[UUID] = []
        while len(created) < 2:
            plan = await self.plan(live=live, selected=selected)
            if not plan:
                break
            # 独立分章最多 2 个在途；合并、综述及所有实时节点仍保持串行。
            async with runtime.database.session() as db:
                pending = list(
                    (
                        await db.scalars(
                            select(UsageReservation.id)
                            .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                            .join(Task, Task.id == TaskAttempt.task_id)
                            .where(
                                Task.content_id == plan.content,
                                Task.kind.in_((KIND, "live.topics", "live.summary")),
                                Task.input_manifest["semantic_inputs"]["code"].astext.in_(
                                    ("PT-003",) if live else ("PT-004", "PT-010")
                                ),
                                UsageReservation.state == "submitted",
                            )
                            .limit(2)
                        )
                    ).all()
                )
                if pending and (not plan.parallel_leaf or len(pending) >= 2):
                    break
                if live and plan.batch:
                    candidate = await topic_draft(db, plan.draft, plan.batch)
                    if candidate is None:
                        break
                    plan = replace(plan, draft=candidate)
                if not live and plan.draft.node_id == "PT-004":
                    plan = replace(plan, draft=await recover_page_draft(db, plan.draft))
            with observe_submission(plan.draft):
                created.append((await runtime.create_task(plan.draft)).task.id)
            if not plan.parallel_leaf:
                break
        return created[0] if created else None

    def rebuild_published(self, plan: Plan, context: ExecutionContext) -> ExecutionOutcome:
        session = UUID(plan.draft.scope_key)

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if (
                task.content_id != plan.content
                or task.input_manifest != context.manifest
                or await self.allowed(db, session, True, lock=True) != plan.content
            ):
                raise ValueError("时间轴重建范围已失效")
            _, head = await current(db, session, plan.content, lock=True)
            if not head or str(head.id) != plan.draft.semantic_inputs.get("timeline_rebuild"):
                raise ValueError("报告基线已变化")
            if not head.agent_run_id:
                raise ValueError("报告缺少运行记录")
            report = ReplayReport.model_validate(
                {k: head.payload[k] for k in ReplayReport.model_fields}
            )
            version = await rebuild_timeline(db, report, head.agent_run_id)
            if not version:
                raise ValueError("无法重建机器时间轴")
            return {
                "result_version_ids": [str(version)],
                "timeline_version_id": str(version),
                "source_version_id": str(head.id),
            }

        return ExecutionOutcome(TaskState.SUCCESS, {}, publish=promote)

    def assemble_final_timeline(self, plan: Plan, context: ExecutionContext) -> ExecutionOutcome:
        session = UUID(plan.draft.scope_key)

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if (
                task.content_id != plan.content
                or task.input_manifest != context.manifest
                or not plan.frozen
                or not plan.source_runs
                or await self.allowed(db, session, True, lock=True) != plan.content
            ):
                raise ValueError("最终时间轴汇编范围已失效")
            if await ready_coverage(db, session, lock=True) != plan.frozen.coverage:
                raise ValueError("最终时间轴覆盖已变化")
            entries = final_timeline_entries(
                plan.frozen.coverage, plan.finals, policy=FINAL_TIMELINE_POLICY
            )
            version = await rebuild_timeline_entries(
                db,
                plan.frozen.coverage,
                entries,
                UUID(plan.source_runs[-1]),
            )
            if not version:
                raise ValueError("无法发布最终时间轴")
            return {
                "result_version_ids": [str(version)],
                "timeline_version_id": str(version),
                "source_runs": list(plan.source_runs),
            }

        return ExecutionOutcome(TaskState.SUCCESS, {}, publish=promote)

    def republish(self, plan: Plan, context: ExecutionContext) -> ExecutionOutcome:
        report = plan.reproject
        assert report

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if (
                task.content_id != plan.content
                or task.input_manifest != context.manifest
                or await self.allowed(db, report.coverage.session_id, False, lock=True)
                != plan.content
            ):
                raise ValueError("汇编版本已失效")
            result = await publish_report(db, report, plan.base, task.id, None)
            return {**result, "source_version_id": str(plan.base)}

        return ExecutionOutcome(
            TaskState.SUCCESS,
            {},
            publish=promote,
        )

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        spec = context.manifest["semantic_inputs"]
        if isinstance(spec, dict) and spec.get("orchestrate") == "whole-session-parallel-v1":
            from .whole_session import WholeSessionRunner

            return await WholeSessionRunner(self, context, spec).execute()

        @local_transaction
        async def resolve() -> Plan:
            context.lease.check()
            if not isinstance(spec, dict):
                raise ValueError("任务类型错误")
            if spec.get("code") == "PT-010" and "noon_source" in spec:
                from .noon_summary import plan_noon

                if "quality_batch" in context.manifest:
                    raise ValueError("午场补全不能沿用重算批次")
                plan = await plan_noon(self, UUID(str(spec["session_id"])))
            elif spec.get("code") == "PT-010" and (
                "quality_batch" in spec or "quality_batch" in context.manifest
            ):
                from .quality_summary import plan_quality_summary

                batch_scope = spec.get("quality_batch")
                if not isinstance(batch_scope, dict) or batch_scope != context.manifest.get(
                    "quality_batch"
                ):
                    raise ValueError("整场重算身份不符")
                plan = await plan_quality_summary(self, batch_scope)
            elif spec.get("code") == "PT-003" and (
                "quality_batch" in spec or "quality_batch" in context.manifest
            ):
                from .quality_windows import plan_window

                if not isinstance(spec.get("quality_batch"), dict) or spec[
                    "quality_batch"
                ] != context.manifest.get("quality_batch"):
                    raise ValueError("限定时间轴身份不一致")
                async with self.stack.runtime.database.session() as db:
                    plan = await plan_window(
                        db, self, UUID(str(spec["session_id"])), exclude=context.claim.task_id
                    )
            else:
                plan = await self.plan(
                    live=spec.get("code") == "PT-003",
                    selected=UUID(str(spec.get("session_id"))),
                    expected=spec,
                )
            if plan and plan.batch:
                batch = plan.batch
                async with self.stack.runtime.database.session() as db:
                    if "excerpt_after" in spec:
                        candidate = await topic_draft(db, plan.draft, batch)
                        if candidate is None or candidate.external_side_effects:
                            raise TaskSuperseded("原主题任务已不符合本地摘录条件")
                        plan = replace(plan, draft=candidate)
                    elif await pending_topic_sources(db, plan.draft, batch):
                        # 已排队的旧任务及每轮实际发送前均重查，不能只依赖扫描时的快照。
                        raise TaskSuperseded("同一主题窗口已有其他未决请求，禁止再次发送")
            if plan and plan.frozen and ("page_after" in spec or "page_excerpt_after" in spec):
                async with self.stack.runtime.database.session() as db:
                    recovered_draft = await recover_page_draft(db, plan.draft)
                if recovered_draft.semantic_inputs == plan.draft.semantic_inputs:
                    raise ValueError("原任务尚未核实结算")
                plan = replace(plan, draft=recovered_draft)
            if not plan:
                raise TaskSuperseded("场次已处理完成或当前无可执行的总结输入")
            if context.task_kind != plan.draft.kind or plan.draft.semantic_inputs != spec:
                raise TaskSuperseded("场次输入已有更新，旧分析任务不再执行")
            task = (await context.runtime.get_task(context.claim.task_id)).task
            if (
                task.content_id != plan.content
                or task.idempotency_key != plan.draft.idempotency_key()
            ):
                raise ValueError("任务范围不匹配")
            return plan

        async def check() -> None:
            context.lease.check()

        async def before_send() -> None:
            await resolve()
            await context.runtime.record_side_effect_state(context.claim, "submitted")

        provider_confirmed = False
        try:
            plan = await resolve()
            if plan.draft.semantic_inputs.get("summary_stage"):
                from .summary_tasks import SummaryStage

                return await SummaryStage(self, context, plan).execute()
            async with self.stack.runtime.database.session() as db:
                task = (await context.runtime.get_task(context.claim.task_id)).task
                if not await _may_send_analysis(
                    db, task, context.claim.attempt_no, plan.draft.semantic_inputs.get("code")
                ):
                    raise WorkerExecutionError(
                        "ANALYSIS_PRIOR_USAGE",
                        "已有费用或预留，请先核对",
                        retryable=False,
                        side_effect_state="unknown",
                    )
            if plan.reproject:
                return self.republish(plan, context)
            if "timeline_rebuild" in plan.draft.semantic_inputs:
                return self.rebuild_published(plan, context)
            if "assemble_timeline" in plan.draft.semantic_inputs:
                return self.assemble_final_timeline(plan, context)
            request = await plan.request(self.stack, context, self.pilot)
            run: UUID | None = None
            if "window_excerpt_of" in plan.draft.semantic_inputs:
                from .quality_refs import window_excerpt

                if (
                    not plan.batch
                    or "quality_batch" not in plan.draft.semantic_inputs
                    or plan.draft.external_side_effects
                ):
                    raise ValueError("限定摘录场次无效")
                output = window_excerpt(request, plan.batch.anchor_ids)
                run = UUID(str(plan.draft.semantic_inputs["excerpt_source_run"]))
            elif "recheck_window" in plan.draft.semantic_inputs:
                from .quality_recheck import revalidate
                from .quality_windows import save_window

                async def recheck(db: AsyncSession, task: Task) -> dict[str, object]:
                    if (
                        not plan.batch
                        or task.input_manifest != context.manifest
                        or await self.allowed(db, plan.batch.session_id, True, lock=True)
                        != plan.content
                    ):
                        raise ValueError("复核窗口已失效")
                    answer, source_run, receipt = await revalidate(
                        db, self.stack.runtime, plan.snapshot, request, task
                    )
                    result = await save_window(
                        db,
                        self,
                        task,
                        plan.batch.model_copy(
                            update={"delta": concise_timeline_output("PT-003", answer)}
                        ),
                        source_run,
                    )
                    return {**result, "revalidation": receipt}

                return ExecutionOutcome(TaskState.SUCCESS, {}, publish=recheck)
            elif "excerpt_after" in plan.draft.semantic_inputs:
                assert plan.batch
                fallback = excerpt_batch(plan.batch, request, "SETTLED_ANALYSIS_FAILED")

                async def recover(db: AsyncSession, task: Task) -> dict[str, object]:
                    if (
                        task.input_manifest != context.manifest
                        or task.content_id != plan.content
                        or await self.allowed(db, fallback.session_id, True, lock=True)
                        != plan.content
                    ):
                        raise ValueError("摘录发布范围变化")
                    version = await publish(db, fallback, plan.content, simulated=False)
                    return {
                        "result_version_ids": [str(version)],
                        "timeline_warning": "SETTLED_ANALYSIS_FAILED",
                        "source_task_id": plan.draft.semantic_inputs["excerpt_after"],
                    }

                return ExecutionOutcome(
                    TaskState.SUCCESS, {"side_effect_state": "none"}, publish=recover
                )
            elif "page_excerpt_after" in plan.draft.semantic_inputs:
                assert plan.frozen
                output = excerpt_page(
                    windows(plan.frozen.coverage)[int(str(plan.draft.semantic_inputs["page"]))]
                )
                async with self.stack.runtime.database.session() as db:
                    failed = await db.get(
                        Task, UUID(str(plan.draft.semantic_inputs["page_excerpt_after"]))
                    )
                    prior_run = (
                        await db.scalar(
                            select(AgentRun.id)
                            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                            .where(TaskAttempt.task_id == failed.id)
                            .order_by(TaskAttempt.attempt_no.desc())
                            .limit(1)
                        )
                        if failed
                        else None
                    )
                if not prior_run:
                    raise ValueError("原任务尚未核实结算")
                run = prior_run
            elif "assemble_from" in plan.draft.semantic_inputs:
                assert plan.frozen
                assert plan.node
                assert plan.node.root
                assert plan.source_runs
                output = collect_entries(plan.node.payload["timeline"])
                output["title"] = "整场总结 · 分章汇编"
                output["limitations"].append(ASSEMBLY_NOTE)
            else:
                result = await self.stack.runtime.run(
                    request,
                    context.claim,
                    authority_check=check,
                    before_send=before_send,
                    frozen_snapshot=plan.snapshot,
                )
                if result.trace.reservation_ids and not result.trace.cost_unknown:
                    # 供应商已返回且费用已知。之后即使本地发布失败，也不能记成外部结果未知。
                    await context.runtime.record_side_effect_state(context.claim, "confirmed")
                    provider_confirmed = True
                if result.kind == AgentOutcomeKind.WAITING_BUDGET:
                    reason = result.reason or ""
                    return ExecutionOutcome(
                        TaskState.WAITING_BUDGET,
                        {
                            "wait_reason": reason
                            if reason.startswith(("creator_", "system_"))
                            else "budget_waiting"
                        },
                    )
                if (
                    result.kind != AgentOutcomeKind.VALIDATED
                    or not result.output
                    or result.trace.simulated_cost
                    or result.trace.cost_unknown
                ):
                    if (
                        request.task_code == "PT-010"
                        and not result.trace.cost_unknown
                        and "finish_reason=length" in (result.reason or "")
                    ):
                        raise WorkerExecutionError(
                            "SUMMARY_TRUNCATED",
                            "总结输出达到上限，须核实结算后拆分",
                            retryable=False,
                            side_effect_state="confirmed",
                        )
                    raise WorkerExecutionError(
                        "ANALYSIS_FAILED",
                        diagnostic(result.reason, "分析未通过校验或费用待核对"),
                        retryable=result.kind == AgentOutcomeKind.RETRYABLE_FAILURE
                        and not result.trace.cost_unknown,
                        retry_after_seconds=result.retry_after_seconds,
                        side_effect_state=(
                            "unknown"
                            if result.trace.cost_unknown
                            else "confirmed"
                            if provider_confirmed
                            else "not_sent"
                        ),
                    )
                # 模型原始结果和调用证据保持不变；宿主写入时间轴前只收敛展示标题。
                output = concise_timeline_output(request.task_code, result.output)
                if plan.batch and "quality_refs" in plan.draft.semantic_inputs:
                    from .quality_refs import restore_refs

                    output = restore_refs(
                        output, plan.batch.anchor_ids, plan.draft.semantic_inputs["quality_refs"]
                    )
                run = result.trace.agent_run_id
            report = None
            if plan.frozen:
                if request.task_code == "PT-004":
                    coverage = plan.frozen.coverage
                    validate_page(
                        self.stack,
                        plan.snapshot,
                        coverage,
                        windows(coverage)[len(plan.finals)],
                        output,
                    )
                else:
                    assert plan.node
                    if "edition" in plan.node.payload:
                        output = edition.restore(output, request.envelope)
                        edition.validate_edition(output, plan.node)
                    validate_summary(
                        self.stack,
                        plan.snapshot,
                        plan.frozen.coverage,
                        plan.node.lines,
                        plan.node.payload,
                        output,
                    )
                    if plan.node.root and plan.node.payload.get("edition") in (
                        None,
                        edition.DETAIL,
                    ):
                        if plan.overview is not None:
                            output = edition.combined(plan.overview, output)
                        report = await assemble_report(
                            self.stack, plan.frozen, plan.finals, output, plan.chapters
                        )
        except ProviderNotFound:
            return ExecutionOutcome(
                TaskState.WAITING_AUTH, {"wait_reason": "analysis_model_unavailable"}
            )
        except TimelineInputChanged as exc:
            raise TaskSuperseded(str(exc)) from exc
        except (ValueError, KeyError) as exc:
            raise WorkerExecutionError(
                "INVALID_ANALYSIS",
                str(exc)[:200] or "场次、配置或证据不匹配",
                retryable=False,
                side_effect_state="confirmed" if provider_confirmed else "none",
            ) from exc
        session = UUID(plan.draft.scope_key)

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if (
                task.content_id != plan.content
                or task.input_manifest != context.manifest
                or await self.allowed(db, session, plan.batch is not None, lock=True)
                != plan.content
            ):
                raise ValueError("发布范围已失效")
            if plan.batch:
                batch = plan.batch.model_copy(update={"delta": output})
                if "quality_batch" in plan.draft.semantic_inputs:
                    from .quality_windows import save_window

                    if not run:
                        raise ValueError("限定时间轴必须有真实运行")
                    return await save_window(db, self, task, batch, run)
                try:
                    if any(
                        op["op"] not in request.envelope.payload["allowed_operations"]
                        for op in output["operations"]
                    ):
                        raise TimelineOperationError("DISALLOWED_OPERATION")
                    if not covers_increment(batch):
                        raise TimelineOperationError("ANCHOR_COVERAGE")
                    version = await publish(
                        db, batch, plan.content, agent_run_id=run, simulated=False
                    )
                    return {"result_version_ids": [str(version)]}
                except TimelineOperationError as error:
                    # 仅操作无效时改用原文，仍核验权限、基线和缺口。
                    fallback = excerpt_batch(batch, request, str(error))
                    version = await publish(db, fallback, plan.content, simulated=False)
                    return {
                        "result_version_ids": [str(version)],
                        "timeline_warning": str(error),
                        "run_id": str(run),
                    }
            if report:
                published = await publish_report(db, report, plan.base, task.id, run)
                if not run or plan.overview is not None:
                    published["source_runs"] = list(plan.source_runs)
                if (
                    not (plan.overview and plan.base)
                    # 逐任务下播总结直接由最终逐字稿生成，保留直播期实时时间轴；
                    # 不再用已停用的 PT-004 最终时间轴覆盖它。
                    and plan.draft.semantic_inputs.get("source_mode") != SUMMARY_ONLY_SOURCE
                    and await self.allowed(db, session, True, lock=True) == plan.content
                ):
                    try:
                        async with db.begin_nested():
                            rebuilt = await rebuild_timeline(
                                db, report, run or UUID(plan.source_runs[-1])
                            )
                        if rebuilt:
                            published["timeline_version_id"] = str(rebuilt)
                    except ValueError:
                        published["timeline_warning"] = "TIMELINE_REBUILD_CONFLICT"
                return published
            if (
                not plan.frozen
                or await ready_coverage(db, session, lock=True) != plan.frozen.coverage
            ):
                raise ValueError("重建窗口已失效")
            return {"output": output, "run_id": str(run)}

        return ExecutionOutcome(
            TaskState.SUCCESS,
            {"side_effect_state": "confirmed" if provider_confirmed else "none"}
            if plan.batch
            else {},
            publish=promote,
        )


def excerpt_batch(batch: Batch, request: AgentRequest, code: str) -> Batch:
    text = {UUID(a.ref): a.text for a in request.envelope.anchors}
    return batch.model_copy(
        update={
            "delta": {
                "base_version_ref": batch.delta["base_version_ref"],
                "operations": [
                    {
                        "op": "APPEND",
                        "local_key": str(i),
                        "entry": {
                            "heading": LIVE_EXCERPT_HEADING,
                            "summary": text[ref][:4000],
                            "state": "closed",
                            "anchor_refs": [str(ref)],
                        },
                    }
                    for i, ref in enumerate(batch.anchor_ids)
                ],
                "continuity_notes": [code],
            }
        }
    )
