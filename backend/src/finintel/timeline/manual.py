"""对当前冻结报告执行单阶段重算，保留旧报告并复用已发布的主题引用。"""

from uuid import UUID

from sqlalchemy import String, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.errors import AIError, ProviderNotFound
from finintel.ai.models import AgentOutcomeKind
from finintel.ai.resources import canonical_sha256
from finintel.ai.scene_routing import FrozenRoute
from finintel.ai.service_policy import freeze_task_route
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    Report,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.history import visible
from finintel.live_policy import STAGES
from finintel.runtime.errors import RerunNotAllowed
from finintel.runtime.service import UNKNOWN_SIDE_EFFECT_REASON, TaskDraft, TaskRuntime
from finintel.runtime.states import TASK_TERMINAL_STATES, TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from . import edition
from .analysis import AnalysisHandler, Plan
from .final_store import current, publish_report, rebuild_timeline
from .hierarchy import SummaryNode
from .summary_plan import Output, settled_failures
from .summary_tasks import WORKFLOW, SummaryStage, chapter_material, chapter_run_ids
from .summary_view import LOCAL_ASSEMBLY_NOTE
from .transcript_final import WORKFLOW as REPORT_WORKFLOW
from .transcript_final import (
    ReplayReport,
    assemble_report,
    freeze_report,
    ready_coverage,
    summary_payload,
    validate_summary,
)

# 新旧终态只用于筛选候选，是否可复用由发布版本、来源与检查点共同决定。
_PUBLISHED_STATES = ("SUCCESS", "PARTIAL_SUCCESS")


async def published_chapters(
    db: AsyncSession, head: DocumentVersion, publisher: Task, report: ReplayReport
) -> Task:
    """从当前报告反查唯一成功的分章任务。临时汇编可能还含概览或详述，不能充当分章。"""
    coverage = report.coverage
    spec = publisher.input_manifest["semantic_inputs"]
    if (
        publisher.kind != "live.summary"
        or publisher.content_id != coverage.content_id
        or publisher.state not in _PUBLISHED_STATES
        or publisher.result_manifest.get("next_request") is not None
        or publisher.result_manifest.get("result_version_ids") != [str(head.id)]
        or head.payload.get("task_id") != str(publisher.id)
        or head.payload.get("simulated") is not False
        or spec.get("session_id") != str(coverage.session_id)
        or spec.get("code") != "PT-010"
        or spec.get("digest") != head.input_hash
        or head.input_hash != report.input_hash
    ):
        raise ValueError("整场总结来源不匹配")
    stage = spec.get("summary_stage")
    source = spec.get("recovered_from_task_id")
    if (head.agent_run_id is None or source is not None) and (
        head.agent_run_id is not None
        or not isinstance(source, str)
        or UUID(source) == publisher.id
        or stage not in ("overview", "detail")
        or spec.get("base") != (str(head.parent_version_id) if head.parent_version_id else None)
        or publisher.input_manifest.get("external_side_effects") is not False
        or publisher.result_manifest.get("source_task_id") != source
        or publisher.result_manifest.get("run_ids")
        or LOCAL_ASSEMBLY_NOTE not in report.limitations
        or LOCAL_ASSEMBLY_NOTE not in report.report.get("limitations", [])
    ):
        raise ValueError("缺少本地汇编发布凭据")
    fields = Task.input_manifest["semantic_inputs"]
    query = select(Task).where(
        Task.kind == "live.summary",
        Task.content_id == coverage.content_id,
        Task.state.in_(_PUBLISHED_STATES),
        fields["code"].astext == "PT-010",
        fields["session_id"].astext == str(coverage.session_id),
        fields["digest"].astext == report.input_hash,
        fields["summary_stage"].astext == "chapters",
        Task.result_manifest["next_request"].astext.is_(None),
        visible("task", Task.id),
    )
    if stage == "regenerate":
        query = query.where(Task.id == UUID(spec["chapter_task_id"]))
    elif stage in ("overview", "detail"):
        query = query.where(fields["base"].astext.is_not_distinct_from(spec.get("base")))
    else:
        raise ValueError("没有可复用的分章阶段")
    matched = list(await db.scalars(query.limit(2)))
    if len(matched) != 1:
        raise ValueError("找不到唯一的原始分章任务")
    task = matched[0]
    chapters, pages = chapter_material(task)
    workflow = task.result_manifest["workflows"][WORKFLOW]
    if (
        not chapters
        or not pages
        or workflow.get("inflight")
        or any(item.get("digest") != report.input_hash for item in workflow["steps"].values())
        or {ref for page in pages for section in page["sections"] for ref in section["anchor_refs"]}
        != {str(line.anchor_id) for line in coverage.lines}
    ):
        raise ValueError("分章检查点或原文引用不完整")
    return task


