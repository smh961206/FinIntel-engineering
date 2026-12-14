"""Fail-closed paid-call admission and explicit unknown-cost accounting."""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from decimal import Decimal
from enum import StrEnum

from finintel_poc04.models import (
    BillingState,
    Capability,
    ProviderError,
    ProviderErrorKind,
    SideEffectState,
)


class ReservationState(StrEnum):
    RESERVED = "reserved"
    SETTLED = "settled"
    RELEASED = "released"
    UNKNOWN = "unknown"
    RECONCILED = "reconciled"


@dataclass(frozen=True, slots=True)
class BudgetEnvelope:
    authorization_reference: str
    currency: str
    run_cap: Decimal
    daily_cap: Decimal
    monthly_cap: Decimal
    max_requests: int

    def __post_init__(self) -> None:
        if not self.authorization_reference.strip():
            raise ValueError("authorization reference is required")
        if len(self.currency) != 3 or not self.currency.isupper():
            raise ValueError("currency must be a three-letter uppercase code")
        if min(self.run_cap, self.daily_cap, self.monthly_cap) <= 0:
            raise ValueError("all monetary caps must be positive")
        if self.run_cap > self.daily_cap or self.daily_cap > self.monthly_cap:
            raise ValueError("budget caps must be ordered run <= daily <= monthly")
        if self.max_requests <= 0:
            raise ValueError("max_requests must be positive")


@dataclass(frozen=True, slots=True)
class Reservation:
    id: uuid.UUID
    request_key: str
    capability: Capability
    estimate: Decimal
    state: ReservationState = ReservationState.RESERVED
    actual: Decimal | None = None


@dataclass(frozen=True, slots=True)
class LedgerSnapshot:
    currency: str
    spent: Decimal
    remaining: Decimal
    unknown: Decimal
    request_count: int
    reservations: tuple[Reservation, ...]


class BudgetLedger:
    """In-memory POC ledger; production uses transactional PostgreSQL rows."""

    def __init__(self, envelope: BudgetEnvelope) -> None:
        self.envelope = envelope
        self._spent = Decimal("0")
        self._reserved = Decimal("0")
        self._unknown = Decimal("0")
        self._request_count = 0
        self._reservations: dict[uuid.UUID, Reservation] = {}
        self._lock = asyncio.Lock()

    async def reserve(
        self,
        *,
        request_key: str,
        capability: Capability,
        estimate: Decimal,
    ) -> Reservation:
        if not request_key.strip():
            raise ValueError("request_key is required")
        if estimate <= 0:
            raise ValueError("conservative estimate must be positive")
        async with self._lock:
            if self._request_count >= self.envelope.max_requests:
                raise ProviderError(
                    ProviderErrorKind.BUDGET_EXHAUSTED,
                    "POC request-count cap reached",
                    retryable=False,
                    side_effect_state=SideEffectState.NOT_SENT,
                )
            committed = self._spent + self._reserved + self._unknown
            if committed + estimate > self.envelope.run_cap:
                raise ProviderError(
                    ProviderErrorKind.BUDGET_EXHAUSTED,
                    "POC run budget would be exceeded",
                    retryable=False,
                    side_effect_state=SideEffectState.NOT_SENT,
                )
            reservation = Reservation(
                id=uuid.uuid4(),
                request_key=request_key,
                capability=capability,
                estimate=estimate,
            )
            self._reservations[reservation.id] = reservation
            self._request_count += 1
            self._reserved += estimate
            return reservation

    async def settle(self, reservation: Reservation, actual: Decimal) -> Reservation:
        if actual < 0:
            raise ValueError("actual cost cannot be negative")
        async with self._lock:
            current = self._expected_reserved(reservation)
            settled = Reservation(
                id=current.id,
                request_key=current.request_key,
                capability=current.capability,
                estimate=current.estimate,
                state=ReservationState.SETTLED,
                actual=actual,
            )
            self._reservations[current.id] = settled
            self._reserved -= current.estimate
            self._spent += actual
            return settled

    async def release_not_sent(self, reservation: Reservation) -> Reservation:
        async with self._lock:
            current = self._expected_reserved(reservation)
            released = Reservation(
                id=current.id,
                request_key=current.request_key,
                capability=current.capability,
                estimate=current.estimate,
                state=ReservationState.RELEASED,
                actual=Decimal("0"),
            )
            self._reservations[current.id] = released
            self._reserved -= current.estimate
            return released

    async def mark_unknown(self, reservation: Reservation) -> Reservation:
        async with self._lock:
            current = self._expected_reserved(reservation)
            unknown = Reservation(
                id=current.id,
                request_key=current.request_key,
                capability=current.capability,
                estimate=current.estimate,
                state=ReservationState.UNKNOWN,
            )
            self._reservations[current.id] = unknown
            self._reserved -= current.estimate
            self._unknown += current.estimate
            return unknown

    async def reconcile(self, reservation: Reservation, actual: Decimal) -> Reservation:
        if actual < 0:
            raise ValueError("actual cost cannot be negative")
        async with self._lock:
            current = self._reservations.get(reservation.id)
            if current is None or current.state != ReservationState.UNKNOWN:
                raise ValueError("only unknown reservations can be reconciled")
            reconciled = Reservation(
                id=current.id,
                request_key=current.request_key,
                capability=current.capability,
                estimate=current.estimate,
                state=ReservationState.RECONCILED,
                actual=actual,
            )
            self._reservations[current.id] = reconciled
            self._unknown -= current.estimate
            self._spent += actual
            return reconciled

    async def snapshot(self) -> LedgerSnapshot:
        async with self._lock:
            remaining = self.envelope.run_cap - self._spent - self._reserved - self._unknown
            return LedgerSnapshot(
                currency=self.envelope.currency,
                spent=self._spent,
                remaining=remaining,
                unknown=self._unknown,
                request_count=self._request_count,
                reservations=tuple(self._reservations.values()),
            )

    def _expected_reserved(self, reservation: Reservation) -> Reservation:
        current = self._reservations.get(reservation.id)
        if current is None or current.state != ReservationState.RESERVED:
            raise ValueError("reservation is not active")
        return current


class ProviderConcurrencyGate:
    def __init__(self, limits: dict[Capability, int]) -> None:
        if not limits or any(limit <= 0 for limit in limits.values()):
            raise ValueError("all provider concurrency limits must be positive")
        self._semaphores = {
            capability: asyncio.Semaphore(limit) for capability, limit in limits.items()
        }

    @asynccontextmanager
    async def slot(self, capability: Capability) -> AsyncIterator[None]:
        semaphore = self._semaphores.get(capability)
        if semaphore is None:
            raise ValueError(f"provider concurrency limit is unknown for {capability}")
        async with semaphore:
            yield


async def call_with_reservation[T](
    *,
    ledger: BudgetLedger,
    request_key: str,
    capability: Capability,
    estimate: Decimal,
    operation: Callable[[], Awaitable[T]],
    actual_cost: Callable[[T], Decimal],
) -> T:
    """Reserve, call once, settle known cost, and preserve unknown billing state."""

    reservation = await ledger.reserve(
        request_key=request_key,
        capability=capability,
        estimate=estimate,
    )
    try:
        result = await operation()
    except ProviderError as error:
        if error.billing_state in {BillingState.NOT_SENT, BillingState.KNOWN_ZERO}:
            await ledger.release_not_sent(reservation)
        else:
            await ledger.mark_unknown(reservation)
        raise
    except BaseException:
        await ledger.mark_unknown(reservation)
        raise
    await ledger.settle(reservation, actual_cost(result))
    return result
