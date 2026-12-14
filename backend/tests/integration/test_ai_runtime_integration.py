from __future__ import annotations

import asyncio
import os
import uuid
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import text

from finintel.ai.budget import BudgetedCallRunner
from finintel.ai.models import Capability, ProviderError, ProviderRequest
from finintel.ai.prompting import PromptVersionConflict, PromptVersionService
from finintel.ai.providers import FakeProvider
from finintel.db.invariants import reserve_budget
from finintel.db.models import BudgetPeriod, PromptTemplate, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.db.unit_of_work import UnitOfWork

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("M002_APP_DSN") is None,
        reason="real PostgreSQL integration DSNs are not configured",
    ),
]


def _database() -> Database:
    dsn = os.environ.get("M002_ASYNC_DSN")
    if dsn is None:
        raise RuntimeError("missing M002_ASYNC_DSN")
    return Database(DatabaseSettings(dsn=dsn))


async def _budget_world(
    database: Database,
    *,
    limit: Decimal,
) -> tuple[uuid.UUID, uuid.UUID]:
    day_id = uuid.uuid4()
    month_id = uuid.uuid4()
    unique_start = datetime.now(UTC) + timedelta(seconds=uuid.uuid4().int % 1_000_000)
    async with UnitOfWork(database.session_factory) as uow:
        uow.session.add_all(
            [
                BudgetPeriod(
                    id=day_id,
                    kind="day",
                    period_start=unique_start,
                    period_end=unique_start + timedelta(days=1),
                    currency="CNY",
                    limit_amount=limit,
                ),
                BudgetPeriod(
                    id=month_id,
                    kind="month",
                    period_start=unique_start,
                    period_end=unique_start + timedelta(days=30),
                    currency="CNY",
                    limit_amount=limit,
                ),
            ]
        )
        await uow.commit()
    return day_id, month_id


def test_budgeted_fake_call_settles_unknown_and_reconciles() -> None:
    asyncio.run(_check_budgeted_fake_call())


async def _check_budgeted_fake_call() -> None:
    database = _database()
    try:
        day_id, month_id = await _budget_world(database, limit=Decimal("10"))
        runner = BudgetedCallRunner(database)
        provider = FakeProvider(
            estimate_amount=Decimal("2"),
            actual_amount=Decimal("1.25"),
        )
        request = ProviderRequest(
            request_key=f"chat-{uuid.uuid4()}",
            capability=Capability.CHAT,
            model_id="deepseek-flash",
            payload={"messages": [{"role": "user", "content": "测试"}]},
        )

        result = await runner.execute(
            provider=provider,
            request=request,
            day_budget_id=day_id,
            month_budget_id=month_id,
            budget_currency="CNY",
        )
        assert result is not None

        async with UnitOfWork(database.session_factory) as uow:
            totals = (
                await uow.session.execute(
                    text(
                        """
                        SELECT reserved_amount, spent_amount
                        FROM finintel.budget_periods
                        WHERE id IN (:day_id, :month_id)
                        ORDER BY kind
                        """
                    ),
                    {"day_id": day_id, "month_id": month_id},
                )
            ).all()
            ledger = (
                await uow.session.execute(
                    text(
                        """
                        SELECT provider, budget_amount, quality
                        FROM finintel.usage_ledger
                        WHERE entry_key = :entry_key
                        """
                    ),
                    {"entry_key": f"{request.request_key}:settled"},
                )
            ).one()
        assert totals == [
            (Decimal("0.00000000"), Decimal("1.25000000")),
            (Decimal("0.00000000"), Decimal("1.25000000")),
        ]
        assert ledger == ("fake", Decimal("1.25000000"), "reported")

        unknown_request = ProviderRequest(
            request_key=f"unknown-{uuid.uuid4()}",
            capability=Capability.CHAT,
            model_id="deepseek-flash",
            payload={},
        )
        unknown_provider = FakeProvider(
            estimate_amount=Decimal("2"),
            failure="unknown",
        )
        with pytest.raises(ProviderError):
            await runner.execute(
                provider=unknown_provider,
                request=unknown_request,
                day_budget_id=day_id,
                month_budget_id=month_id,
                budget_currency="CNY",
            )

        async with UnitOfWork(database.session_factory) as uow:
            state, reservation_id = (
                await uow.session.execute(
                    text(
                        """
                        SELECT state, id
                        FROM finintel.usage_reservations
                        WHERE request_key = :request_key
                        """
                    ),
                    {"request_key": unknown_request.request_key},
                )
            ).one()
            reserved = await uow.session.scalar(
                text("SELECT reserved_amount FROM finintel.budget_periods WHERE id = :id"),
                {"id": day_id},
            )
        assert state == "unknown"
        assert reserved == Decimal("2.00000000")

        await runner.reconcile_unknown(
            reservation_id=reservation_id,
            provider="fake",
            provider_request_id="provider-unknown-1",
            actual_amount=Decimal("0.50"),
            native_amount=Decimal("0.50"),
            native_currency="CNY",
            budget_currency="CNY",
            usage={"reconciled_from": "provider_bill"},
        )
        async with UnitOfWork(database.session_factory) as uow:
            final = (
                await uow.session.execute(
                    text(
                        """
                        SELECT reserved_amount, spent_amount
                        FROM finintel.budget_periods
                        WHERE id = :id
                        """
                    ),
                    {"id": day_id},
                )
            ).one()
        assert final == (Decimal("0.00000000"), Decimal("1.75000000"))
    finally:
        await database.dispose()


