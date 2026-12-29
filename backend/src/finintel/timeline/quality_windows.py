"""限定重算的 PT-003 逐窗检查点。旧时间轴持续可读，最后一窗一次性封闭发布。"""

from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import RecordingRun, Task
from finintel.quality_batch import BATCH_ID, bind_quality_batch, check_quality_batch
from finintel.runtime.service import TaskDraft

from .analysis import AnalysisHandler, Plan
from .coverage import Coverage
from .delta import Batch
from .final_store import REBUILD_NOTE, current_timeline
from .live_window import WindowCandidate, select_live_window, unused_window_candidates
from .persistence import publish
from .quality_recheck import SOURCE, reviewable
from .quality_refs import EXCERPT, FORMAT, REPLACEMENT, next_window, paired, rejected
from .recovery import topic_digest, topic_window_hash
from .revision import read_inputs
from .transcript_final import ready_coverage


def partition(coverage: Coverage) -> list[tuple[UUID, ...]]:
    # 整场 Coverage 已校验单分部，静音和缺口按实际时间判定是否允许桥接。
    rows = [
        WindowCandidate(line.anchor_id, 1, i, line.start_ms, line.end_ms)
        for i, line in enumerate(coverage.lines)
    ]
    if not rows or len({r.id for r in rows}) != len(rows):
        raise ValueError("原文引用为空或重复")
    # 与正式直播选窗一样标记连续性，由选窗器判断短间隔，保留原始缺口。
    rows = unused_window_candidates(rows, set())
    result = []
    while rows:
        selected = select_live_window(rows, closing=True)
        if not selected:
            raise ValueError("无法按连续时间选择主题窗口")
        ids, _ = selected
        result.append(ids)
        rows = rows[len(ids) :]
    return result


def closed_entry(delta: dict[str, Any], ids: tuple[UUID, ...], base: str) -> dict[str, Any]:
    ops = delta.get("operations", [])
    if delta.get("base_version_ref") != base or len(ops) != 1 or ops[0]["op"] != "APPEND":
        raise ValueError("重算只接受同基线单主题新增")
    entry = ops[0]["entry"]
    if entry["anchor_refs"] != list(map(str, ids)):
        raise ValueError("主题引用不完整或顺序不同")
    return {**entry, "state": "closed"}


def checkpoints(rows: list[Task]) -> tuple[list[Task], Task | None]:
    """同页只允许一份成功记录，误拒原单与复核凭据必须严格配对。"""
    completed: list[Task] = []
    failed: Task | None = None
    for task in rows:
        spec = task.input_manifest["semantic_inputs"]
        if spec["page"] != len(completed):
            raise ValueError("重算窗口顺序错误")
        if REPLACEMENT in spec or EXCERPT in spec:
            if not failed or not paired(failed, task):
                raise ValueError("补生成或摘录与原单不一致")
            failed = None
        if not failed and (rejected(task) or (FORMAT not in spec and reviewable(task))):
            failed = task
            continue
        result = task.result_manifest
        if task.state != "SUCCESS" or not result.get("run_id"):
            raise ValueError("重算窗口未完成")
        if failed:
            receipt = result.get("revalidation", {})
            if (
                spec.get(SOURCE) != str(failed.id)
                or task.input_manifest["external_side_effects"] is not False
                or {k: v for k, v in spec.items() if k != SOURCE}
                != failed.input_manifest["semantic_inputs"]
                or receipt.get("source") != str(failed.id)
                or receipt.get("run") != result["run_id"]
                or not receipt.get("response_sha256")
            ):
                raise ValueError("重算复核与原单不一致")
            failed = None
        elif SOURCE in spec or "revalidation" in result:
            raise ValueError("复核缺少原任务")
        completed.append(task)
    return completed, failed


async def _completed(
    db: AsyncSession, content: UUID, exclude: UUID | None
) -> tuple[list[Task], Task | None]:
    q = select(Task).where(
        Task.kind == "live.topics",
        Task.content_id == content,
        Task.input_manifest["quality_batch"]["batch_id"].astext == BATCH_ID,
    )
    if exclude:
        q = q.where(Task.id != exclude)
    rows = list(
        await db.scalars(
            q.order_by(Task.input_manifest["semantic_inputs"]["page"].as_integer(), Task.created_at)
        )
    )
    return checkpoints(rows)


