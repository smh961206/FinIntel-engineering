"""ADR-331。只接续 27 日午场已人工核账的校对或分段终态，每条独立批准一笔。"""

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
KEYS = {"PT-025": KEY, "PT-026": "quality_layout_retry"}
OPS = {"PT-025": OPERATION, "PT-026": "live.quality_layout_retry_approved"}
CAPS = {"PT-025": CAP, "PT-026": Decimal("0.04")}
PROMPTS = {KINDS[code]: code for code in KEYS}


@dataclass(frozen=True)
class Permit:
    source: UUID
    reservation: UUID
    ledger: UUID
    amount: Decimal
    code: str = "PT-025"

    @property
    def target(self) -> UUID:
        return uuid5(self.ledger, f"{self.code}-once")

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
LAYOUT = Permit(
    UUID("89a475fa-a03f-4c25-ae21-fbda55bac4fc"),
    UUID("a32a1415-ff6b-45a7-afd5-d1705b435bdf"),
    UUID("7d3b7aff-cf33-4076-9272-b6f25cd96b2b"),
    Decimal("0.03205800"),
    "PT-026",
)
LAYOUT_101 = Permit(
    UUID("e40101d8-f1c1-4396-8f7b-f4e041b19330"),
    UUID("2d8f63e3-0ea7-4a15-957c-d7882fe385a1"),
    UUID("ac80ab0a-78e7-439a-95eb-7bcb2f429a17"),
    Decimal("0.03228400"),
    "PT-026",
)
LAYOUT_203 = Permit(
    UUID("affb59d9-bec3-45fd-bb6b-6d4e64d77aca"),
    UUID("f825bd91-bab8-4f26-8a2e-fbabcf3f719b"),
    UUID("5db94827-1a32-4265-ba71-74d41dd04d0d"),
    Decimal("0.03184400"),
    "PT-026",
)
LAYOUT_237 = Permit(
    UUID("7e70fce4-45b6-4ac4-8faf-115e60ded212"),
    UUID("13320574-0194-428f-a167-9535998a5e53"),
    UUID("39af83be-7d58-4b79-9853-faec58d5919f"),
    Decimal("0.03298800"),
    "PT-026",
)
LAYOUT_WINDOWS = {
    LAYOUT.source: 53,
    LAYOUT_101.source: 107,
    LAYOUT_203.source: 209,
    LAYOUT_237.source: 243,
}
LAYOUT_FROZEN = {
    LAYOUT_101.source: (
        "061037ca-807a-5827-a55e-e4f042ff5269",
        "ff93f3df573efe35e5de0173d726099361143646517d7349bf42d83236895ac5",
        "8d35f6a3-1e44-4ad3-92bf-150f91fdbd03",
    ),
    LAYOUT_203.source: (
        "a9f09a14-6beb-5684-8233-a50f33a046c2",
        "9c55f7b33a541e2f701eb64e56a52bab0dba6a0298c0472c52b763627d5cd661",
        "184d6f19-fe62-4f1e-afc2-7794e93ff7de",
    ),
    LAYOUT_237.source: (
        "3da93905-d38a-5951-99c4-abddd9fc58c0",
        "b4fa3c05e766b1dfb6db84e348e8ef069f717c7dbf929cba74e9a514f6257e45",
        "990f3eb8-fc7d-4a3f-b902-917911501144",
    ),
    LAYOUT.source: (
        "2f3075a2-73e9-514a-ba25-e217467d2123",
        "4e0187cba71e2947f772539eaa353417e964ef1197b1718ebba6ef64243905eb",
        "e43f3273-0a21-4fb4-8a4d-e9edb88d516a",
    ),
}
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


FIXED = {"PT-025": FROZEN, "PT-026": LAYOUT_FROZEN}


def check_source(source: Task, permit: Permit) -> None:
    m = source.input_manifest
    spec = m["semantic_inputs"]
    failure = source.result_manifest.get("failure", {})
    code = permit.code
    batch = m["quality_batch"]
    reasons = {"CORRECTION_HTTP_UNKNOWN", "AGENT_DEADLINE"}
    if code == "PT-026":
        ids = (m.get("scope_key"), spec.get("digest"), batch.get("base_version_id"))
        expected = "READING_LAYOUT_FAILED"
        reasons.update(
            {"CHAT_PROTOCOL_ERROR", "CHAT_NETWORK_ERROR", "CHAT_READ_TIMEOUT", "CHAT_WRITE_TIMEOUT"}
        )
        valid = (
            spec.get("content_id") == str(CONTENT_BY_SESSION[SESSION])
            and batch.get("session_id") == str(SESSION)
            and (
                source.id not in LAYOUT_WINDOWS
                or (spec.get("part_no"), spec.get("window")) == (1, LAYOUT_WINDOWS[source.id])
            )
        )
    elif code == "PT-025":
        ids = (m.get("scope_key"), spec.get("raw_version_id"), spec.get("base_version_id"))
        expected = "CORRECTION_FAILED"
        valid = ids[0] == spec.get("segment_id") and spec.get("session_id") == str(SESSION)
    else:
        raise ValueError("不属于批准的补单阶段")
    if (
        source.id != permit.source
        or source.kind != KINDS[code]
        or source.state != "FAILED"
        or source.content_id != CONTENT_BY_SESSION[SESSION]
        or (source.id in FIXED[code] and ids != FIXED[code][source.id])
        or not valid
        or not all(ids)
        or m.get("external_side_effects") is not True
        or m.get("runtime_queue") != "realtime_analysis"
        or any(key in m for key in KEYS.values())
        or spec.get("quality_batch") != m["quality_batch"]
        or m["quality_batch"]["batch_id"] != BATCH_ID
        or failure.get("code") != expected
        or failure.get("reason") not in reasons
        or failure.get("side_effect_state") != "unknown"
        or (
            permit.source in FIXED[code]
            and permit not in (FIRST, SECOND, LAYOUT, LAYOUT_101, LAYOUT_203, LAYOUT_237)
        )
        or not Decimal(0) < permit.amount <= CAPS[code]
    ):
        raise ValueError("不属于批准的单笔原任务失败或对账范围")


