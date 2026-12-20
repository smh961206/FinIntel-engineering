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
    UsageLedger,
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
    daily_cap: Decimal | None = None,
    monthly_cap: Decimal | None = None,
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

    day_limit = min(day.limit_amount, daily_cap) if daily_cap is not None else day.limit_amount
    month_limit = (
        min(month.limit_amount, monthly_cap) if monthly_cap is not None else month.limit_amount
    )
    if (
        day.reserved_amount + day.spent_amount + amount > day_limit
        or month.reserved_amount + month.spent_amount + amount > month_limit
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


async def release_not_sent_reservation(
    session: AsyncSession,
    reservation_id: uuid.UUID,
) -> UsageReservation:
    """Release a request only after the provider confirms it was not sent."""
    reservation = await session.scalar(
        select(UsageReservation).where(UsageReservation.id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise LookupError("reservation does not exist")
    if reservation.state == "released":
        return reservation
    if reservation.state not in {"reserved", "submitted"}:
        raise ValueError("only an unsent request can be released")
    day = await session.scalar(
        select(BudgetPeriod).where(BudgetPeriod.id == reservation.day_budget_id).with_for_update()
    )
    month = await session.scalar(
        select(BudgetPeriod).where(BudgetPeriod.id == reservation.month_budget_id).with_for_update()
    )
    if day is None or month is None:
        raise RuntimeError("reservation budget period missing")
    if (
        day.reserved_amount < reservation.estimated_amount
        or month.reserved_amount < reservation.estimated_amount
    ):
        raise RuntimeError("reservation amount is not fully held")
    day.reserved_amount -= reservation.estimated_amount
    month.reserved_amount -= reservation.estimated_amount
    reservation.state = "released"
    return reservation


async def mark_reservation_submitted(
    session: AsyncSession,
    reservation_id: uuid.UUID,
) -> UsageReservation:
    """Record that the external request is about to be sent.

    The caller commits this transition before performing network I/O. An
    already-submitted reservation is returned unchanged so transport retries
    cannot double-submit the local accounting transition.
    """
    reservation = await session.scalar(
        select(UsageReservation).where(UsageReservation.id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise LookupError("reservation does not exist")
    if reservation.state == "submitted":
        return reservation
    if reservation.state != "reserved":
        raise ValueError("only a reserved request can be submitted")
    reservation.state = "submitted"
    return reservation


async def mark_reservation_unknown(
    session: AsyncSession,
    reservation_id: uuid.UUID,
) -> UsageReservation:
    """Hold the reserved amount when a sent request has an unknown result."""
    reservation = await session.scalar(
        select(UsageReservation).where(UsageReservation.id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise LookupError("reservation does not exist")
    if reservation.state == "unknown":
        return reservation
    if reservation.state not in {"reserved", "submitted"}:
        raise ValueError("only reserved or submitted usage can become unknown")
    reservation.state = "unknown"
    return reservation


async def settle_reservation(
    session: AsyncSession,
    reservation_id: uuid.UUID,
    *,
    actual_amount: Decimal,
    entry_key: str,
    provider: str,
    native_amount: Decimal,
    native_currency: str,
    budget_currency: str,
    fx_rate: Decimal,
    pricing_snapshot: dict[str, object],
    usage: dict[str, object],
    quality: str,
    provider_request_id: str | None = None,
) -> UsageLedger:
    """Settle a submitted or unknown request exactly once from known usage.

    Reserved amounts are held through the unknown state. Settlement releases
    the estimate and records actual spend in one short transaction.
    """
    if actual_amount < 0 or native_amount < 0:
        raise ValueError("settled amounts cannot be negative")
    if fx_rate <= 0:
        raise ValueError("fx rate must be positive")
    if quality not in {"estimated", "reported", "reconciled"}:
        raise ValueError("invalid ledger quality")
    if not entry_key.strip() or not provider.strip():
        raise ValueError("ledger entry key and provider are required")

    existing = await session.scalar(select(UsageLedger).where(UsageLedger.entry_key == entry_key))
    if existing is not None:
        if existing.reservation_id != reservation_id:
            raise ValueError("ledger entry key belongs to another reservation")
        return existing

    reservation = await session.scalar(
        select(UsageReservation).where(UsageReservation.id == reservation_id).with_for_update()
    )
    if reservation is None:
        raise LookupError("reservation does not exist")
    if reservation.state == "settled":
        raise RuntimeError("settled reservation is missing its ledger entry")
    if reservation.state not in {"submitted", "unknown"}:
        raise ValueError("only submitted or unknown usage can be settled")

    day = await session.scalar(
        select(BudgetPeriod).where(BudgetPeriod.id == reservation.day_budget_id).with_for_update()
    )
    month = await session.scalar(
        select(BudgetPeriod).where(BudgetPeriod.id == reservation.month_budget_id).with_for_update()
    )
    if day is None or month is None:
        raise RuntimeError("reservation budget period missing")
    if day.currency != budget_currency or month.currency != budget_currency:
        raise ValueError("settlement currency does not match reservation budgets")
    if (
        day.reserved_amount < reservation.estimated_amount
        or month.reserved_amount < reservation.estimated_amount
    ):
        raise RuntimeError("reservation amount is not fully held")

    day.reserved_amount -= reservation.estimated_amount
    month.reserved_amount -= reservation.estimated_amount
    day.spent_amount += actual_amount
    month.spent_amount += actual_amount
    reservation.state = "settled"
    ledger = UsageLedger(
        reservation_id=reservation.id,
        entry_key=entry_key,
        provider_request_id=provider_request_id,
        provider=provider,
        native_amount=native_amount,
        native_currency=native_currency,
        budget_amount=actual_amount,
        budget_currency=budget_currency,
        fx_rate=fx_rate,
        pricing_snapshot=pricing_snapshot,
        usage=usage,
        quality=quality,
    )
    session.add(ledger)
    await session.flush()
    return ledger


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
    "mark_reservation_submitted",
    "mark_reservation_unknown",
    "release_not_sent_reservation",
    "release_unsubmitted_reservation",
    "reserve_budget",
    "settle_reservation",
    "task_and_outbox",
]
