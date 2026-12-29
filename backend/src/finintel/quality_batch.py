"""ADR-331 本次五场历史重算。无自动入口，不授予现场任务新的权限。"""

from collections.abc import Sequence
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AgentRun,
    LiveSession,
    PromptTemplate,
    PromptVersion,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.history import visible
from finintel.live_policy import STAGES, authorized_session

if TYPE_CHECKING:
    from finintel.runtime.service import TaskDraft

BATCH_ID = "88ffb254-8fa5-43fa-a7f9-93ad92787362"
LIMIT = Decimal("5.00")
LAST_SESSION = UUID("697109fc-55e0-4ec5-b614-9951675a2ceb")
# 第 18 窗上限核账后的批次累计与用户批准的最终新增上限。
FINAL_LIMIT = min(LIMIT, Decimal("4.63922576") + Decimal("0.360774"))
CONTENT_BY_SESSION = {
    UUID("832deed5-5633-4e7c-8d42-5ab04e4ee6d4"): UUID("908ada3a-84e0-4af9-af02-01dcab17fcd5"),
    UUID("697109fc-55e0-4ec5-b614-9951675a2ceb"): UUID("d511a5f3-e0db-4336-aaa2-c2daea31b8d0"),
    UUID("747c087f-2fcd-453d-a248-8a53de5fe85c"): UUID("b52068dd-7648-4f2e-a3c1-611268a02ffe"),
    UUID("43c0548f-8b9e-49ce-baac-6be31e3c2aa6"): UUID("53273e1c-e5d6-4118-80b7-622d678c4453"),
    UUID("9b49fdcc-5796-4bb4-858b-62bb9747cd83"): UUID("2fce184e-3cd2-41bf-9663-061301bc556d"),
}
SESSION_IDS = frozenset(CONTENT_BY_SESSION)
KINDS = {
    "PT-025": "live_segment.correct",
    "PT-026": "transcript.reading_layout",
    "PT-003": "live.topics",
    "PT-010": "live.summary",
}
# 五场旧账本的单次整场输出最高 20,695，含推理。仍逐次按高峰完整预留。
OUTPUT_CAP = {"PT-025": 1024, "PT-026": 2048, "PT-003": 4096, "PT-010": 24_576}


def _id(value: object) -> UUID:
    if not isinstance(value, str) or str(parsed := UUID(value)) != value:
        raise ValueError("历史重算标识无效")
    return parsed


def validate_batch(batch: dict[str, object]) -> UUID:
    if (
        set(batch) != {"batch_id", "session_id", "prompt_ids", "base_version_id"}
        or batch["batch_id"] != BATCH_ID
    ):
        raise ValueError("历史重算范围不符")
    sid = _id(batch["session_id"])
    if sid not in SESSION_IDS:
        raise ValueError("非批准场次")
    ids = batch["prompt_ids"]
    if not isinstance(ids, list) or len(ids) != 3 or len({_id(i) for i in ids}) != 3:
        raise ValueError("三层提示词版本无效")
    if batch["base_version_id"] is not None:
        _id(batch["base_version_id"])
    return sid


def bind_quality_batch(draft: "TaskDraft", batch: dict[str, object]) -> "TaskDraft":
    validate_batch(batch)
    if draft.kind not in KINDS.values() or not draft.content_id:
        raise ValueError("非本批授权阶段")
    if any(
        m.get("quality_batch", batch) != batch
        for m in (draft.input_manifest, draft.semantic_inputs)
    ):
        raise ValueError("重算基线冲突")
    return replace(
        draft,
        semantic_inputs={**draft.semantic_inputs, "quality_batch": batch},
        input_manifest={**draft.input_manifest, "quality_batch": batch},
    )


async def check_quality_batch(
    db: AsyncSession, batch: dict[str, object], code: str, content_id: UUID
) -> None:
    sid = validate_batch(batch)
    if (
        CONTENT_BY_SESSION[sid] != content_id
        or code not in KINDS
        or await authorized_session(db, content_id, STAGES[KINDS[code]]) != sid
    ):
        raise ValueError("历史重算阶段未授权")
    if not await db.scalar(
        select(LiveSession.id).where(
            LiveSession.id == sid,
            LiveSession.content_id == content_id,
            LiveSession.state == "CLOSED",
            LiveSession.ended_at.is_not(None),
            visible("live", LiveSession.id),
        )
    ):
        raise ValueError("历史场次不可用")
    codes = ("G-001", "F-001", code)
    versions = (
        await db.execute(
            select(PromptTemplate.code, PromptVersion.id)
            .join(PromptVersion, PromptVersion.template_id == PromptTemplate.id)
            .where(
                PromptTemplate.code.in_(codes),
                PromptTemplate.creator_id.is_(None),
                PromptVersion.state == "published",
            )
        )
    ).all()
    current = {k: str(v) for k, v in versions}
    if len(versions) != 3 or [current.get(k) for k in codes] != batch["prompt_ids"]:
        raise ValueError("重算已发布提示词版本变化")


