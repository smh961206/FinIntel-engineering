"""Focused database transaction primitives for M0-02 invariants."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    BudgetPeriod,
    DomainEvent,
    EventCursor,
    Task,
    UsageReservation,
    WorkflowBarrier,
    WorkflowBarrierMember,
)

TERMINAL_TASK_STATES = frozenset({"SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"})


@dataclass(frozen=True, slots=True)
class BudgetAdmission:
    day_budget_id: uuid.UUID
    month_budget_id: uuid.UUID
    reserved_amount: Decimal


async def reserve_budget(
    session: AsyncSession,
    *,
    request_key: str,
    day_budget_id: uuid.UUID,
    month_budget_id: uuid.UUID,
    amount: Decimal,
    currency: str,
    expires_at: datetime | None = None,
) -> UsageReservation | None:
    """Atomically reserve day then month budget using `NOWAIT` row locks.

    The caller owns and commits the surrounding transaction.
    """
    if amount < 0:
        raise ValueError("reservation amount cannot be negative")
    if day_budget_id == month_budget_id:
        raise ValueError("day and month budgets must differ")

    day = await session.scalar(
        select(BudgetPeriod)
        .where(BudgetPeriod.id == day_budget_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    month = await session.scalar(
        select(BudgetPeriod)
        .where(BudgetPeriod.id == month_budget_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if day is None or month is None:
        raise LookupError("budget period does not exist")
    if day.kind != "day" or month.kind != "month":
        raise ValueError("budget periods have invalid day/month roles")
    if day.currency != currency or month.currency != currency:
        raise ValueError("budget currency mismatch")

    if (
        day.reserved_amount + day.spent_amount + amount > day.limit_amount
        or month.reserved_amount + month.spent_amount + amount > month.limit_amount
    ):
        return None

    day.reserved_amount += amount
    month.reserved_amount += amount
    reservation = UsageReservation(
        request_key=request_key,
        day_budget_id=day.id,
        month_budget_id=month.id,
        estimated_amount=amount,
        state="reserved",
        expires_at=expires_at,
    )
    session.add(reservation)
    await session.flush()
    return reservation


async def release_unsubmitted_reservation(
    session: AsyncSession,
    reservation_id: uuid.UUID,
) -> None:
    """Release only an unsubmitted reservation.

    Submitted or unknown external usage must be reconciled through the ledger;
    this function deliberately cannot auto-release it.
    """
    reservation = await session.scalar(
        select(UsageReservation).where(UsageReservation.id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise LookupError("reservation does not exist")
    if reservation.state != "reserved":
        raise ValueError("only an unsubmitted reserved request can be released")
    day = await session.scalar(
        select(BudgetPeriod)
        .where(BudgetPeriod.id == reservation.day_budget_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    month = await session.scalar(
        select(BudgetPeriod)
        .where(BudgetPeriod.id == reservation.month_budget_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if day is None or month is None:
        raise RuntimeError("reservation budget period missing")
    day.reserved_amount -= reservation.estimated_amount
    month.reserved_amount -= reservation.estimated_amount
    reservation.state = "released"


async def append_domain_event(
    session: AsyncSession,
    *,
    topic: str,
    object_id: uuid.UUID | None,
    payload: dict[str, object],
) -> DomainEvent:
    """Allocate a commit-ordered SSE cursor while holding the singleton lock."""
    cursor = await session.scalar(
        select(EventCursor).where(EventCursor.singleton.is_(True)).with_for_update()
    )
    if cursor is None:
        raise RuntimeError("event cursor singleton is missing")
    cursor.last_id += 1
    event = DomainEvent(
        event_id=cursor.last_id,
        topic=topic,
        object_id=object_id,
        payload=payload,
    )
    session.add(event)
    await session.flush()
    return event


async def task_and_outbox(
    session: AsyncSession,
    *,
    task: Task,
    topic: str,
    outbox_payload: dict[str, object],
) -> uuid.UUID:
    """Persist Task and Outbox on one session; no separate commit is performed."""
    session.add(task)
    await session.flush()
    from finintel.db.models import Outbox

    outbox = Outbox(
        dedup_key=f"{task.id}:{task.dispatch_generation}",
        topic=topic,
        payload=outbox_payload,
    )
    session.add(outbox)
    await session.flush()
    return outbox.id


async def barrier_can_release(
    session: AsyncSession,
    barrier_id: uuid.UUID,
    *,
    join_policy: str,
) -> tuple[bool, str]:
    """Evaluate the three approved dependency semantics without releasing."""
    barrier = await session.scalar(
        select(WorkflowBarrier).where(WorkflowBarrier.id == barrier_id).with_for_update()
    )
    if barrier is None:
        raise LookupError("workflow barrier does not exist")
    if not barrier.sealed:
        return False, "barrier is not sealed"

    rows = (
        await session.execute(
            select(Task.id, Task.state)
            .join(
                WorkflowBarrierMember,
                WorkflowBarrierMember.task_id == Task.id,
            )
            .where(WorkflowBarrierMember.barrier_id == barrier_id)
        )
    ).all()
    if not rows:
        return True, "sealed no-op barrier"

    states = {state for _, state in rows}
    if join_policy == "success":
        if states == {"SUCCESS"}:
            return True, "all children succeeded"
        return False, "one or more children are not SUCCESS"
    if join_policy == "terminal_available":
        if states <= TERMINAL_TASK_STATES:
            return True, "all children reached a terminal state"
        return False, "one or more children are still active"
    if join_policy == "finally":
        if states <= TERMINAL_TASK_STATES:
            return True, "all relevant work stopped"
        return False, "relevant work is still active"
    raise ValueError(f"unknown join policy: {join_policy}")


__all__ = [
    "TERMINAL_TASK_STATES",
    "append_domain_event",
    "barrier_can_release",
    "release_unsubmitted_reservation",
    "reserve_budget",
    "task_and_outbox",
]
