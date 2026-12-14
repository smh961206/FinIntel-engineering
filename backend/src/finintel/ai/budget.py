"""Transaction-safe paid-call admission, invocation and reconciliation."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from decimal import Decimal

from sqlalchemy import select

from finintel.ai.models import (
    BillingState,
    ProviderError,
    ProviderRequest,
    ProviderResponse,
)
from finintel.ai.providers import Provider
from finintel.db.invariants import (
    mark_reservation_submitted,
    mark_reservation_unknown,
    release_not_sent_reservation,
    reserve_budget,
    settle_reservation,
)
from finintel.db.models import Task, UsageReservation
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork


@dataclass(frozen=True, slots=True)
class BudgetedCallResult[T]:
    reservation_id: uuid.UUID
    response: T
    provider_request_id: str


class BudgetedCallRunner:
    """Run one provider call without holding a database transaction over I/O."""

    def __init__(self, database: Database) -> None:
        self.database = database

    async def execute(
        self,
        *,
        provider: Provider,
        request: ProviderRequest,
        day_budget_id: uuid.UUID,
        month_budget_id: uuid.UUID,
        budget_currency: str,
        task_id: uuid.UUID | None = None,
        pricing_snapshot: dict[str, object] | None = None,
        quality: str = "reported",
    ) -> BudgetedCallResult[ProviderResponse] | None:
        estimate = provider.estimate(request)
        if estimate <= 0:
            raise ValueError("provider estimate must be positive")
        reservation = await self._reserve(
            request=request,
            estimate=estimate,
            day_budget_id=day_budget_id,
            month_budget_id=month_budget_id,
            budget_currency=budget_currency,
        )
        if reservation is None:
            if task_id is not None:
                await self._wait_for_budget(task_id, request.request_key)
            return None

        await self._mark_submitted(reservation.id)
        try:
            response = await provider.invoke(request)
        except ProviderError as error:
            await self._record_failure(
                reservation.id,
                task_id=task_id,
                billing_state=error.billing_state,
            )
            raise
        except BaseException:
            await self._mark_unknown(reservation.id)
            if task_id is not None:
                await self._wait_for_budget(task_id, request.request_key)
            raise

        await self._settle(
            reservation.id,
            provider_name=provider.name,
            request=request,
            response=response,
            pricing_snapshot=pricing_snapshot or {},
            quality=quality,
        )
        return BudgetedCallResult(
            reservation_id=reservation.id,
            response=response,
            provider_request_id=response.provider_request_id,
        )

    async def reconcile_unknown(
        self,
        *,
        reservation_id: uuid.UUID,
        provider: str,
        provider_request_id: str | None,
        actual_amount: Decimal,
        native_amount: Decimal,
        native_currency: str,
        budget_currency: str,
        fx_rate: Decimal = Decimal("1"),
        pricing_snapshot: dict[str, object] | None = None,
        usage: dict[str, object] | None = None,
        entry_key: str | None = None,
    ) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            await settle_reservation(
                uow.session,
                reservation_id,
                actual_amount=actual_amount,
                entry_key=entry_key or f"reconcile:{reservation_id}",
                provider=provider,
                native_amount=native_amount,
                native_currency=native_currency,
                budget_currency=budget_currency,
                fx_rate=fx_rate,
                pricing_snapshot=pricing_snapshot or {},
                usage=usage or {},
                quality="reconciled",
                provider_request_id=provider_request_id,
            )
            await uow.commit()

    async def _reserve(
        self,
        *,
        request: ProviderRequest,
        estimate: Decimal,
        day_budget_id: uuid.UUID,
        month_budget_id: uuid.UUID,
        budget_currency: str,
    ) -> UsageReservation | None:
        async with UnitOfWork(self.database.session_factory) as uow:
            reservation = await reserve_budget(
                uow.session,
                request_key=request.request_key,
                day_budget_id=day_budget_id,
                month_budget_id=month_budget_id,
                amount=estimate,
                currency=budget_currency,
            )
            await uow.commit()
            return reservation

    async def _mark_submitted(self, reservation_id: uuid.UUID) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            await mark_reservation_submitted(uow.session, reservation_id)
            await uow.commit()

    async def _mark_unknown(self, reservation_id: uuid.UUID) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            await mark_reservation_unknown(uow.session, reservation_id)
            await uow.commit()

    async def _record_failure(
        self,
        reservation_id: uuid.UUID,
        *,
        task_id: uuid.UUID | None,
        billing_state: BillingState,
    ) -> None:
        if billing_state is BillingState.NOT_SENT:
            async with UnitOfWork(self.database.session_factory) as uow:
                await release_not_sent_reservation(uow.session, reservation_id)
                await uow.commit()
            return
        await self._mark_unknown(reservation_id)
        if task_id is not None:
            await self._wait_for_budget(task_id, "provider_result_unknown")

    async def _settle(
        self,
        reservation_id: uuid.UUID,
        *,
        provider_name: str,
        request: ProviderRequest,
        response: ProviderResponse,
        pricing_snapshot: dict[str, object],
        quality: str,
    ) -> None:
        usage = response.usage
        async with UnitOfWork(self.database.session_factory) as uow:
            await settle_reservation(
                uow.session,
                reservation_id,
                actual_amount=usage.budget_amount,
                entry_key=f"{request.request_key}:settled",
                provider=provider_name,
                native_amount=usage.native_amount,
                native_currency=usage.native_currency,
                budget_currency=usage.budget_currency,
                fx_rate=usage.fx_rate,
                pricing_snapshot=pricing_snapshot,
                usage=usage.metrics(),
                quality=quality,
                provider_request_id=response.provider_request_id,
            )
            await uow.commit()

    async def _wait_for_budget(self, task_id: uuid.UUID, reason: str) -> None:
        async with UnitOfWork(self.database.session_factory) as uow:
            task = await uow.session.scalar(
                select(Task).where(Task.id == task_id).with_for_update()
            )
            if task is None:
                raise LookupError("task does not exist")
            if task.state in {"SUCCESS", "PARTIAL_SUCCESS", "FAILED", "CANCELLED"}:
                return
            task.state = "WAITING_BUDGET"
            task.control_reason = reason
            await uow.commit()


__all__ = ["BudgetedCallResult", "BudgetedCallRunner"]