def check_spend(rows: Sequence[tuple[str, Decimal | None, str | None]], amount: Decimal) -> Decimal:
    total = Decimal(0)
    for state, paid, currency in rows:
        if (
            state != "settled"
            or paid is None
            or not paid.is_finite()
            or paid < 0
            or currency != "CNY"
        ):
            raise ValueError("历史重算有在途或未核实费用")
        total += paid
    if not amount.is_finite() or amount < 0 or total + amount > LIMIT:
        raise ValueError("历史重算剩余额度不足")
    return total


async def batch_spend(db: AsyncSession, amount: Decimal = Decimal(0)) -> Decimal:
    rows = (
        await db.execute(
            select(UsageReservation.state, UsageLedger.budget_amount, UsageLedger.budget_currency)
            .select_from(Task)
            .join(TaskAttempt, TaskAttempt.task_id == Task.id)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(
                Task.content_id.in_(CONTENT_BY_SESSION.values()),
                Task.input_manifest["quality_batch"]["batch_id"].astext == BATCH_ID,
                UsageReservation.state != "released",
            )
        )
    ).all()
    return check_spend([(s, p, c) for s, p, c in rows], amount)


async def admit_quality_call(
    db: AsyncSession, run_id: UUID, amount: Decimal, currency: str
) -> None:
    """同一预留事务串行检查。上一笔未决时不得再占用额度。"""
    task, run = (
        await db.execute(
            select(Task, AgentRun)
            .select_from(Task)
            .join(TaskAttempt, TaskAttempt.task_id == Task.id)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .where(AgentRun.id == run_id)
        )
    ).one()
    batch = task.input_manifest.get("quality_batch")
    code = run.agent_kind
    snapshot = run.model_snapshot
    if (
        "quality_correction_retry" in task.input_manifest
        or "quality_layout_retry" in task.input_manifest
    ):
        from finintel.quality_correction_retry import CAPS, KEYS

        if code not in KEYS or KEYS[code] not in task.input_manifest or amount > CAPS[code]:
            raise ValueError("补单超出单笔授权")
    if (
        not isinstance(batch, dict)
        or task.input_manifest["semantic_inputs"].get("quality_batch") != batch
        or KINDS.get(code) != task.kind
        or task.content_id is None
        or currency != "CNY"
        or run.input_manifest.get("prompt_version_ids") != batch.get("prompt_ids")
        or snapshot.get("provider") != "deepseek"
        or snapshot.get("model_id") != "deepseek-flash"
        or type(snapshot.get("max_tokens")) is not int
        or not 0 < snapshot["max_tokens"] <= OUTPUT_CAP[code]
    ):
        raise ValueError("历史重算调用与冻结范围不符")
    await db.execute(select(func.pg_advisory_xact_lock(func.hashtextextended(BATCH_ID, 0))))
    await check_quality_batch(db, batch, code, task.content_id)
    spent = await batch_spend(db, amount)
    if task.content_id == CONTENT_BY_SESSION[LAST_SESSION] and spent + amount > FINAL_LIMIT:
        raise ValueError("最后一场剩余授权不足")


async def batch_open(db: AsyncSession, content_id: UUID) -> bool:
    """有本批任务且未交付最终报告时，普通扫描不能接手或另行付费。"""
    if content_id not in CONTENT_BY_SESSION.values():
        return False
    jobs = select(Task.id).where(
        Task.content_id == content_id,
        Task.input_manifest["quality_batch"]["batch_id"].astext == BATCH_ID,
    )
    final = jobs.where(
        Task.kind == KINDS["PT-010"],
        Task.state == "SUCCESS",
        Task.result_manifest["result_version_ids"][0].astext.is_not(None),
    )
    return bool(await db.scalar(select(jobs.exists() & ~final.exists())))


async def guard_dispatch(db: AsyncSession, draft: "TaskDraft") -> None:
    """已持有场次行锁。排除扫描与建单的竞态，以及已在途的普通任务。"""
    from finintel.runtime.states import TASK_TERMINAL_STATES

    content = draft.content_id
    scope = draft.input_manifest.get("quality_batch")
    if scope is None:
        if draft.kind in KINDS.values() and content and await batch_open(db, content):
            raise ValueError("本场正在定向重算")
        return
    code = next((k for k, v in KINDS.items() if v == draft.kind), None)
    if (
        not code
        or not content
        or not isinstance(scope, dict)
        or scope != draft.semantic_inputs.get("quality_batch")
    ):
        raise ValueError("定向重算身份不符")
    await check_quality_batch(db, scope, code, content)
    if await db.scalar(
        select(Task.id)
        .where(
            Task.content_id == content,
            Task.kind.in_(KINDS.values()),
            Task.state.not_in(TASK_TERMINAL_STATES),
        )
        .limit(1)
    ):
        raise ValueError("本场存在未结束的任务")
