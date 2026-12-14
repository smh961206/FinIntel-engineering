from __future__ import annotations

import asyncio
from decimal import Decimal

import pytest
from finintel_poc04.budget import (
    BudgetEnvelope,
    BudgetLedger,
    ReservationState,
    call_with_reservation,
)
from finintel_poc04.models import (
    BillingState,
    Capability,
    ProviderError,
    ProviderErrorKind,
    SideEffectState,
)


def envelope() -> BudgetEnvelope:
    return BudgetEnvelope(
        authorization_reference="test-approval",
        currency="CNY",
        run_cap=Decimal("1"),
        daily_cap=Decimal("5"),
        monthly_cap=Decimal("20"),
        max_requests=2,
    )


def test_reservation_blocks_over_cap_and_request_limit() -> None:
    async def scenario() -> None:
        ledger = BudgetLedger(envelope())
        first = await ledger.reserve(
            request_key="one",
            capability=Capability.ASR,
            estimate=Decimal("0.6"),
        )
        await ledger.reserve(
            request_key="two",
            capability=Capability.OCR,
            estimate=Decimal("0.3"),
        )

        with pytest.raises(ProviderError) as captured:
            await ledger.reserve(
                request_key="three",
                capability=Capability.VISION,
                estimate=Decimal("0.2"),
            )

        assert captured.value.kind == ProviderErrorKind.BUDGET_EXHAUSTED
        assert (await ledger.snapshot()).request_count == 2
        released = await ledger.release_not_sent(first)
        assert released.state == ReservationState.RELEASED

    asyncio.run(scenario())


def test_unknown_reservation_is_not_automatically_released() -> None:
    async def scenario() -> None:
        ledger = BudgetLedger(envelope())
        reservation = await ledger.reserve(
            request_key="unknown",
            capability=Capability.ASR,
            estimate=Decimal("0.4"),
        )
        unknown = await ledger.mark_unknown(reservation)
        snapshot = await ledger.snapshot()

        assert unknown.state == ReservationState.UNKNOWN
        assert snapshot.unknown == Decimal("0.4")
        assert snapshot.remaining == Decimal("0.6")

        reconciled = await ledger.reconcile(reservation, Decimal("0.2"))
        final = await ledger.snapshot()
        assert reconciled.state == ReservationState.RECONCILED
        assert final.spent == Decimal("0.2")
        assert final.unknown == 0

    asyncio.run(scenario())


def test_call_reservation_settles_known_cost() -> None:
    async def scenario() -> None:
        ledger = BudgetLedger(envelope())

        async def operation() -> str:
            return "ok"

        result = await call_with_reservation(
            ledger=ledger,
            request_key="success",
            capability=Capability.OCR,
            estimate=Decimal("0.3"),
            operation=operation,
            actual_cost=lambda _: Decimal("0.1"),
        )
        snapshot = await ledger.snapshot()

        assert result == "ok"
        assert snapshot.spent == Decimal("0.1")
        assert snapshot.remaining == Decimal("0.9")

    asyncio.run(scenario())


def test_not_sent_error_releases_and_unknown_error_holds_budget() -> None:
    async def scenario() -> None:
        ledger = BudgetLedger(envelope())

        async def not_sent() -> str:
            raise ProviderError(
                ProviderErrorKind.NETWORK,
                "connect failed",
                retryable=True,
                side_effect_state=SideEffectState.NOT_SENT,
            )

        with pytest.raises(ProviderError):
            await call_with_reservation(
                ledger=ledger,
                request_key="not-sent",
                capability=Capability.ASR,
                estimate=Decimal("0.2"),
                operation=not_sent,
                actual_cost=lambda _: Decimal("0"),
            )
        assert (await ledger.snapshot()).remaining == Decimal("1.0")

        async def unknown() -> str:
            raise ProviderError(
                ProviderErrorKind.NETWORK,
                "response lost",
                retryable=True,
                side_effect_state=SideEffectState.SENT_RESULT_UNKNOWN,
            )

        with pytest.raises(ProviderError):
            await call_with_reservation(
                ledger=ledger,
                request_key="unknown",
                capability=Capability.ASR,
                estimate=Decimal("0.4"),
                operation=unknown,
                actual_cost=lambda _: Decimal("0"),
            )
        snapshot = await ledger.snapshot()
        assert snapshot.unknown == Decimal("0.4")
        assert snapshot.remaining == Decimal("0.6")

    asyncio.run(scenario())


def test_sent_error_without_known_zero_is_held_for_reconciliation() -> None:
    async def scenario() -> None:
        ledger = BudgetLedger(envelope())

        async def sent_unknown_cost() -> str:
            raise ProviderError(
                ProviderErrorKind.INVALID_RESPONSE,
                "malformed successful response",
                retryable=False,
                side_effect_state=SideEffectState.SENT_RESULT_KNOWN,
                billing_state=BillingState.UNKNOWN_AMOUNT,
            )

        with pytest.raises(ProviderError):
            await call_with_reservation(
                ledger=ledger,
                request_key="sent-unknown-cost",
                capability=Capability.VISION,
                estimate=Decimal("0.3"),
                operation=sent_unknown_cost,
                actual_cost=lambda _: Decimal("0"),
            )

        snapshot = await ledger.snapshot()
        assert snapshot.unknown == Decimal("0.3")
        assert snapshot.remaining == Decimal("0.7")

    asyncio.run(scenario())
