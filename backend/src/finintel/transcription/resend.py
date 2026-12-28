"""识别、校对、分段和分析外呼前核验本任务的重发许可。"""

from collections.abc import Mapping
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import AgentRun, AuditLog, TaskAttempt, UsageLedger, UsageReservation


async def has_resend_approval(db: AsyncSession, task_id: UUID, ledger_id: UUID) -> bool:
    """仅核对 approve_reconciled_retry 在同一事务留下的原始批准，不以对账替代授权。"""
    proof = select(AuditLog.id).where(
        AuditLog.object_id == task_id,
        AuditLog.actor == "operator",
        AuditLog.operation == "live.retry_approved",
        AuditLog.changes["ledger_id"].astext == str(ledger_id),
        func.jsonb_typeof(AuditLog.changes["evidence"]) == "string",
        AuditLog.changes["evidence"].astext.regexp_match(r"\S"),
    )
    return await db.scalar(select(proof.exists())) is True


async def prior_usage_blocks(
    db: AsyncSession, task_id: UUID, manifest: Mapping[str, object], *, attempt_no: int, prompt: str
) -> bool:
    rows = (
        await db.execute(
            select(
                UsageReservation.state,
                UsageLedger.id,
                UsageLedger.quality,
                UsageLedger.usage.contains({"real_supplier_spend": True, "simulated": False}),
                TaskAttempt.task_id,
                TaskAttempt.attempt_no,
                AgentRun.agent_kind,
            )
            .select_from(UsageReservation)
            .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
            .where(
                TaskAttempt.task_id == task_id,
                UsageReservation.state.in_(("reserved", "submitted", "unknown", "settled")),
            )
            .limit(2)
        )
    ).all()
    if not rows:
        return "resend_ledger_id" in manifest
    # 一次许可仅对应一笔真实对账。普通回执、其他未决预留或孤立许可均不能放行。
    approved = manifest.get("resend_ledger_id")
    if not approved or len(rows) != 1:
        return True
    state, ledger_id, quality, real_spend, owner, previous, kind = rows[0]
    return not (
        state == "settled"
        and quality == "reconciled"
        and real_spend is True
        and ledger_id is not None
        and str(ledger_id) == approved
        and owner == task_id
        and previous == attempt_no - 1
        and kind == prompt
        and await has_resend_approval(db, task_id, ledger_id)
    )
