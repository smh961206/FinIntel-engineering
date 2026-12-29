"""ADR-331 五场实际时间轴的短引用和有界接续。只接受完整且有序的本窗引用。"""

from dataclasses import replace
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentRequest, PromptEnvelope
from finintel.db.models import AgentRun, AuditLog, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.quality_batch import BATCH_ID, CONTENT_BY_SESSION, LAST_SESSION, validate_batch
from finintel.runtime.service import TaskDraft

from .final_store import FINAL_EXCERPT_HEADING
from .quality_recheck import SOURCE, recheck_draft

FORMAT = "quality_refs"
REPLACEMENT = "replacement_of"
EXCERPT = "window_excerpt_of"
SHORT = "sequence-v1"
ALTERNATE = "padded-v1"
# 切换前已核实漏引的单个旧长编号窗口，其余旧单仅走既有原答复核。
LEGACY_MISSING_REFS = UUID("4132b023-5001-4592-8ff3-30b8674f52a7")


def labels(style: object, n: int) -> list[str]:
    if style not in (SHORT, ALTERNATE) or not 1 <= n <= 50:
        raise ValueError("短引用格式或数量无效")
    return [f"s{i}" if style == SHORT else f"a{i:02d}" for i in range(1, n + 1)]


def short_envelope(env: PromptEnvelope, ids: tuple[UUID, ...], style: object) -> PromptEnvelope:
    rows = env.payload["new_segments"]
    original = list(map(str, ids))
    if (
        env.task_code != "PT-003"
        or len(set(ids)) != len(ids)
        or [a.ref for a in env.anchors] != original
        or [s["anchor_refs"] for s in rows] != [[i] for i in original]
    ):
        raise ValueError("原始时间轴引用不一致")
    keys = labels(style, len(ids))
    anchors = tuple(
        a.model_copy(update={"ref": key}) for key, a in zip(keys, env.anchors, strict=True)
    )
    short = [{**s, "anchor_refs": [key]} for key, s in zip(keys, rows, strict=True)]
    return env.model_copy(
        update={"anchors": anchors, "payload": {**env.payload, "new_segments": short}}
    )


def compact_request(req: AgentRequest, ids: tuple[UUID, ...], draft: TaskDraft) -> AgentRequest:
    spec = draft.semantic_inputs
    if FORMAT not in spec:
        return req
    scope = draft.input_manifest["quality_batch"]
    if (
        not isinstance(scope, dict)
        or CONTENT_BY_SESSION[validate_batch(scope)] != draft.content_id
        or scope != spec["quality_batch"]
        or draft.input_manifest["window_anchor_ids"] != list(map(str, ids))
        or (REPLACEMENT in spec) != (spec[FORMAT] == ALTERNATE)
    ):
        raise ValueError("短引用窗口未冻结")
    env = short_envelope(req.envelope, ids, spec[FORMAT])
    limits = req.limits
    if REPLACEMENT in spec:
        # 补生成只有一次模型请求，无后续修复轮。
        limits = limits.model_copy(update={"max_rounds": 1})
    return req.model_copy(update={"envelope": env, "limits": limits})


def restore_refs(output: dict[str, Any], ids: tuple[UUID, ...], style: object) -> dict[str, Any]:
    ops = output["operations"]
    if (
        len(ops) != 1
        or ops[0]["op"] != "APPEND"
        or ops[0]["entry"]["anchor_refs"] != labels(style, len(ids))
    ):
        raise ValueError("短引用遗漏、越界、重复或顺序变化")
    entry = {**ops[0]["entry"], "anchor_refs": list(map(str, ids))}
    return {**output, "operations": [{**ops[0], "entry": entry}]}


def unanswered(task: Task) -> bool:
    """只判定同场允许核账的范围。派发摘录还须逐笔通过 settled_failure。"""
    m = task.input_manifest
    spec = m["semantic_inputs"]
    page = spec.get("page")
    batch = m.get("quality_batch", {})
    failure = task.result_manifest.get("failure", {})
    return (
        task.kind == "live.topics"
        and task.content_id == CONTENT_BY_SESSION[LAST_SESSION]
        and batch.get("batch_id") == BATCH_ID
        and batch.get("session_id") == str(LAST_SESSION)
        and batch == spec.get("quality_batch")
        and spec.get("session_id") == str(LAST_SESSION)
        and type(page) is int
        and 17 <= page < 38
        and spec.get("pages") == 38
        and (page > 17 or task.id == UUID("5ae29b3b-8aec-4ac0-a18c-e243715fbf5e"))
        and failure.get("side_effect_state") == "unknown"
    )


def rejected(task: Task) -> bool:
    meta = task.input_manifest["semantic_inputs"]
    failure = task.result_manifest.get("failure", {})
    return (
        task.state == "FAILED"
        and task.control_reason == "ANALYSIS_FAILED"
        and task.input_manifest.get("external_side_effects") is True
        and meta.get(FORMAT) in (SHORT, ALTERNATE)
        and not any(k in meta for k in (SOURCE, EXCERPT))
        and (
            unanswered(task)
            or (
                failure.get("reason")
                in ("MODEL_JSON", "MODEL_SCHEMA", "MODEL_SEMANTIC", "MODEL_TRUNCATED")
                and failure.get("side_effect_state") == "confirmed"
            )
        )
        and not task.result_manifest.get("result_version_ids")
    )


