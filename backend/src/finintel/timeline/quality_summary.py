"""ADR-331。仅供显式整场计划调用，既有分章和常规任务不参与重算。"""

from dataclasses import replace
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import Task
from finintel.quality_batch import BATCH_ID, bind_quality_batch, check_quality_batch, validate_batch
from finintel.runtime.service import TaskDraft
from finintel.summary_focus import CONTEXT_POLICY

from .analysis import KIND, AnalysisHandler, Plan
from .closeout import pending_text
from .final_store import current, current_timeline
from .quality_outline import BASES, FAILED_PAGE, Outline, verified_outline
from .summary_plan import settled_failures
from .summary_tasks import next_stage
from .transcript_final import WORKFLOW, FrozenInput, freeze_report


async def check_summary_base(
    db: AsyncSession,
    batch: dict[str, object],
    content: UUID,
    *,
    lock: bool = False,
    timeline: object = None,
) -> UUID | None:
    sid = validate_batch(batch)
    await check_quality_batch(db, batch, "PT-010", content)
    if await db.scalar(pending_text(content, wait_layout=True)):
        raise ValueError("历史重算文字阶段尚未结束")
    _, head = await current(db, sid, content, lock=lock)
    if (str(head.id) if head else None) != batch["base_version_id"]:
        raise ValueError("整场重算报告基线已变化")
    if timeline is not None:
        source = await current_timeline(db, content, lock=lock)
        if not source or str(source.id) != timeline or source.origin != "ai":
            raise ValueError("整场分章时间轴已变化")
    return head.id if head else None


def _next(
    frozen: FrozenInput,
    batch: dict[str, object],
    base: UUID | None,
    records: list[Task],
    *,
    outline: Outline | None = None,
    settled: frozenset[str] = frozenset(),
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
    if outline:
        if session not in BASES or BASES[session] != base or not outline.chapters:
            raise ValueError("整场时间轴分章未获授权")
        # 唯一旧分章失败必须仍是同一基线、同版、同输入的首单。失败本身永不改写。
        old = next((r for r in records if r.id == FAILED_PAGE), None)
        if old:
            first = next_stage(job, frozen, base, [], settled=set())
            if (
                not first
                or old.state != "FAILED"
                or old.idempotency_key not in settled
                or old.content_id != content
                or old.idempotency_key != first.draft.idempotency_key()
                or old.input_manifest["semantic_inputs"] != first.draft.semantic_inputs
                or old.input_manifest.get("quality_batch") != batch
                or old.input_manifest.get("report_prompt_versions") != versions
            ):
                raise ValueError("整场首单未通过结算或来源核对")
            records = [r for r in records if r.id != FAILED_PAGE]
        job = replace(
            job,
            semantic_inputs={
                **job.semantic_inputs,
                **outline.identity(),
                **({"unusable_chapter": str(old.id)} if old else {}),
            },
        )
    active = []
    failures = {
        str(r.id)
        for r in records
        if outline
        and r.state == "FAILED"
        and r.idempotency_key in settled
        and r.input_manifest.get("external_side_effects") is True
        and r.input_manifest["semantic_inputs"].get("summary_stage") in ("overview", "detail")
    }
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
        if str(row.id) in failures:
            continue
        source = spec.get("recovered_from_task_id")
        if row.state in ("FAILED", "CANCELLED", "PARTIAL_SUCCESS") or (
            source
            and (source not in failures or manifest.get("external_side_effects") is not False)
        ):
            raise ValueError("整场重算有未通过的请求，保留原稿")
        if row.state != "SUCCESS":
            active.append(row.idempotency_key)
    plan = next_stage(
        job,
        frozen,
        base,
        records,
        settled=set(settled) if outline else set(),
        verified_chapters=outline.chapters if outline else (),
    )
    if outline and plan:
        plan = replace(plan, chapters=outline.navigation)
        if failures and (
            len(failures) != 1
            or plan.draft.external_side_effects
            or plan.draft.semantic_inputs.get("recovered_from_task_id") not in failures
        ):
            raise ValueError("整场无效结果仅可按原单本地补救")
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
        outline = None
        settled: set[str] = set()
        if sid in BASES:
            outline = await verified_outline(db, frozen.coverage, base)
            truncated, invalid = await settled_failures(db, records)
            settled = truncated | invalid
    return _next(frozen, quality_batch, base, records, outline=outline, settled=frozenset(settled))