async def only_recovered_holds(db: AsyncSession, chapter: Task, report: ReplayReport) -> bool:
    """仅放行当前分章基线上已对账、已本地补偿且未批准重发的旧挂起任务。"""
    held = list(
        await db.scalars(
            select(Task).where(
                Task.content_id == report.coverage.content_id,
                Task.kind.in_(STAGES.keys()),
                Task.state.not_in(TASK_TERMINAL_STATES),
            )
        )
    )
    for task in held:
        spec = task.input_manifest.get("semantic_inputs") or {}
        if (
            task.kind != "live.summary"
            or task.state != "RETRY_WAITING"
            or task.control != "none"
            or task.control_reason != UNKNOWN_SIDE_EFFECT_REASON
            or not TaskRuntime.retry_approval_required(task)
            or spec.get("code") != "PT-010"
            or spec.get("summary_stage") not in ("chapters", "overview", "detail")
            or spec.get("digest") != report.input_hash
            or spec.get("session_id") != str(report.coverage.session_id)
            or spec.get("base") != chapter.input_manifest["semantic_inputs"].get("base")
        ):
            return False
        recovered = select(Task.id).where(
            Task.kind == task.kind,
            Task.content_id == task.content_id,
            Task.state.in_(_PUBLISHED_STATES),
            Task.result_manifest["next_request"].astext.is_(None),
            Task.input_manifest["external_side_effects"].as_boolean().is_(False),
            Task.input_manifest["semantic_inputs"]
            == {**spec, "recovered_from_task_id": str(task.id)},
            Task.result_manifest["source_task_id"].astext == str(task.id),
            visible("task", Task.id),
        )
        if spec["summary_stage"] == "chapters":
            recovered = recovered.where(Task.id == chapter.id)
        else:
            # 不能用无效版本号或同场其他报告替代本次恢复。后续人工重算可有新版，
            # 这里核对原恢复任务自己的发布版本，不要求它仍是当前版。
            recovered = (
                recovered.join(
                    DocumentVersion,
                    Task.result_manifest["result_version_ids"]
                    == func.jsonb_build_array(cast(DocumentVersion.id, String)),
                )
                .join(Report, Report.document_id == DocumentVersion.document_id)
                .where(
                    Report.content_id == task.content_id,
                    Report.kind == "live_transcript",
                    Report.report_key == f"{REPORT_WORKFLOW}:{report.coverage.session_id}",
                    DocumentVersion.schema_version == REPORT_WORKFLOW,
                    DocumentVersion.origin == "ai",
                    DocumentVersion.agent_run_id.is_(None),
                    DocumentVersion.input_hash == report.input_hash,
                    DocumentVersion.payload["task_id"].astext == cast(Task.id, String),
                    DocumentVersion.payload["simulated"].as_boolean().is_(False),
                    DocumentVersion.payload["limitations"].contains([LOCAL_ASSEMBLY_NOTE]),
                )
            )
        if not await db.scalar(recovered):
            return False
    _, reconciled = await settled_failures(db, held)
    return bool(held) and all(t.idempotency_key in reconciled for t in held)


