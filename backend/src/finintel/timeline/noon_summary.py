"""ADR-334。两场已发布时间轴分章的定向综合，不能由自动扫描发起。"""

from dataclasses import replace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import PromptVersion, Task
from finintel.runtime.service import TaskDraft
from finintel.summary_phases import SYNTHESIS_POLICY

from .analysis import KIND, AnalysisHandler, Plan
from .final_store import current, current_timeline
from .quality_outline import Outline, verified_outline
from .summary_tasks import next_stage
from .transcript_final import WORKFLOW, FrozenInput, ReplayReport, freeze_report

# 仅原始两份 V2。新版发布或人工编辑后同一入口立即失效。
BASES = {
    UUID("697109fc-55e0-4ec5-b614-9951675a2ceb"): UUID("8a8562a1-a828-49f4-954f-10236b7cb174"),
    UUID("9b49fdcc-5796-4bb4-858b-62bb9747cd83"): UUID("078e577c-66da-410d-a108-061454cee55b"),
}
V36 = UUID("93a72491-6d07-454d-b3c1-bf112509f7a5")


async def check_source(
    db: AsyncSession, frozen: FrozenInput, *, lock: bool = False
) -> tuple[UUID, UUID, Task]:
    sid = frozen.coverage.session_id
    content = frozen.coverage.content_id
    _, head = await current(db, sid, content, lock=lock)
    if (
        not head
        or head.id != BASES.get(sid)
        or head.origin != "ai"
        or head.revision != 2
        or not head.parent_version_id
        or head.input_hash != frozen.digest
    ):
        raise ValueError("午场补全基线已变化")
    old = ReplayReport.model_validate({k: head.payload[k] for k in ReplayReport.model_fields})
    publisher = await db.get(Task, UUID(head.payload["task_id"]))
    topic = await current_timeline(db, content, lock=lock)
    if (
        not publisher
        or publisher.content_id != content
        or publisher.state != "SUCCESS"
        or old.coverage != frozen.coverage
        or not topic
        or topic.origin != "ai"
        or publisher.input_manifest["semantic_inputs"].get("quality_timeline") != str(topic.id)
    ):
        raise ValueError("午场分章来源已变化")
    ids = tuple(v.id for v in frozen.summary.versions)
    if (
        V36 not in ids
        or old.prompt_versions["PT-010"] != ids
        or set(
            await db.scalars(
                select(PromptVersion.id).where(
                    PromptVersion.id.in_(ids), PromptVersion.state == "published"
                )
            )
        )
        != set(ids)
    ):
        raise ValueError("午场正式提示词已变化")
    return head.id, head.parent_version_id, publisher


def _next(
    frozen: FrozenInput, base: UUID, publisher: Task, outline: Outline, records: list[Task]
) -> Plan | None:
    sid = frozen.coverage.session_id
    source = publisher.input_manifest["semantic_inputs"]
    if (
        base != BASES.get(sid)
        or not outline.chapters
        or any(source.get(k) != v for k, v in outline.identity().items())
    ):
        raise ValueError("午场已验分章不匹配")
    versions = {
        s.template.code: [str(v.id) for v in s.versions] for s in (frozen.rebuild, frozen.summary)
    }
    job = TaskDraft(
        kind="live.summary",
        handler=KIND,
        queue="batch_analysis",
        workflow_key=WORKFLOW,
        workflow_version="1",
        scope_key=str(sid),
        node_id="PT-010",
        content_id=frozen.coverage.content_id,
        semantic_inputs={
            "session_id": str(sid),
            "code": "PT-010",
            "digest": frozen.digest,
            "base": str(base),
            "page": 0,
            "synthesis_policy": SYNTHESIS_POLICY,
            "noon_source": str(publisher.id),
            **outline.identity(),
        },
        input_manifest={"report_prompt_versions": versions},
        config_signature="live-analysis-tree-v4",
        external_side_effects=True,
    )
    for row in records:
        m = row.input_manifest
        if (
            row.state in ("FAILED", "CANCELLED", "PARTIAL_SUCCESS")
            or m.get("report_prompt_versions") != versions
            or any(m["semantic_inputs"].get(k) != v for k, v in job.semantic_inputs.items())
        ):
            raise ValueError("午场补全已有失败或输入变化，停止接续")
    plan = next_stage(job, frozen, base, records, settled=set(), verified_chapters=outline.chapters)
    active = [r.idempotency_key for r in records if r.state != "SUCCESS"]
    if active and (not plan or active != [plan.draft.idempotency_key()]):
        raise ValueError("另有未结束的午场补全任务")
    return replace(plan, chapters=outline.navigation) if plan else None


async def plan_noon(handler: AnalysisHandler, sid: UUID) -> Plan | None:
    if sid not in BASES or handler.session(sid) != sid:
        raise ValueError("非指定午场")
    database = handler.stack.runtime.database
    async with database.session() as db:
        content = await handler.allowed(db, sid, False)
        if not content:
            raise ValueError("午场未获授权")
    frozen = await freeze_report(handler.stack, sid)
    if frozen.coverage.content_id != content or frozen.coverage.session_id != sid:
        raise ValueError("午场归属已变化")
    async with database.session() as db:
        base, parent, publisher = await check_source(db, frozen)
        outline = await verified_outline(db, frozen.coverage, parent)
        records = list(
            await db.scalars(
                select(Task).where(
                    Task.kind == "live.summary",
                    Task.content_id == content,
                    Task.input_manifest["semantic_inputs"]["noon_source"].astext
                    == str(publisher.id),
                )
            )
        )
    return _next(frozen, base, publisher, outline, records)
