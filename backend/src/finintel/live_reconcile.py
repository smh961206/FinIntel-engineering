"""对已发送但供应商回执缺失的直播调用执行受控人工对账。

脚本默认只读。实际操作按预留上限保守入账，保留原预留、运行和错误；只有操作者
显式批准时才为同一任务登记一次性重发。不能把本流程用于没有人工核对依据的自动重试。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel
from sqlalchemy import and_, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.service_policy import registered_provider_join
from finintel.db.models import (
    AgentRun,
    AuditLog,
    BudgetPeriod,
    LiveSession,
    ProviderConfig,
    Task,
    TaskAttempt,
    UsageReservation,
)
from finintel.db.session import Database
from finintel.live_policy import LIVE_TASK_KINDS
from finintel.runtime.service import TaskRuntime


class UnknownCall(BaseModel):
    task_id: UUID
    task_kind: str
    task_state: str
    reservation_id: UUID
    reservation_state: str
    estimated_amount: str
    currency: str
    provider: str
    model_id: str
    error_code: str | None = None


@dataclass(frozen=True)
class ReconcileResult:
    task_id: UUID
    reservation_id: UUID
    ledger_id: UUID
    amount: Decimal
    requeued: bool


async def pending_unknown(
    database: Database, task_ids: list[UUID] | None = None, *, reservation_id: UUID | None = None
) -> list[UnknownCall]:
    """批量仅核对未知调用。明确指定任务时兼容 ADR-249 租约丢失后的旧预留。"""
    if task_ids == []:
        return []
    eligible = UsageReservation.state == "unknown"
    if task_ids is not None:
        eligible = or_(
            eligible,
            and_(
                UsageReservation.state == "submitted",
                TaskAttempt.state == "LOST",
                AgentRun.state == "UNKNOWN_EXTERNAL",
                AgentRun.finished_at.is_not(None),
            ),
        )
    async with database.session() as db:
        query = (
            select(
                Task.id,
                Task.kind,
                Task.state,
                UsageReservation.id,
                UsageReservation.state,
                UsageReservation.estimated_amount,
                BudgetPeriod.currency,
                ProviderConfig.provider,
                ProviderConfig.model_id,
                TaskAttempt.error,
            )
            .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .join(Task, Task.id == TaskAttempt.task_id)
            .join(BudgetPeriod, BudgetPeriod.id == UsageReservation.day_budget_id)
            .join(ProviderConfig, registered_provider_join())
            .where(
                eligible,
                Task.kind.in_(LIVE_TASK_KINDS),
                select(LiveSession.id).where(LiveSession.content_id == Task.content_id).exists(),
                Task.state != "RUNNING",
                TaskAttempt.state != "RUNNING",
                TaskAttempt.ended_at.is_not(None),
                ProviderConfig.provider != "fake",
                AgentRun.model_snapshot["simulated"].as_boolean().is_not(True),
            )
            .order_by(Task.created_at, UsageReservation.id)
        )
        if task_ids is not None:
            query = query.where(Task.id.in_(task_ids))
        if reservation_id is not None:
            query = query.where(UsageReservation.id == reservation_id)
        rows = (await db.execute(query)).all()
    return [
        UnknownCall(
            task_id=row[0],
            task_kind=row[1],
            task_state=row[2],
            reservation_id=row[3],
            reservation_state=row[4],
            estimated_amount=str(row[5]),
            currency=row[6],
            provider=row[7],
            model_id=row[8],
            error_code=(row[9] or {}).get("code"),
        )
        for row in rows
    ]


async def _has_pending_usage(db: AsyncSession, task_id: UUID) -> bool:
    pending = await db.scalar(
        select(UsageReservation.id)
        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
        .where(
            TaskAttempt.task_id == task_id,
            UsageReservation.state.in_(("reserved", "submitted", "unknown")),
        )
        .limit(1)
    )
    return pending is not None


async def reconcile_unknown_calls(
    database: Database,
    runtime: TaskRuntime,
    *,
    task_ids: list[UUID] | None,
    evidence: str,
    approve_retry: bool,
) -> list[ReconcileResult]:
    """按预约上限逐笔入账；仅在明确要求时批准一次同任务重发。"""
    if not evidence.strip():
        raise ValueError("人工对账必须填写核对依据")
    calls = await pending_unknown(database, task_ids)
    currencies = {item.currency for item in calls}
    if len(currencies) > 1:
        raise ValueError("待对账费用包含多个币种，须逐币种核对")
    currency = next(iter(currencies), "CNY")
    budgets = BudgetService(
        database,
        BudgetLimits(
            daily_limit=Decimal("1000000000"),
            monthly_limit=Decimal("1000000000"),
            currency=currency,
        ),
    )
    results: list[ReconcileResult] = []
    for call in calls:
        # 复查时沿用原选择范围，不能将批量查询升级成指定任务的遗留预留核对。
        if await pending_unknown(database, task_ids, reservation_id=call.reservation_id) != [call]:
            continue
        pricing: dict[str, object] = {
            "price_version": "manual-reconcile-upper-bound-v1",
            "basis": "reservation_estimated_upper_bound",
            "provider": call.provider,
            "model_id": call.model_id,
            "estimated_amount": call.estimated_amount,
        }
        ledger = await budgets.reconcile_unknown(
            call.reservation_id,
            actual_amount=Decimal(call.estimated_amount),
            provider=call.provider,
            provider_request_id=None,
            pricing_snapshot=pricing,
            usage={
                "manual_reconciliation": True,
                "basis": "reserved_upper_bound",
                "original_error": call.error_code,
                "reviewed_at": datetime.now(UTC).isoformat(),
            },
            simulated=False,
        )
        async with database.session_factory.begin() as db:
            db.add(
                AuditLog(
                    actor="operator",
                    operation="live.unknown_reconciled",
                    object_id=call.task_id,
                    changes={
                        "reservation_id": str(call.reservation_id),
                        "ledger_id": str(ledger.id),
                        "amount": call.estimated_amount,
                        "basis": "reserved_upper_bound",
                        "evidence": evidence.strip()[:500],
                    },
                )
            )
        requeued = False
        if approve_retry and call.task_state == "RETRY_WAITING":
            async with database.session() as db:
                pending = await _has_pending_usage(db, call.task_id)
            if not pending:
                await runtime.approve_reconciled_retry(
                    call.task_id, ledger_id=ledger.id, evidence=evidence
                )
                requeued = True
        results.append(
            ReconcileResult(
                task_id=call.task_id,
                reservation_id=call.reservation_id,
                ledger_id=ledger.id,
                amount=Decimal(call.estimated_amount),
                requeued=requeued,
            )
        )
    return results


async def cancel_stalled_tasks(
    database: Database,
    runtime: TaskRuntime,
    *,
    task_ids: list[UUID],
    evidence: str,
) -> list[UUID]:
    """取消已无在途调用、且不再属于当前计划的失败重试等待任务。"""
    cancelled: list[UUID] = []
    for task_id in task_ids:
        async with database.session() as db:
            task = await db.get(Task, task_id)
            if (
                task is None
                or task.state != "RETRY_WAITING"
                or task.control != "none"
                or not TaskRuntime._unknown_effect(task)
            ):
                raise ValueError("仅能取消仍等待人工核对的旧任务")
            if await _has_pending_usage(db, task_id):
                raise ValueError("任务仍有未确认费用，不能直接取消")
        await runtime.request_cancel(task_id, reason="manual_reconcile_cancelled")
        async with database.session_factory.begin() as db:
            db.add(
                AuditLog(
                    actor="operator",
                    operation="live.stalled_task_cancelled",
                    object_id=task_id,
                    changes={"evidence": evidence.strip()[:500]},
                )
            )
        cancelled.append(task_id)
    return cancelled