async def regeneration_resume(
    db: AsyncSession,
    head: DocumentVersion,
    publisher: Task,
    chapter: Task,
    report: ReplayReport,
    *,
    policy: object = None,
) -> tuple[dict[str, object], dict[str, Output]]:
    """新确认只接续同一发布基线上的人工重算。旧确认依然指向旧任务。"""
    fields = Task.input_manifest["semantic_inputs"]
    previous = list(
        await db.scalars(
            select(Task)
            .where(
                Task.kind == "live.summary",
                Task.content_id == publisher.content_id,
                Task.rerun_of_task_id == publisher.id,
                Task.state.in_(("FAILED", "CANCELLED")),
                fields["summary_stage"].astext == "regenerate",
                fields["report"].astext == str(head.id),
            )
            .order_by(Task.created_at.desc(), Task.id.desc())
        )
    )
    if not previous:
        return {}, {}
    # 旧尝试可能只留下预留，尚无运行结果或检查点。换路由和新确认都不能跳过。
    pending = (
        select(UsageReservation.id)
        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(
            TaskAttempt.task_id.in_([task.id for task in previous]),
            UsageReservation.state.in_(("reserved", "submitted", "unknown")),
        )
    )
    if await db.scalar(select(pending.exists())):
        raise RerunNotAllowed("上一次整场重算仍有未决预留，请先核对费用。")
    if policy is None:
        preview: dict[str, object] = {
            "runtime_handler": "live.analysis",
            "semantic_inputs": {"code": "PT-010"},
        }
        await freeze_task_route(db, preview)
        policy = preview["chat_policy"]
    route = FrozenRoute.model_validate(policy)
    if route.code != "PT-010":
        raise ValueError("重算路由不匹配")
    steps: dict[str, Output] = {}
    replacements: set[str] = set()
    versions = [str(v) for v in report.prompt_versions["PT-010"]]
    for prior in previous:
        manifest = prior.input_manifest
        spec = manifest["semantic_inputs"]
        if (
            manifest["manual_live"]["stage"] != "summary"
            or spec["code"] != "PT-010"
            or spec["session_id"] != str(report.coverage.session_id)
            or spec["digest"] != report.input_hash
            or spec["chapter_task_id"] != str(chapter.id)
            or await TaskRuntime.reconciliation_required(db, prior)
        ):
            raise RerunNotAllowed("上一次整场重算范围已变化，或需先核对费用。")
        old = FrozenRoute.model_validate(manifest["chat_policy"])
        if old.code != route.code or old.route != route.route:
            break
        saved = prior.result_manifest.get("workflows", {}).get(WORKFLOW, {}).get("steps", {})
        if not saved:
            continue
        rows = await db.execute(
            select(
                AgentRun.id,
                AgentRun.model_snapshot["request_profile"].astext,
                UsageReservation.state,
                UsageLedger.quality,
                UsageLedger.usage["real_supplier_spend"].as_boolean(),
            )
            .select_from(AgentRun)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(
                TaskAttempt.task_id == prior.id,
                AgentRun.agent_kind == "PT-010",
                AgentRun.state == "VALIDATED",
                AgentRun.input_manifest["prompt_version_ids"] == versions,
                UsageReservation.state != "released",
            )
        )
        verified = set()
        for run_id, profile, state, quality, real in rows:
            if state != "settled" or quality != "reported" or real is not True:
                raise ValueError("重算检查点费用未核实")
            verified.add((str(run_id), profile))
        for key, step in saved.items():
            profile, _, number = key.partition(":")
            if (
                not (key == "overview:0" or (profile == "detail" and number.isdecimal()))
                or step["digest"] != report.input_hash
                or (step["run_id"], profile) not in verified
                or (key in steps and key not in replacements)
            ):
                raise ValueError("重算检查点与原任务不匹配")
            # 只有新预览已指明冲突页且确认后确实重新生成，才允许该页覆盖更早的检查点。
            steps.setdefault(key, step)
            replacements.discard(key)
            if profile == "detail" and key in spec.get("conflicting_detail_pages", []):
                replacements.add(key)
    if steps and "overview:0" not in steps:
        raise ValueError("详述缺少原概览")
    # 单页合法仍可能在跨页汇编时重复。预览先按发布顺序核对，只有新确认才能重算冲突页。
    conflicts: list[str] = []
    if steps:
        combined = steps["overview:0"]["output"]
        details = (key for key in steps if key.startswith("detail:"))
        for key in sorted(details, key=lambda k: int(k.partition(":")[2])):
            try:
                combined = edition.combined(combined, steps[key]["output"])
            except ValueError:
                del steps[key]
                conflicts.append(key)
    return {
        "retry_after": str(previous[0].id),
        "resume_digest": canonical_sha256([route.route.model_dump(mode="json"), steps]),
        **({"conflicting_detail_pages": conflicts} if conflicts else {}),
    }, steps


