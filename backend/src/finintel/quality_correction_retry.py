"""ADR-331。只接续 27 日午场已人工核账的校对终态，每条独立批准一笔。"""

from dataclasses import dataclass, replace
from decimal import Decimal
from uuid import UUID, uuid5

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import AgentRun, AuditLog, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.quality_batch import BATCH_ID, CONTENT_BY_SESSION, KINDS, check_quality_batch
from finintel.runtime.service import TaskDraft

SESSION = UUID("697109fc-55e0-4ec5-b614-9951675a2ceb")
KEY = "quality_correction_retry"
OPERATION = "live.quality_correction_retry_approved"
CAP = Decimal("0.025")
LATER_LIMIT = 2


@dataclass(frozen=True)
class Permit:
    source: UUID
    reservation: UUID
    ledger: UUID
    amount: Decimal

    @property
    def target(self) -> UUID:
        return uuid5(self.ledger, "PT-025-once")

    def proof(self) -> dict[str, object]:
        return {
            "source": str(self.source),
            "ledger_id": str(self.ledger),
            "reservation_id": str(self.reservation),
            "max_calls": 1,
        }


FIRST = Permit(
    UUID("72b1b929-6917-4aae-8a3f-ebb1ad1e1c94"),
    UUID("dbf57f18-417c-4ce6-96d2-c885ed4628b3"),
    UUID("09894c59-d0ed-48f6-b6ed-a99387f788ee"),
    Decimal("0.02292800"),
)
SECOND = Permit(
    UUID("29ca08be-a8a6-47ef-bd6a-285e4e208d9f"),
    UUID("bb30ae76-831a-44ad-abaf-1aad5513d300"),
    UUID("4c3060d8-c5f6-4ba0-9408-7701c14081e3"),
    Decimal("0.02291000"),
)
# 两笔明确指定了原片段，后续只认第二笔之后按原始顺序最先出错的两条。
FROZEN = {
    FIRST.source: (
        "144ab05c-fb24-44bb-b9db-0396ce1a226a",
        "7f1dbf22-56c3-4875-b115-9834500b5914",
        "58b898aa-e2c4-427f-ab66-d021b6b6026b",
    ),
    SECOND.source: (
        "51cc0955-bc37-4cb9-acc0-c459c8a17049",
        "f085677e-9a87-4cc6-a142-93dac54a1a41",
        "a065caad-4758-4c75-8e70-58ff8c37a37c",
    ),
}


def check_source(source: Task, permit: Permit) -> None:
    m = source.input_manifest
    spec = m["semantic_inputs"]
    failure = source.result_manifest.get("failure", {})
    ids = (m.get("scope_key"), spec.get("raw_version_id"), spec.get("base_version_id"))
    if (
        source.id != permit.source
        or source.kind != KINDS["PT-025"]
        or source.state != "FAILED"
        or source.content_id != CONTENT_BY_SESSION[SESSION]
        or (source.id in FROZEN and ids != FROZEN[source.id])
        or ids[0] != spec.get("segment_id")
        or not all(ids)
        or m.get("external_side_effects") is not True
        or m.get("runtime_queue") != "realtime_analysis"
        or KEY in m
        or spec.get("session_id") != str(SESSION)
        or spec.get("quality_batch") != m["quality_batch"]
        or m["quality_batch"]["batch_id"] != BATCH_ID
        or failure.get("code") != "CORRECTION_FAILED"
        or failure.get("reason") not in ("CORRECTION_HTTP_UNKNOWN", "AGENT_DEADLINE")
        or failure.get("side_effect_state") != "unknown"
        or (permit.source in FROZEN and permit not in (FIRST, SECOND))
        or not Decimal(0) < permit.amount <= CAP
    ):
        raise ValueError("不属于批准的单条校对失败或对账范围")


async def later_sources(db: AsyncSession) -> tuple[UUID, ...]:
    after = select(Task.created_at).where(Task.id == SECOND.source).scalar_subquery()
    return tuple(
        await db.scalars(
            select(Task.id)
            .where(
                Task.content_id == CONTENT_BY_SESSION[SESSION],
                Task.kind == KINDS["PT-025"],
                Task.input_manifest["quality_batch"]["batch_id"].astext == BATCH_ID,
                Task.state == "FAILED",
                Task.input_manifest[KEY].is_(None),
                Task.created_at > after,
            )
            .order_by(Task.created_at, Task.id)
            .limit(LATER_LIMIT)
        )
    )


