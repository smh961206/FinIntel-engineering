"""M1-10：临时 PG17 上从直播跨页定位任务和预留。所有入账均为合成数据。"""

import asyncio
import hashlib
import os
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import create_live

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.service_admin import build_service_admin_router
from finintel.db.models import (
    AgentRun,
    ProviderConfig,
    Task,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.api import build_task_router, install_runtime_exception_handlers
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskRuntime

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]

STAMP = datetime(2020, 3, 1, 16, tzinfo=UTC)
KIND = "live_segment.correct"


def test_live_task_cost_pages_and_reservation_scope() -> None:
    asyncio.run(_scenario())


async def _scenario() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, live = await create_live(database)
        _, other, _ = await create_live(database)
        model = f"scope-{uuid4().hex}"
        # 故意让低价和未决任务的主键更大。若将零与空值混排，顺序必错。
        ids = sorted(uuid4() for _ in range(251))
        high, equal, zero, unresolved = ids[:50], ids[50:150], ids[150:200], ids[200:]
        expected = high[::-1] + equal[::-1] + zero[::-1] + unresolved[::-1]
        target = equal[49]  # 第三页首笔，由多次尝试、多笔预留和一次对账合计而成。
        reservations = sorted((uuid4() for _ in range(11)), reverse=True)
        amounts = dict.fromkeys(high, Decimal("1.00000001"))
        amounts.update(dict.fromkeys(equal, Decimal("1")))
        amounts.update(dict.fromkeys(zero, Decimal("0")))
        amounts.update(dict.fromkeys(unresolved, Decimal("9")))
        # 已入账部分仍可见，但存在未决预留就不能拿这部分金额参加排序。
        unsettled = {key: "submitted" if i % 2 else "unknown" for i, key in enumerate(unresolved)}
        await _seed(database, content, other, model, amounts, unsettled, target, reservations)

        async def allow() -> None:
            pass

        app = FastAPI()
        install_runtime_exception_handlers(app)
        runtime = TaskRuntime(database, limits=load_runtime_config().queues.limits)
        app.include_router(build_task_router(runtime, require_session=allow, require_csrf=allow))
        app.include_router(
            build_service_admin_router(
                database,
                lambda raw: hashlib.sha256(raw).hexdigest(),
                require_session=allow,
                require_csrf=allow,
            )
        )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            await _check_tasks(client, live, model, expected, amounts, unsettled)
            await _check_usage(client, target, reservations, high[0])
    finally:
        await database.dispose()


async def _seed(
    database: Database,
    content: UUID,
    other: UUID,
    model: str,
    amounts: dict[UUID, Decimal],
    unsettled: dict[UUID, str],
    target: UUID,
    reservations: list[UUID],
) -> None:
    budget = BudgetService(database, BudgetLimits(Decimal("1000"), Decimal("1000"), "CNY"))
    provider, alternate = uuid4(), uuid4()
    outside, split, waiting = uuid4(), uuid4(), uuid4()
    attempts: list[TaskAttempt] = []
    runs: list[AgentRun] = []
    requests: list[UsageReservation] = []
    entries: list[UsageLedger] = []
    async with database.session_factory.begin() as db:
        day, month = await budget._ensure_periods(db, at=STAMP)
        for key, name in ((provider, model), (alternate, model + "-other")):
            db.add(ProviderConfig(id=key, provider="deepseek", capability="chat", model_id=name))

        def attempt(task: UUID, number: int = 1, config: UUID = provider) -> UUID:
            attempt_id, run = uuid4(), uuid4()
            attempts.append(
                TaskAttempt(
                    id=attempt_id,
                    task_id=task,
                    dispatch_generation=0,
                    attempt_no=number,
                    fence=number,
                    state="SUCCEEDED",
                )
            )
            runs.append(
                AgentRun(
                    id=run,
                    task_attempt_id=attempt_id,
                    provider_config_id=config,
                    agent_kind="pipeline",
                    model_snapshot={},
                    input_manifest={},
                    state="SUCCEEDED",
                )
            )
            return run

        def reserve(run: UUID, key: UUID, state: str = "settled") -> None:
            requests.append(
                UsageReservation(
                    id=key,
                    request_key=str(key),
                    agent_run_id=run,
                    day_budget_id=day.id,
                    month_budget_id=month.id,
                    state=state,
                    estimated_amount=Decimal("10"),
                    created_at=STAMP,
                )
            )

        def charge(key: UUID, amount: Decimal, quality: str = "reported") -> None:
            entries.append(
                UsageLedger(
                    reservation_id=key,
                    entry_key=str(uuid4()),
                    provider="deepseek",
                    native_amount=amount,
                    native_currency="CNY",
                    budget_amount=amount,
                    budget_currency="CNY",
                    fx_rate=Decimal("1"),
                    pricing_snapshot={},
                    usage={"real_supplier_spend": True},
                    quality=quality,
                    created_at=STAMP,
                )
            )

        for key in [*amounts, outside, split, waiting]:
            db.add(
                Task(
                    id=key,
                    kind=KIND,
                    content_id=other if key == outside else content,
                    state="WAITING_AUTH" if key == waiting else "PARTIAL_SUCCESS",
                    idempotency_key=str(key),
                    created_at=STAMP,
                    updated_at=STAMP,
                )
            )
            run = attempt(key)
            if key == split:
                # 同任务分别命中模型和已结算状态，但没有同一次运行同时命中。
                reserve(run, uuid4(), "unknown")
                run = attempt(key, 2, alternate)
            if key == target:
                second = attempt(key, 2)
                for index, rid in enumerate(reservations):
                    reserve(run if index < 5 else second, rid)
                    charge(rid, Decimal("0.09"))
                charge(reservations[-1], Decimal("0.01"), "reconciled")
                continue
            rid = uuid4()
            reserve(run, rid)
            charge(rid, amounts.get(key, Decimal("10")))
            if key in unsettled:
                reserve(run, uuid4(), unsettled[key])
        await db.flush()
        for rows in (attempts, runs, requests, entries):
            db.add_all(rows)
            await db.flush()