def step_spec(prior: Task, spec: dict[str, Any], source_run: UUID) -> dict[str, Any]:
    if REPLACEMENT in prior.input_manifest["semantic_inputs"] or unanswered(prior):
        return {**spec, EXCERPT: str(prior.id), "excerpt_source_run": str(source_run)}
    return {**spec, FORMAT: ALTERNATE, REPLACEMENT: str(prior.id)}


def paired(prior: Task, task: Task) -> bool:
    prev = prior.input_manifest["semantic_inputs"]
    spec = task.input_manifest["semantic_inputs"]
    base = {k: v for k, v in prev.items() if k not in (FORMAT, REPLACEMENT)}
    if REPLACEMENT in prev or unanswered(prior):
        source = task.result_manifest.get("run_id")
        return bool(
            source
            and task.input_manifest["external_side_effects"] is False
            and task.result_manifest.get("timeline_warning") == "QUALITY_WINDOW_EXCERPT"
            and spec == step_spec(prior, base, UUID(source))
        )
    return (prior.id == LEGACY_MISSING_REFS or prev.get(FORMAT) == SHORT) and (
        task.input_manifest["external_side_effects"] is True
        and spec == step_spec(prior, base, prior.id)
    )


async def settled_failure(db: AsyncSession, source: Task) -> UUID:
    rows = (
        await db.execute(
            select(AgentRun, UsageReservation, UsageLedger)
            .select_from(TaskAttempt)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .outerjoin(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(TaskAttempt.task_id == source.id)
            .order_by(UsageReservation.request_key)
        )
    ).all()
    repeat = REPLACEMENT in source.input_manifest["semantic_inputs"]
    if not rows or len(rows) > (1 if repeat else 2):
        raise ValueError("失败窗口调用次数不符")
    key = rows[0][0].id
    lost = unanswered(source)
    for i, (run, res, bill) in enumerate(rows, 1):
        missing = lost and i == len(rows)
        if (
            run.id != key
            or run.state != ("UNKNOWN_EXTERNAL" if lost else "FAILED")
            or run.agent_kind != "PT-003"
            or run.model_snapshot.get("provider") != "deepseek"
            or run.model_snapshot.get("model_id") != "deepseek-flash"
            or run.input_manifest.get("prompt_version_ids")
            != source.input_manifest["quality_batch"]["prompt_ids"]
            or not res
            or res.state != "settled"
            or res.request_key != f"{key}:chat:{i}"
            or not bill
            or bill.quality != ("reconciled" if missing else "reported")
            or bill.budget_currency != "CNY"
            or bill.budget_amount < 0
            or bill.usage.get("real_supplier_spend") is not True
            or bill.usage.get("simulated") is not False
        ):
            raise ValueError("原失败单缺少已结账的真实模型凭据")
        if missing and (
            bill.usage.get("manual_reconciliation") is not True
            or bill.budget_amount != res.estimated_amount
            or not await db.scalar(
                select(AuditLog.id).where(
                    AuditLog.actor == "operator",
                    AuditLog.operation == "live.unknown_reconciled",
                    AuditLog.object_id == source.id,
                    AuditLog.changes.contains(
                        {
                            "ledger_id": str(bill.id),
                            "reservation_id": str(res.id),
                            "amount": str(bill.budget_amount),
                            "basis": "reserved_upper_bound",
                        }
                    ),
                )
            )
        ):
            raise ValueError("时间轴未回执请求缺少上限核账审计")
    return key


async def next_window(
    db: AsyncSession, draft: TaskDraft, ids: tuple[UUID, ...], failed: Task | None
) -> TaskDraft:
    spec = draft.semantic_inputs
    mapping = list(map(str, ids))
    if not failed:
        following = {**spec, FORMAT: SHORT}
    else:
        old = failed.input_manifest
        prev = old["semantic_inputs"]
        if failed.id != LEGACY_MISSING_REFS and FORMAT not in prev:
            return recheck_draft(draft, failed)
        previous = replace(draft, semantic_inputs=prev)
        if (
            (failed.id != LEGACY_MISSING_REFS and not rejected(failed))
            or previous.idempotency_key() != failed.idempotency_key
            or failed.content_id != draft.content_id
            or failed.kind != draft.kind
            or any(old.get(k) != v for k, v in previous.manifest().items())
            or {k: v for k, v in prev.items() if k not in (FORMAT, REPLACEMENT)} != spec
            or (FORMAT in prev and old["window_anchor_ids"] != mapping)
        ):
            raise ValueError("时间轴补生成基线变化")
        following = step_spec(failed, spec, await settled_failure(db, failed))
    return replace(
        draft,
        semantic_inputs=following,
        external_side_effects=EXCERPT not in following,
        input_manifest={**draft.input_manifest, "window_anchor_ids": mapping},
    )


def window_excerpt(request: AgentRequest, ids: tuple[UUID, ...]) -> dict[str, Any]:
    anchors = request.envelope.anchors
    if [a.ref for a in anchors] != list(map(str, ids)) or not anchors:
        raise ValueError("逐字稿摘录引用错误")
    text = "\n".join(a.text for a in anchors)
    if not text.strip():
        raise ValueError("原文为空")
    entry = {
        "heading": FINAL_EXCERPT_HEADING,
        "summary": text[:4000],
        "state": "closed",
        "anchor_refs": list(map(str, ids)),
    }
    return {
        "base_version_ref": request.base_version_ref,
        "operations": [{"op": "APPEND", "local_key": "0", "entry": entry}],
        "continuity_notes": ["QUALITY_WINDOW_EXCERPT"],
    }