async def checked_source(db: AsyncSession, source_id: UUID) -> tuple[Task, Permit]:
    if source_id not in FROZEN and source_id not in await later_sources(db):
        raise ValueError("后续校对不在两笔授权内")
    source = await db.get(Task, source_id)
    if not source:
        raise ValueError("校对原任务不存在")
    rows = (
        await db.execute(
            select(
                AgentRun.state,
                AgentRun.agent_kind,
                UsageReservation.id,
                UsageReservation.state,
                UsageReservation.estimated_amount,
                UsageLedger.id,
                UsageLedger.quality,
                UsageLedger.budget_amount,
                UsageLedger.budget_currency,
                UsageLedger.usage,
            )
            .select_from(TaskAttempt)
            .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
            .outerjoin(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(TaskAttempt.task_id == source_id)
        )
    ).all()
    if len(rows) != 1:
        raise ValueError("校对单笔对账凭据不符")
    state, code, reservation, status, estimate, ledger, quality, amount, currency, usage = rows[0]
    if (
        state != "UNKNOWN_EXTERNAL"
        or code != "PT-025"
        or status != "settled"
        or not reservation
        or not ledger
        or quality != "reconciled"
        or estimate != amount
        or currency != "CNY"
        or not usage
        or usage.get("manual_reconciliation") is not True
        or usage.get("real_supplier_spend") is not True
        or usage.get("simulated") is not False
    ):
        raise ValueError("校对单笔对账凭据不符")
    permit = Permit(source_id, reservation, ledger, amount)
    check_source(source, permit)
    await check_quality_batch(
        db, source.input_manifest["quality_batch"], "PT-025", CONTENT_BY_SESSION[SESSION]
    )
    if not await db.scalar(
        select(AuditLog.id).where(
            AuditLog.actor == "operator",
            AuditLog.operation == "live.unknown_reconciled",
            AuditLog.object_id == source_id,
            AuditLog.changes.contains(
                {
                    "ledger_id": str(ledger),
                    "reservation_id": str(reservation),
                    "amount": str(amount),
                    "basis": "reserved_upper_bound",
                }
            ),
        )
    ):
        raise ValueError("校对缺少上限核账审计")
    return source, permit


def replacement(source: Task, permit: Permit, draft: TaskDraft) -> TaskDraft:
    check_source(source, permit)
    if (
        draft.kind != source.kind
        or draft.content_id != source.content_id
        or draft.idempotency_key() != source.idempotency_key
        or draft.rerun_generation != 0
        or any(source.input_manifest.get(k) != v for k, v in draft.manifest().items())
    ):
        raise ValueError("补校对与原稿、授权或任务配置不一致")
    return replace(
        draft,
        task_id=permit.target,
        rerun_generation=1,
        input_manifest={**draft.input_manifest, KEY: permit.proof()},
    )


def source_of(proof: object) -> UUID:
    if not isinstance(proof, dict) or proof.get("max_calls") != 1:
        raise ValueError("补校对缺少一次性来源")
    return UUID(str(proof.get("source")))


async def record_approval(db: AsyncSession, draft: TaskDraft) -> None:
    """与创建补单同一事务提交。固定账本派生任务 ID，相同凭据不能创建第二单。"""
    source, permit = await checked_source(db, source_of(draft.input_manifest.get(KEY)))
    original = replace(
        draft,
        task_id=None,
        rerun_generation=0,
        input_manifest={k: v for k, v in draft.input_manifest.items() if k != KEY},
    )
    if (
        draft != replacement(source, permit, original)
        or await db.get(Task, permit.target) is not None
    ):
        raise ValueError("校对许可已使用或不适用于本单")
    db.add(
        AuditLog(
            actor="operator",
            operation=OPERATION,
            object_id=permit.target,
            changes={
                **permit.proof(),
                "amount": str(permit.amount),
                "evidence": (
                    "用户批准 27 日午场第 1230 条及之后最多两笔同类超时，"
                    "每条补一次，每笔至多 0.025 元，重算仍限 5 元"
                ),
            },
        )
    )


def matches(source: Task, permit: Permit, task: Task) -> bool:
    return (
        task.id == permit.target
        and task.kind == source.kind
        and task.content_id == source.content_id
        and task.input_manifest == {**source.input_manifest, KEY: permit.proof()}
    )


async def check_replacement(db: AsyncSession, task: Task, attempt_no: int) -> None:
    source, permit = await checked_source(db, source_of(task.input_manifest.get(KEY)))
    if (
        attempt_no != 1
        or not matches(source, permit, task)
        or not await db.scalar(
            select(AuditLog.id).where(
                AuditLog.actor == "operator",
                AuditLog.operation == OPERATION,
                AuditLog.object_id == permit.target,
                AuditLog.changes.contains(permit.proof()),
            )
        )
    ):
        raise ValueError("补校对缺少唯一的单次批准或冻结路由变化")