class ManualReport(AnalysisHandler):
    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        if not context.manifest.get("manual_live"):
            return await super().execute(context)
        try:
            return await self._manual(context)
        except ProviderNotFound:
            return ExecutionOutcome(
                TaskState.WAITING_AUTH, {"wait_reason": "analysis_model_unavailable"}
            )
        except (ValueError, KeyError, AIError, RerunNotAllowed) as exc:
            raise WorkerExecutionError(
                "INVALID_ANALYSIS",
                "重算范围、配置或证据不匹配",
                retryable=False,
                side_effect_state="none",
            ) from exc

    async def _manual(self, context: ExecutionContext) -> ExecutionOutcome:
        spec = context.manifest["semantic_inputs"]
        if not isinstance(spec, dict):
            raise ValueError("缺少独立重算范围")
        session = self.session(UUID(str(spec["session_id"])))
        base = UUID(str(spec["report"]))
        topics = context.task_kind == "live.topics"
        task = (await context.runtime.get_task(context.claim.task_id)).task
        cid = task.content_id
        if not cid or not task.rerun_of_task_id or task.kind not in ("live.summary", "live.topics"):
            raise ValueError("重算任务不匹配")

        regenerate = not topics and spec.get("summary_stage") == "regenerate"

        async def check(
            db: AsyncSession, lock: bool = False
        ) -> tuple[ReplayReport, DocumentVersion]:
            context.lease.check()
            if await self.allowed(db, session, topics, lock=lock) != cid:
                raise ValueError("场次准入变化")
            _, head = await current(db, session, cid, lock=lock)
            if (
                not head
                or head.id != base
                or (not head.agent_run_id and not regenerate)
                or head.input_hash != spec["digest"]
            ):
                raise ValueError("总结基线变化")
            old = ReplayReport.model_validate(
                {k: head.payload[k] for k in ReplayReport.model_fields}
            )
            if old.coverage != await ready_coverage(db, session, lock=lock, frozen=True):
                raise ValueError("覆盖变化")
            if topics:
                q = select(Document.current_version_id).where(
                    Document.content_id == cid,
                    Document.kind == "timeline",
                    Document.state == "active",
                )
                if str(await db.scalar(q.with_for_update() if lock else q)) != spec["timeline"]:
                    raise ValueError("时间轴基线已变化")
            return old, head

        source_task = None
        resumed: dict[str, Output] = {}
        async with context.runtime.database.session() as db:
            old, head = await check(db)
            # 分阶段任务由 SummaryStage 逐页核验账本，保留已结算的概览和详述检查点。
            if regenerate:
                publisher = await db.get(Task, task.rerun_of_task_id)
                if not publisher:
                    raise ValueError("原发布任务不存在")
                source_task = await published_chapters(db, head, publisher, old)
                if str(source_task.id) != spec["chapter_task_id"]:
                    raise ValueError("分章基线已变化")
                if spec.get("retry_after"):
                    retry, resumed = await regeneration_resume(
                        db,
                        head,
                        publisher,
                        source_task,
                        old,
                        policy=context.manifest["chat_policy"],
                    )
                    if not retry or any(spec.get(k) != value for k, value in retry.items()):
                        raise ValueError("重算检查点或路由已变化，请重新预览")
            elif await db.scalar(
                select(UsageReservation.id)
                .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                .where(TaskAttempt.task_id == task.id, UsageReservation.state != "released")
                .limit(1)
            ):
                raise WorkerExecutionError(
                    "ANALYSIS_PRIOR_USAGE",
                    "请先核对费用",
                    retryable=False,
                    side_effect_state="unknown",
                )
        if topics:

            async def local(db: AsyncSession, locked: Task) -> dict[str, object]:
                report, original = await check(db, True)
                if not original.agent_run_id:
                    raise ValueError("缺少时间轴运行来源")
                version = await rebuild_timeline(db, report, original.agent_run_id)
                if not version:
                    raise ValueError("无法替换人工时间轴")
                return {"result_version_ids": [str(version)]}

            return ExecutionOutcome(TaskState.SUCCESS, {}, publish=local)
        if regenerate:
            rebuild, summary = await self.report_snapshots(session, cid)
            frozen = await freeze_report(
                self.stack, session, rebuild=rebuild, summary=summary, recheck=True
            )
        else:
            frozen = await freeze_report(self.stack, session, recheck=True)
        if frozen.digest != old.input_hash:
            raise ValueError("提示词或输入变化")
        draft = TaskDraft(
            kind=task.kind,
            queue="batch_analysis",
            workflow_key="live_summary",
            workflow_version="1",
            scope_key=str(session),
            node_id="PT-010",
            semantic_inputs=spec,
            config_signature=str(context.manifest["config_signature"]),
        )
        if regenerate:
            if not source_task or "专题版 v1.3." not in frozen.summary.task.body:
                raise ValueError("原总结分章版本不匹配")
            chapters, leaves = chapter_material(source_task)
            plan = Plan(
                draft,
                frozen.summary,
                cid,
                frozen=frozen,
                base=base,
                chapters=chapters,
                leaf_chapters=leaves,
                source_runs=chapter_run_ids(source_task),
            )
            return await SummaryStage(self, context, plan).execute(resumed=resumed)
        finals = ({"entries": list(old.timeline), "coverage_notes": list(old.coverage_notes)},)
        node = SummaryNode(
            old.coverage.lines, summary_payload(old.coverage, finals, old.coverage.lines), True
        )
        plan = Plan(
            draft,
            frozen.summary,
            cid,
            frozen=frozen,
            finals=finals,
            node=node,
            base=base,
            chapters=old.chapters,
        )
        request = await plan.request(self.stack, context, self.pilot)

        async def before_send() -> None:
            async with context.runtime.database.session() as db:
                await check(db)
            await context.runtime.record_side_effect_state(context.claim, "submitted")

        async def authority() -> None:
            context.lease.check()

        result = await self.stack.runtime.run(
            request,
            context.claim,
            authority_check=authority,
            before_send=before_send,
            frozen_snapshot=frozen.summary,
        )
        if result.kind == AgentOutcomeKind.WAITING_BUDGET:
            return ExecutionOutcome(TaskState.WAITING_BUDGET, {"wait_reason": "budget_waiting"})
        if (
            result.kind != AgentOutcomeKind.VALIDATED
            or not result.output
            or result.trace.simulated_cost
            or result.trace.cost_unknown
        ):
            raise WorkerExecutionError(
                "ANALYSIS_FAILED",
                "总结未通过验证或费用待核对",
                retryable=False,
                side_effect_state="unknown" if result.trace.cost_unknown else "none",
            )
        validate_summary(
            self.stack, frozen.summary, old.coverage, node.lines, node.payload, result.output
        )
        report = await assemble_report(self.stack, frozen, finals, result.output, old.chapters)

        async def promote(db: AsyncSession, locked: Task) -> dict[str, object]:
            await check(db, True)
            return await publish_report(db, report, base, locked.id, result.trace.agent_run_id)

        return ExecutionOutcome(
            TaskState.SUCCESS,
            {},
            publish=promote,
        )