async def _check_tasks(
    client: httpx.AsyncClient,
    live: UUID,
    model: str,
    expected: list[UUID],
    amounts: dict[UUID, Decimal],
    unsettled: dict[UUID, str],
) -> None:
    scope = {
        "live_session_id": str(live),
        "kind": KIND,
        "model_id": model,
        "billing_state": "settled",
        "include_summary": "true",
        "focus": "partial",
        "sort": "cost",
        "limit": "50",
    }
    params = scope
    for start in range(0, len(expected), 50):
        response = await client.get("/tasks", params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["sort"] == "cost"
        assert page["total_count"] == len(expected)
        assert page["summary"] == {
            "active": 1,
            "attention": 1 + len(unsettled),
            "archived": 0,
            "recovered": 0,
            "replaced": 0,
            "cancelled": 0,
            "unresolved": 0,
            "reconciling": len(unsettled),
            "billing_pending": len(unsettled),
            "delivered_pending": 0,
            "manually_closed": 0,
            "delivery_pending": 0,
            "other_pending": 0,
            "waiting": 1,
            "partial": len(expected),
            "completed_today": 0,
        }
        assert [UUID(row["id"]) for row in page["items"]] == expected[start : start + 50]
        for row in page["items"]:
            assert row["context"]["live_session_id"] == str(live)
            (bill,) = row["context"]["bills"]
            key = UUID(row["id"])
            assert Decimal(bill["amount"]) == amounts[key]
            assert bill["unknown"] is (unsettled.get(key) == "unknown")
            assert bill["pending"] is (unsettled.get(key) == "submitted")
        cursor = page["next_cursor"]
        if start + 50 >= len(expected):
            assert cursor is None
        else:
            assert cursor
            params = scope | {"cursor": cursor}
            if start == 0:
                wrong = await client.get("/tasks", params=params | {"sort": "updated"})
                assert wrong.status_code == 422
                assert wrong.json()["code"] == "INVALID_TASK_INPUT"


async def _check_usage(
    client: httpx.AsyncClient,
    target: UUID,
    reservations: list[UUID],
    other_task: UUID,
) -> None:
    url = "/external-services/usage"
    scope = {
        "q": f"{target} 校对 离线测试",
        "provider": "deepseek",
        "task_kind": KIND,
        "state": "settled",
        "date_from": "2020-03-02",
        "date_to": "2020-03-02",
        "limit": "10",
    }
    params = scope
    total = Decimal("0")
    for start in (0, 10):
        response = await client.get(url, params=params)
        assert response.status_code == 200, response.text
        page = response.json()
        assert page["total_count"] == len(reservations)
        assert [UUID(row["reservation_id"]) for row in page["items"]] == reservations[
            start : start + 10
        ]
        assert all(row["task_id"] == str(target) for row in page["items"])
        total += sum(Decimal(row["actual_amount"]) for row in page["items"])
        if start == 0:
            assert page["next_cursor"]
            params = scope | {"cursor": page["next_cursor"]}
        else:
            assert page["next_cursor"] is None
    assert total == Decimal("1")
    last = reservations[-1]
    for query in (f"{other_task} {last} 校对", f"{target} {last} 不存在的关键词"):
        empty = await client.get(url, params=scope | {"q": query})
        assert empty.status_code == 200
        assert empty.json()["total_count"] == 0
        assert not empty.json()["items"]
    match = await client.get(url, params=scope | {"q": f"{target} {last} 校对"})
    assert match.status_code == 200
    assert match.json()["total_count"] == 1
    (record,) = match.json()["items"]
    assert record["task_id"] == str(target)
    assert record["reservation_id"] == str(last)
    assert Decimal(record["actual_amount"]) == Decimal("0.10")