def test_fifty_concurrent_admissions_do_not_oversell_budget() -> None:
    asyncio.run(_check_fifty_concurrent_admissions())


async def _check_fifty_concurrent_admissions() -> None:
    database = _database()
    try:
        day_id, month_id = await _budget_world(database, limit=Decimal("7"))

        async def reserve_once() -> uuid.UUID | None:
            async with UnitOfWork(database.session_factory) as uow:
                reservation = await reserve_budget(
                    uow.session,
                    request_key=f"concurrent-{uuid.uuid4()}",
                    day_budget_id=day_id,
                    month_budget_id=month_id,
                    amount=Decimal("1"),
                    currency="CNY",
                )
                await uow.commit()
                return None if reservation is None else reservation.id

        admitted = [
            result
            for result in await asyncio.gather(*(reserve_once() for _ in range(50)))
            if result is not None
        ]
        assert len(admitted) == 7
        async with UnitOfWork(database.session_factory) as uow:
            totals = (
                (
                    await uow.session.execute(
                        text(
                            """
                        SELECT reserved_amount
                        FROM finintel.budget_periods
                        WHERE id IN (:day_id, :month_id)
                        """
                        ),
                        {"day_id": day_id, "month_id": month_id},
                    )
                )
                .scalars()
                .all()
            )
        assert totals == [Decimal("7.00000000"), Decimal("7.00000000")]
    finally:
        await database.dispose()


def test_prompt_draft_creation_and_publication_are_serialized() -> None:
    asyncio.run(_check_prompt_publication())


async def _check_prompt_publication() -> None:
    database = _database()
    try:
        template_id = uuid.uuid4()
        async with UnitOfWork(database.session_factory) as uow:
            uow.session.add(
                PromptTemplate(
                    id=template_id,
                    code=f"TEST-{uuid.uuid4()}",
                    name="Concurrency test",
                    layer="task",
                )
            )
            await uow.commit()

        service = PromptVersionService()

        async def create_draft(index: int) -> uuid.UUID:
            async with UnitOfWork(database.session_factory) as uow:
                version = await service.create_draft(
                    uow.session,
                    template_id=template_id,
                    body=f"prompt revision {index}",
                    variables={},
                    output_schema={},
                )
                await uow.commit()
                return version.id

        version_ids = await asyncio.gather(*(create_draft(index) for index in range(5)))
        assert len(version_ids) == len(set(version_ids))

        async def publish(version_id: uuid.UUID) -> str:
            async with UnitOfWork(database.session_factory) as uow:
                await service.publish(
                    uow.session,
                    version_id=version_id,
                    expected_current_version_id=None,
                )
                await uow.commit()
                return "published"

        outcomes = await asyncio.gather(
            publish(version_ids[0]),
            publish(version_ids[1]),
            return_exceptions=True,
        )
        assert outcomes.count("published") == 1
        assert sum(isinstance(item, PromptVersionConflict) for item in outcomes) == 1

        async with UnitOfWork(database.session_factory) as uow:
            states = (
                (
                    await uow.session.execute(
                        text(
                            """
                        SELECT state
                        FROM finintel.prompt_versions
                        WHERE template_id = :template_id
                        """
                        ),
                        {"template_id": template_id},
                    )
                )
                .scalars()
                .all()
            )
        assert states.count("published") == 1
    finally:
        await database.dispose()


def test_budget_exhaustion_waits_only_the_paid_task() -> None:
    asyncio.run(_check_budget_exhaustion())


async def _check_budget_exhaustion() -> None:
    database = _database()
    try:
        day_id, month_id = await _budget_world(database, limit=Decimal("1"))
        paid_task_id = uuid.uuid4()
        capture_task_id = uuid.uuid4()
        async with UnitOfWork(database.session_factory) as uow:
            uow.session.add_all(
                [
                    Task(
                        id=paid_task_id,
                        kind="ai.summary",
                        state="RUNNING",
                        idempotency_key=f"paid-{uuid.uuid4()}",
                    ),
                    Task(
                        id=capture_task_id,
                        kind="capture.record",
                        state="RUNNING",
                        idempotency_key=f"capture-{uuid.uuid4()}",
                    ),
                ]
            )
            await uow.commit()

        provider = FakeProvider(estimate_amount=Decimal("2"))
        request = ProviderRequest(
            request_key=f"budget-wait-{uuid.uuid4()}",
            capability=Capability.CHAT,
            model_id="deepseek-flash",
            payload={},
        )
        result = await BudgetedCallRunner(database).execute(
            provider=provider,
            request=request,
            day_budget_id=day_id,
            month_budget_id=month_id,
            budget_currency="CNY",
            task_id=paid_task_id,
        )
        assert result is None
        assert provider.calls == []

        async with UnitOfWork(database.session_factory) as uow:
            capture = await uow.session.get(Task, capture_task_id)
            assert capture is not None
            capture.state = "SUCCESS"
            await uow.commit()

        async with UnitOfWork(database.session_factory) as uow:
            paid = await uow.session.get(Task, paid_task_id)
            capture = await uow.session.get(Task, capture_task_id)
            assert paid is not None
            assert capture is not None
            assert paid.state == "WAITING_BUDGET"
            assert capture.state == "SUCCESS"
    finally:
        await database.dispose()