async def later_sources(db: AsyncSession, code: str = "PT-025") -> tuple[UUID, ...]:
    first = LAYOUT_237 if code == "PT-026" else SECOND
    after = select(Task.created_at).where(Task.id == first.source).scalar_subquery()
    return tuple(
        await db.scalars(
            select(Task.id)
            .where(
                Task.content_id == CONTENT_BY_SESSION[SESSION],
                Task.kind == KINDS[code],
                Task.input_manifest["quality_batch"]["batch_id"].astext == BATCH_ID,
                Task.state == "FAILED",
                Task.input_manifest[KEYS[code]].is_(None),
                Task.created_at > after,
            )
            .order_by(Task.created_at, Task.id)
            .limit(LATER_LIMIT)
        )
    )


async def checked_source(
    db: AsyncSession, source_id: UUID, prompt: str = "PT-025"
) -> tuple[Task, Permit]:
    if source_id not in FIXED[prompt] and source_id not in await later_sources(db, prompt):
        raise ValueError("后续任务不在两笔授权内")
    source = await db.get(Task, source_id)
    if not source:
        raise ValueError("原任务不存在")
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
        raise ValueError("单笔对账凭据不符")
    state, code, reservation, status, estimate, ledger, quality, amount, currency, usage = rows[0]
    if (
        state != "UNKNOWN_EXTERNAL"
        or code != prompt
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
        raise ValueError("单笔对账凭据不符")
    permit = Permit(source_id, reservation, ledger, amount, prompt)
    check_source(source, permit)
    await check_quality_batch(
        db, source.input_manifest["quality_batch"], prompt, CONTENT_BY_SESSION[SESSION]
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
        raise ValueError("原任务缺少上限核账审计")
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
        raise ValueError("补单与原稿、授权或任务配置不一致")
    return replace(
        draft,
        task_id=permit.target,
        rerun_generation=1,
        input_manifest={**draft.input_manifest, KEYS[permit.code]: permit.proof()},
    )


def source_of(proof: object) -> UUID:
    if not isinstance(proof, dict) or proof.get("max_calls") != 1:
        raise ValueError("补单缺少一次性来源")
    return UUID(str(proof.get("source")))


async def record_approval(db: AsyncSession, draft: TaskDraft) -> None:
    """与创建补单同一事务提交。固定账本派生任务 ID，相同凭据不能创建第二单。"""
    code = PROMPTS[draft.kind]
    source, permit = await checked_source(db, source_of(draft.input_manifest.get(KEYS[code])), code)
    original = replace(
        draft,
        task_id=None,
        rerun_generation=0,
        input_manifest={k: v for k, v in draft.input_manifest.items() if k != KEYS[code]},
    )
    if (
        draft != replacement(source, permit, original)
        or await db.get(Task, permit.target) is not None
    ):
        raise ValueError("补单许可已使用或不适用于本单")
    db.add(
        AuditLog(
            actor="operator",
            operation=OPS[code],
            object_id=permit.target,
            changes={
                **permit.proof(),
                "amount": str(permit.amount),
                "evidence": (
                    "用户批准 27 日午场分段第 237 窗及之后最多两笔分段异常，"
                    "各补一次，单笔至多 0.04 元，重算仍限 5 元"
                    if code == "PT-026"
                    else "用户批准 27 日午场第 1230 条及之后最多两笔同类超时，"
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
        and task.input_manifest == {**source.input_manifest, KEYS[permit.code]: permit.proof()}
    )


async def check_replacement(db: AsyncSession, task: Task, attempt_no: int) -> None:
    code = PROMPTS[task.kind]
    source, permit = await checked_source(db, source_of(task.input_manifest.get(KEYS[code])), code)
    if (
        attempt_no != 1
        or not matches(source, permit, task)
        or not await db.scalar(
            select(AuditLog.id).where(
                AuditLog.actor == "operator",
                AuditLog.operation == OPS[code],
                AuditLog.object_id == permit.target,
                AuditLog.changes.contains(permit.proof()),
            )
        )
    ):
        raise ValueError("补单缺少唯一的单次批准或冻结路由变化")
