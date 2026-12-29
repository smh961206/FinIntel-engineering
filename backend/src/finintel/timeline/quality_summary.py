"""ADR-331。仅供显式整场计划调用，既有分章和常规任务不参与重算。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import Task
from finintel.quality_batch import BATCH_ID, bind_quality_batch, check_quality_batch, validate_batch
from finintel.runtime.service import TaskDraft
from finintel.summary_focus import CONTEXT_POLICY

from .analysis import KIND, AnalysisHandler, Plan
from .closeout import pending_text
from .final_store import current
from .summary_tasks import next_stage
from .transcript_final import WORKFLOW, FrozenInput, freeze_report


async def check_summary_base(
    db: AsyncSession, batch: dict[str, object], content: UUID, *, lock: bool = False
) -> UUID | None:
    sid = validate_batch(batch)
    await check_quality_batch(db, batch, "PT-010", content)
    if await db.scalar(pending_text(content, wait_layout=True)):
        raise ValueError("历史重算文字阶段尚未结束")
    _, head = await current(db, sid, content, lock=lock)
    if (str(head.id) if head else None) != batch["base_version_id"]:
        raise ValueError("整场重算报告基线已变化")
    return head.id if head else None


def _next(
    frozen: FrozenInput, batch: dict[str, object], base: UUID | None, records: list[Task]
) -> Plan | None:
    session = validate_batch(batch)
    content = frozen.coverage.content_id
    versions = {
        s.template.code: [str(v.id) for v in s.versions] for s in (frozen.rebuild, frozen.summary)
    }
    if (
        session != frozen.coverage.session_id
        or (str(base) if base else None) != batch["base_version_id"]
        or versions["PT-010"] != batch["prompt_ids"]
        or CONTEXT_POLICY not in frozen.summary.task.body
    ):
        raise ValueError("整场重算场次或发布版本不匹配")
    job = bind_quality_batch(
        TaskDraft(
            kind="live.summary",
            handler=KIND,
            queue="batch_analysis",
            workflow_key=WORKFLOW,
            workflow_version="1",
            scope_key=str(session),
            node_id="PT-010",
            content_id=content,
            semantic_inputs={
                "session_id": str(session),
                "code": "PT-010",
                "digest": frozen.digest,
                "page": 0,
                "base": batch["base_version_id"],
            },
            input_manifest={"report_prompt_versions": versions},
            config_signature="live-analysis-tree-v4",
            external_side_effects=True,
        ),
        batch,
    )
    active = []
    for row in records:
        manifest = row.input_manifest
        spec = manifest["semantic_inputs"]
        if (
            row.content_id != content
            or manifest.get("quality_batch") != batch
            or manifest.get("report_prompt_versions") != versions
            or any(spec.get(k) != v for k, v in job.semantic_inputs.items())
            or not spec.get("request_key")
        ):
            raise ValueError("整场重算已有不同的冻结输入")
        if row.state in ("FAILED", "CANCELLED", "PARTIAL_SUCCESS") or spec.get(
            "recovered_from_task_id"
        ):
            raise ValueError("整场重算有未通过的请求，保留原稿")
        if row.state != "SUCCESS":
            active.append(row.idempotency_key)
    # 仅沿本批的有效请求接续，不调度失败后的本地汇编，也不沿用历史分章。
    plan = next_stage(job, frozen, base, records, settled=set())
    if active and (not plan or active != [plan.draft.idempotency_key()]):
        raise ValueError("整场重算有其他未结束的请求")
    return plan


async def plan_quality_summary(
    handler: AnalysisHandler, quality_batch: dict[str, object]
) -> Plan | None:
    """单场每次仅规划一个请求。派单和全批预算由统一调度负责。"""
    sid = handler.session(validate_batch(quality_batch))
    database = handler.stack.runtime.database
    async with database.session() as db:
        content = await handler.allowed(db, sid, False)
        if not content:
            raise ValueError("整场重算场次未获授权")
        await check_summary_base(db, quality_batch, content)
    # report_snapshots 会固定原报告版本，显式重算必须使用当前发布的三层提示词。
    frozen = await freeze_report(handler.stack, sid)
    async with database.session() as db:
        base = await check_summary_base(db, quality_batch, content)
        if frozen.coverage.content_id != content:
            raise ValueError("整场重算内容归属已变化")
        records = list(
            await db.scalars(
                select(Task).where(
                    Task.kind == "live.summary",
                    Task.content_id == content,
                    Task.input_manifest["quality_batch"]["batch_id"].astext == BATCH_ID,
                )
            )
        )
    return _next(frozen, quality_batch, base, records)