async def plan_window(
    db: AsyncSession, handler: AnalysisHandler, session: UUID, *, exclude: UUID | None = None
) -> Plan | None:
    content = await handler.allowed(db, session, True)
    if not content or handler.pilot.session_id != "account":
        raise ValueError("未授权本场时间轴")
    head = await current_timeline(db, content)
    if not head or head.origin == "human" or head.schema_version != "timeline-live-v1":
        raise ValueError("本批只重算已有机器时间轴")
    snap = await handler.stack.prompts.published_snapshot("PT-003")
    versions = [str(v.id) for v in snap.versions]
    base = str(head.id)
    batch: dict[str, object] = {
        "batch_id": BATCH_ID,
        "session_id": str(session),
        "prompt_ids": versions,
        "base_version_id": base,
    }
    await check_quality_batch(db, batch, "PT-003", content)
    prior, failed = await _completed(db, content, exclude)
    page = len(prior)
    coverage = await ready_coverage(db, session, wait_layout=True)
    groups = partition(coverage)
    digest = canonical_sha256(coverage.model_dump(mode="json"))
    if prior and prior[-1].result_manifest.get("result_version_ids"):
        if (
            failed is not None
            or prior[-1].result_manifest["result_version_ids"] != [base]
            or page != len(groups)
            or prior[-1].input_manifest["quality_batch"]["prompt_ids"] != versions
            or prior[-1].input_manifest["semantic_inputs"]["coverage_hash"] != digest
        ):
            raise ValueError("已完成时间轴或逐字稿有新修改")
        return None
    if page >= len(groups) or any(
        t.input_manifest["quality_batch"] != batch
        or t.input_manifest["semantic_inputs"]["coverage_hash"] != digest
        for t in prior
    ):
        raise ValueError("重算窗口的场次、输入或基线有变化")
    fence = await db.scalar(
        select(RecordingRun.fence)
        .where(RecordingRun.session_id == session)
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
    )
    if not fence:
        raise ValueError("缺少录制代次")
    ids = groups[page]
    inputs = await read_inputs(db, content, set(ids))
    window = Batch(
        session_id=session,
        fence=fence,
        anchor_ids=ids,
        corrected=inputs.corrected,
        entity_hash=inputs.entity_hash,
        delta={"base_version_ref": base},
    )
    draft = TaskDraft(
        kind="live.topics",
        handler="live.analysis",
        queue="realtime_analysis",
        workflow_key="live_timeline",
        workflow_version="1",
        scope_key=str(session),
        node_id="PT-003",
        content_id=content,
        semantic_inputs={
            "code": "PT-003",
            "session_id": str(session),
            "digest": topic_digest(window, versions),
            "page": page,
            "base": base,
            "coverage_hash": digest,
            "pages": len(groups),
        },
        input_manifest={"topic_window_hash": topic_window_hash(window)},
        config_signature="live-analysis-v3",
        external_side_effects=True,
    )
    bound = bind_quality_batch(draft, batch)
    return Plan(await next_window(db, bound, ids, failed), snap, content, batch=window)


async def save_window(
    db: AsyncSession, handler: AnalysisHandler, task: Task, window: Batch, run: UUID
) -> dict[str, object]:
    current = await plan_window(db, handler, window.session_id, exclude=task.id)
    if (
        not current
        or not current.batch
        or current.draft.idempotency_key() != task.idempotency_key
        or current.draft.semantic_inputs != task.input_manifest["semantic_inputs"]
    ):
        raise ValueError("时间轴窗口输入已变化")
    spec = task.input_manifest["semantic_inputs"]
    content = current.content
    base = spec["base"]
    entry = closed_entry(window.delta, current.batch.anchor_ids, base)
    result: dict[str, object] = {"run_id": str(run), "entry": entry}
    if EXCERPT in spec:
        result.update(timeline_warning="QUALITY_WINDOW_EXCERPT", excerpt_source_task=spec[EXCERPT])
    if spec["page"] + 1 != spec["pages"]:
        return result
    # 仅最后一页锁定完整引用和版本，调用供应商时没有数据库锁。
    coverage = await ready_coverage(db, window.session_id, lock=True, wait_layout=True)
    if canonical_sha256(coverage.model_dump(mode="json")) != spec["coverage_hash"]:
        raise ValueError("发布前逐字稿已变化")
    prior, _ = await _completed(db, content, task.id)
    entries = [t.result_manifest["entry"] for t in prior] + [entry]
    ids = tuple(line.anchor_id for line in coverage.lines)
    if [ref for item in entries for ref in item["anchor_refs"]] != list(map(str, ids)):
        raise ValueError("重算未完整覆盖逐字稿")
    inputs = await read_inputs(db, content, set(ids))
    rebuilt = Batch(
        session_id=window.session_id,
        fence=window.fence,
        anchor_ids=ids,
        corrected=inputs.corrected,
        entity_hash=inputs.entity_hash,
        delta={
            "base_version_ref": base,
            "operations": [
                {"op": "APPEND", "local_key": str(i), "entry": e} for i, e in enumerate(entries)
            ],
            "continuity_notes": [
                REBUILD_NOTE,
                "按已发布 PT-003 逐窗重算",
                *[
                    f"第{i}窗原文摘录"
                    for i, r in enumerate([t.result_manifest for t in prior] + [result], 1)
                    if r.get("timeline_warning") == "QUALITY_WINDOW_EXCERPT"
                ],
            ],
        },
    )
    version = await publish(
        db, rebuilt, content, agent_run_id=run, simulated=False, final_rebuild=True
    )
    return {
        **result,
        "result_version_ids": [str(version)],
        "source_runs": [t.result_manifest["run_id"] for t in prior] + [str(run)],
    }
