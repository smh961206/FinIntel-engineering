"""下播后的离线摘录报告。只处理已确认结束的合成场次，不晋升为最终报告。"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import func, select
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
    RecordingRun,
    Report,
    Task,
    VersionCitation,
    VersionInput,
)
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic
from finintel.runtime.service import TaskDraft, TaskRuntime, TaskView
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, WorkerExecutionError

from .coverage import Coverage, read_coverage

SCHEMA = "live-partial-offline-v1"
KIND = "live.partial_report"
PROMPT_CODE = "PT-027"
LEGACY_PROMPT_CODE = "PT-010"
WAIT = timedelta(seconds=180)


class Snapshot(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    session_id: UUID
    content_id: UUID
    digest: str
    base: UUID | None


def _key(session_id: UUID) -> str:
    return f"offline:live:partial:{session_id}"


async def _snapshot(
    db: AsyncSession, session_id: UUID, *, lock: bool = False
) -> tuple[Coverage, Snapshot, Document | None, DocumentVersion | None]:
    coverage = await read_coverage(db, session_id, lock=lock)
    flags = (
        await db.scalars(
            select(RecordingRun.process_info).where(RecordingRun.session_id == session_id)
        )
    ).all()
    if not flags or any(info.get("synthetic") is not True for info in flags):
        raise ValueError("只允许合成录制生成离线报告")
    if not coverage.lines:
        raise ValueError("没有可引用的逐字稿")
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    if now < coverage.sealed_at + WAIT:
        raise ValueError("尚未到达下播覆盖检查时限")
    query = (
        select(Document)
        .join(Report, Report.document_id == Document.id)
        .where(Report.report_key == _key(session_id), Report.content_id == coverage.content_id)
    )
    if lock:
        query = query.with_for_update()
    doc = await db.scalar(query)
    head = None
    if doc:
        head = (
            await db.get(DocumentVersion, doc.current_version_id)
            if doc.current_version_id
            else None
        )
        if (
            doc.kind != "report"
            or doc.content_id != coverage.content_id
            or doc.state != "active"
            or not head
            or head.origin != "ai"
            or head.schema_version != SCHEMA
        ):
            raise ValueError("不能覆盖人工或不兼容报告")
    spec = Snapshot(
        session_id=session_id,
        content_id=coverage.content_id,
        digest=canonical_sha256(coverage.model_dump(mode="json")),
        base=head.id if head else None,
    )
    return coverage, spec, doc, head


async def enqueue_partial_report(runtime: TaskRuntime, session_id: UUID) -> TaskView:
    """显式离线入口。相同覆盖快照复用上次发布任务，迟到结果按新基线建立任务。"""
    async with runtime.database.session() as db:
        _, spec, _, head = await _snapshot(db, session_id)
        if head and head.input_hash == spec.digest:
            task_id = UUID(head.payload["task_id"])
            existing = await db.get(Task, task_id)
            if not existing or existing.kind != KIND or existing.content_id != spec.content_id:
                raise ValueError("已发布报告缺少对应业务任务")
        else:
            task_id = None
    if task_id:
        return await runtime.get_task(task_id)
    return await runtime.create_task(
        TaskDraft(
            kind=KIND,
            queue="batch_analysis",
            workflow_key="live_final",
            workflow_version="0.5",
            scope_key=str(session_id),
            node_id="standard_report",
            content_id=spec.content_id,
            semantic_inputs=spec.model_dump(mode="json"),
            handler=KIND,
            config_signature=f"{PROMPT_CODE}:1.0.0:{SCHEMA}",
        )
    )


def _prompt_code(config_signature: object) -> str:
    """按任务冻结的签名选择模板；旧任务重试仍使用原 PT-010。"""

    code = config_signature.split(":", 1)[0] if isinstance(config_signature, str) else ""
    if code not in {PROMPT_CODE, LEGACY_PROMPT_CODE}:
        raise ValueError("部分报告提示词版本不可用")
    return code


def _request(coverage: Coverage, spec: Snapshot, *, prompt_code: str = PROMPT_CODE) -> AgentRequest:
    # 有界摘录供 Fake 回放，既不推断主题也不生成无证据的事实。
    lines = coverage.lines
    sample = lines if len(lines) <= 8 else lines[:4] + lines[-4:]
    anchors = tuple(
        PromptAnchor(
            ref=str(line.anchor_id),
            text=line.raw_text[:500],
            location={
                "part_no": 1,
                "start_ms": line.start_ms,
                "end_ms": line.end_ms,
                "precision": line.precision,
            },
        )
        for line in sample
    )
    sections = [
        {
            "heading": f"{line.start_ms}–{line.end_ms} 毫秒 · "
            + ("校对稿" if line.corrected_version_id else "原稿"),
            "text": line.text[:300] + ("…" if len(line.text) > 300 else ""),
            "kind": "creator_statement",
            "anchor_refs": [str(line.anchor_id)],
            "evidence_refs": [],
        }
        for line in sample
    ]
    limits = ["离线摘录，尚未完成全局时间轴重建、事实核验和索引。"]
    if len(lines) > len(sample):
        limits.append("仅展示最早和最晚各四段。")
    if coverage.duration_ms is None:
        limits.append("总时长未知。")
    if coverage.gaps:
        limits.append(f"存在 {len(coverage.gaps)} 条缺失记录，详见覆盖清单。")
    if coverage.corrected_ms < coverage.transcribed_ms:
        limits.append("部分逐字稿尚未校对。")
    ratio = coverage.transcribed_bps
    percent = (
        f"转录覆盖率 {ratio // 100}.{ratio % 100:02d}%。"
        if ratio is not None
        else "转录覆盖率未知。"
    )
    output = {
        "title": "直播摘录（部分报告）",
        "brief": (
            f"已登记音频 {coverage.audio_ms} 毫秒，"
            f"已转录 {coverage.transcribed_ms} 毫秒，"
            f"已校对 {coverage.corrected_ms} 毫秒。{percent}"
        ),
        "brief_anchor_refs": [a.ref for a in anchors],
        "brief_evidence_refs": [],
        "sections": sections,
        "limitations": limits,
    }
    summary = coverage.model_dump(mode="json", exclude={"lines", "gaps"})
    summary["gap_count"] = len(coverage.gaps)
    if prompt_code not in {PROMPT_CODE, LEGACY_PROMPT_CODE}:
        raise ValueError("部分报告提示词不可用")
    envelope = PromptEnvelope(
        task_code=prompt_code,
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        anchors=anchors,
        payload={
            "content_meta": {"content_id": str(spec.content_id), "partial": True},
            "timeline": sections,
            "coverage": summary,
            "intelligence": [],
        },
    )
    versions = {line.raw_version_id for line in lines}
    versions.update(line.corrected_version_id for line in lines if line.corrected_version_id)
    return AgentRequest(
        task_code=prompt_code,
        model_role="fast",
        mode=RunMode.PIPELINE,
        envelope=envelope,
        limits=AgentLimits(max_rounds=2),
        approvals=ApprovalSet(
            task_allowed_tools=frozenset(),
            user_authorized_tools=frozenset(),
            provider_capabilities=frozenset(),
        ),
        input_version_ids=tuple(sorted(versions)),
        base_version_ref=str(spec.base) if spec.base else None,
        fake_chat_outputs=({"decision": "final", "output": output},),
    )


class PartialReportHandler:
    def __init__(self, runtime: AgentRuntime) -> None:
        self.runtime = runtime

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        context.lease.check()
        try:
            reg = self.runtime.providers.registration_for_role("fast")
            if (
                context.task_kind != KIND
                or type(reg.provider) is not FakeProvider
                or reg.provider_name != "fake"
            ):
                raise ValueError("仅允许离线报告")
            spec = Snapshot.model_validate(context.manifest["semantic_inputs"])
            async with self.runtime.database.session() as db:
                coverage, current, _, _ = await _snapshot(db, spec.session_id)
            if current != spec:
                raise ValueError("报告输入已变更")
            request = _request(
                coverage, spec, prompt_code=_prompt_code(context.manifest.get("config_signature"))
            )
        except (ValueError, KeyError) as exc:
            raise WorkerExecutionError(
                "STALE_PARTIAL_REPORT", "报告输入已失效", retryable=False, side_effect_state="none"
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
            or not isinstance(request.fake_chat_outputs[0], dict)
            or result.output != request.fake_chat_outputs[0]["output"]
        ):
            raise WorkerExecutionError(
                "PARTIAL_REPORT_FAILED",
                "离线报告未通过验证",
                retryable=result.kind == AgentOutcomeKind.RETRYABLE_FAILURE,
                side_effect_state="unknown" if result.trace.cost_unknown else "none",
            )
        output = result.output

        async def promote(db: AsyncSession, task: Task) -> dict[str, object]:
            if task.content_id != spec.content_id or task.input_manifest != context.manifest:
                raise ValueError("报告任务已变更")
            return await _publish(db, task.id, spec, result.trace.agent_run_id, output)

        return ExecutionOutcome(TaskState.PARTIAL_SUCCESS, {"simulated": True}, publish=promote)


async def _publish(
    db: AsyncSession, task_id: UUID, spec: Snapshot, run_id: UUID, output: dict[str, Any]
) -> dict[str, object]:
    coverage, current, doc, head = await _snapshot(db, spec.session_id, lock=True)
    if current != spec:
        raise ValueError("覆盖清单或报告基线已变化")
    if not doc:
        doc = Document(content_id=spec.content_id, kind="report")
        db.add(doc)
        await db.flush()
        db.add(
            Report(
                document_id=doc.id,
                kind="live_partial",
                content_id=spec.content_id,
                report_key=_key(spec.session_id),
            )
        )
    body = [output["title"], output["brief"], *output["limitations"]]
    labels = {
        "AUDIO_MISSING": "缺少音频",
        "ASR_MISSING": "未转录",
        "CORRECTION_MISSING": "未校对",
        "TAIL_UNVERIFIED": "尾片未核验",
        "DISCONNECT": "录制中断",
    }
    for gap in coverage.gaps:
        end = f"{gap.end_ms} 毫秒" if gap.end_ms is not None else "终点未知"
        body.append(f"{gap.start_ms} 毫秒至{end} · {labels.get(gap.reason, '录制缺口')}")
    for section in output["sections"]:
        body.extend((section["heading"], section["text"]))
    version = DocumentVersion(
        document_id=doc.id,
        revision=head.revision + 1 if head else 1,
        parent_version_id=spec.base,
        origin="ai",
        schema_version=SCHEMA,
        input_hash=spec.digest,
        agent_run_id=run_id,
        body="\n\n".join(body),
        payload={
            "simulated": True,
            "partial": True,
            "task_id": str(task_id),
            "report": output,
            "coverage": coverage.model_dump(mode="json", exclude={"lines"}),
        },
    )
    db.add(version)
    await db.flush()
    for pos, ref in enumerate(output["brief_anchor_refs"]):
        db.add(VersionCitation(version_id=version.id, position=pos, anchor_id=UUID(ref)))
    for line in coverage.lines:
        db.add(
            VersionInput(
                version_id=version.id, input_version_id=line.raw_version_id, role="raw_asr"
            )
        )
        if line.corrected_version_id:
            db.add(
                VersionInput(
                    version_id=version.id,
                    input_version_id=line.corrected_version_id,
                    role="corrected",
                )
            )
    doc.current_version_id = version.id
    await db.flush()
    await DomainEventWriter().append(
        db,
        topic=EventTopic.REPORT_UPDATED,
        object_id=doc.id,
        payload={"resource_id": doc.id, "version_id": version.id, "revision": version.revision},
    )
    return {"result_version_ids": [str(version.id)], "partial": True}
