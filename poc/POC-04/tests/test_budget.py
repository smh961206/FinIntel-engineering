from __future__ import annotations

import asyncio
import subprocess
import sys
from dataclasses import replace
from decimal import Decimal
from pathlib import Path

import pytest
from finintel_poc04.budget import (
    BudgetEnvelope,
    BudgetLedger,
    ProbeJournal,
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


def test_multiple_unknown_receipts_and_conflicts() -> None:
    async def scenario() -> None:
        ledger = BudgetLedger(replace(envelope(), max_requests=4))
        first, second = [
            await ledger.reserve(request_key=k, capability=Capability.ASR, estimate=Decimal(".2"))
            for k in ("a", "b")
        ]
        await ledger.mark_unknown(first)
        await ledger.mark_unknown(second)
        rows = await asyncio.gather(*(ledger.reconcile(first, Decimal(".1")) for _ in range(8)))
        assert all(item is rows[0] for item in rows)
        with pytest.raises(ValueError, match="conflicting"):
            await ledger.reconcile(first, Decimal(".12"))
        with pytest.raises(ValueError, match="identity"):
            await ledger.reconcile(replace(first, request_key="b"), Decimal(".1"))
        with pytest.raises(ProviderError) as error:
            await ledger.reserve(request_key="c", capability=Capability.OCR, estimate=Decimal(".2"))
        assert error.value.kind == ProviderErrorKind.RECONCILIATION_REQUIRED
        assert not error.value.retryable
        assert (await ledger.snapshot()).request_count == 2
        await ledger.reconcile(second, Decimal("0"))
        await ledger.reserve(request_key="c", capability=Capability.OCR, estimate=Decimal(".2"))
        assert (await ledger.snapshot()).spent == Decimal(".1")

    asyncio.run(scenario())


def test_probe_blocks_new_ledger_until_reconciliation(tmp_path: Path) -> None:
    async def scenario() -> None:
        ledger = BudgetLedger(envelope(), journal=ProbeJournal(tmp_path))
        calls = 0

        async def operation() -> str:
            nonlocal calls
            calls += 1
            return "ok"

        async def send(current: BudgetLedger, cost: str) -> None:
            await call_with_reservation(
                ledger=current,
                request_key="fixture",
                capability=Capability.ASR,
                estimate=Decimal(".2"),
                operation=operation,
                actual_cost=lambda _: Decimal(cost),
            )

        with pytest.raises(ValueError, match="actual cost"):
            await send(ledger, "NaN")
        snapshot = await ledger.snapshot()
        assert snapshot.unknown == Decimal(".2")
        restarted = BudgetLedger(envelope(), journal=ProbeJournal(tmp_path))
        with pytest.raises(ProviderError, match="未决"):
            await send(restarted, ".1")
        assert calls == 1
        await ledger.reconcile(snapshot.reservations[0], Decimal(".1"))
        assert calls == 1
        await send(restarted, ".1")
        assert calls == 2

    asyncio.run(scenario())
    assert len(list(tmp_path.glob("*/result.json"))) == 2


def test_interrupted_probe_requires_matching_offline_receipt(tmp_path: Path) -> None:
    ledger = BudgetLedger(envelope())
    item = asyncio.run(
        ledger.reserve(request_key="fixture:asr", capability=Capability.ASR, estimate=Decimal(".2"))
    )
    # 子进程在写入预留后立即退出，不执行清理，也不接触供应商。
    subprocess.run(
        [
            sys.executable,
            "-c",
            """
import os, sys, uuid
from decimal import Decimal
from pathlib import Path
from finintel_poc04.budget import ProbeJournal, Reservation
from finintel_poc04.models import Capability
item = Reservation(uuid.UUID(sys.argv[2]), "fixture:asr", Capability.ASR, Decimal(".2"))
ProbeJournal(Path(sys.argv[1])).begin(item, "CNY")
os._exit(0)
""",
            str(tmp_path),
            str(item.id),
        ],
        check=True,
        cwd=Path(__file__).resolve().parents[1],
    )
    restarted = ProbeJournal(tmp_path)
    with pytest.raises(ProviderError, match="未决"):
        restarted.begin(item, "CNY")
    with pytest.raises(ValueError, match="不匹配"):
        restarted.reconcile_pending(item.id, "other", Decimal(".1"))
    assert (tmp_path / "pending").exists()
    restarted.reconcile_pending(item.id, item.request_key, Decimal(".1"))
    restarted.reconcile_pending(item.id, item.request_key, Decimal(".10"))
    with pytest.raises(ValueError, match="冲突"):
        restarted.reconcile_pending(item.id, item.request_key, Decimal(".11"))
    assert not (tmp_path / "pending").exists()
