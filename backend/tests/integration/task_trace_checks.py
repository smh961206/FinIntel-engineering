"""在管理中心的临时 PG17 样本内验证任务追溯。"""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from finintel.db.invariants import append_domain_event
from finintel.db.models import (
    AgentPromptVersion,
    LiveSession,
    PromptTemplate,
    PromptVersion,
    Setting,
    Task,
    TaskAttempt,
    TaskDependency,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database
from finintel.runtime.api import build_task_router
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import InvalidTaskInput, TaskNotFound
from finintel.runtime.service import TaskRuntime
from finintel.runtime.task_trace import read_task_trace


async def check_trace(database: Database, task_id: UUID, run_id: UUID, simulated: UUID) -> None:
    original, rerun, hidden = uuid4(), uuid4(), uuid4()
    template, old = uuid4(), uuid4()
    async with database.session_factory.begin() as db:
        # 同一笔请求附加一条对账流水，验证不会多算调用或丢失原回执用量。
        reservation = await db.scalar(
            select(UsageLedger.reservation_id)
            .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
            .where(
                UsageReservation.agent_run_id == run_id,
                UsageLedger.usage["input_tokens"].astext == "42",
            )
        )
        assert reservation
        db.add(
            UsageLedger(
                reservation_id=reservation,
                entry_key=str(uuid4()),
                provider="fixture",
                native_amount=Decimal("0.01"),
                native_currency="CNY",
                budget_amount=Decimal("0.01"),
                budget_currency="CNY",
                fx_rate=Decimal("1"),
                pricing_snapshot={},
                usage={"real_supplier_spend": True},
                quality="reconciled",
            )
        )
        for key in (original, rerun, hidden):
            db.add(
                Task(
                    id=key,
                    kind="fixture",
                    state="SUCCESS",
                    idempotency_key=str(key),
                    rerun_of_task_id=task_id if key == rerun else None,
                )
            )
        db.add(PromptTemplate(id=template, code="PT-999", name="样本", layer="task"))
        await db.flush()
        task = await db.get(Task, task_id)
        assert task
        task.rerun_of_task_id = original
        db.add_all(
            [
                TaskDependency(task_id=task_id, depends_on_id=original),
                TaskDependency(task_id=rerun, depends_on_id=task_id),
                TaskDependency(task_id=task_id, depends_on_id=hidden),
                Setting(key=f"history.deleted.task.{hidden}", value={}),
                PromptVersion(
                    id=old, template_id=template, revision=1, state="retired", body="DO-NOT-RETURN"
                ),
                PromptVersion(template_id=template, revision=2, state="published", body="NEW"),
            ]
        )
        await db.flush()
        db.add(AgentPromptVersion(agent_run_id=run_id, prompt_version_id=old, position=0))

        start = datetime(2026, 1, 1, tzinfo=UTC)
        for n, offset in [(1, 3), (2, 10)]:
            db.add(
                TaskAttempt(
                    task_id=original,
                    attempt_no=n,
                    fence=n,
                    dispatch_generation=0,
                    state="FAILED" if n == 1 else "SUCCEEDED",
                    started_at=start + timedelta(seconds=offset),
                    ended_at=start + timedelta(seconds=offset + 2),
                )
            )
        for phase, n, offset in [
            ("WAITING_DEPENDENCY", 0, 0),
            ("QUEUED", 0, 1),
            ("QUEUED", 0, 2),
            ("RUNNING", 1, 3),
            ("RETRY_WAITING", 1, 5),
            ("QUEUED", 1, 8),
            ("RUNNING", 2, 10),
            ("SUCCESS", 2, 12),
        ]:
            event = await append_domain_event(
                db,
                topic="task.updated",
                object_id=original,
                payload={"state": phase, "attempt_no": n, "reason": "PRIVATE"},
            )
            event.created_at = start + timedelta(seconds=offset)

    async def allow() -> None:
        pass

    app = FastAPI()
    runtime = TaskRuntime(database, limits=load_runtime_config().queues.limits)
    app.include_router(build_task_router(runtime, require_session=allow, require_csrf=allow))
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        await _check_filters(database, client, task_id, old)
        history = f"/tasks/{original}/trace"
        response = await client.get(history, params={"section": "timeline", "limit": 4})
        assert response.status_code == 200
        assert "PRIVATE" not in response.text
        first = response.json()
        assert first["total_count"] == 7
        second = (
            await client.get(
                history, params={"section": "timeline", "cursor": first["next_cursor"]}
            )
        ).json()
        assert second["next_cursor"] is None
        assert [(x["state"], x["duration_ms"]) for x in first["items"] + second["items"]] == [
            ("WAITING_DEPENDENCY", 1000),
            ("QUEUED", 2000),
            ("RUNNING", 2000),
            ("RETRY_WAITING", 3000),
            ("QUEUED", 2000),
            ("RUNNING", 2000),
            ("SUCCESS", None),
        ]
        fallback = (
            await client.get(f"/tasks/{task_id}/trace", params={"section": "timeline"})
        ).json()
        assert fallback["items"][0]["attempt_no"] == 1
        assert all(x["duration_ms"] is None and x["recorded_at"] is None for x in fallback["items"])
        with pytest.raises(TaskNotFound):
            await read_task_trace(database, hidden, "timeline", 10, None)
        with pytest.raises(InvalidTaskInput):
            await read_task_trace(database, original, "timeline", 10, "bad")
        url = f"/tasks/{task_id}/trace"
        assert (await client.get(url, params={"section": "invalid"})).status_code == 422
        page = (await client.get(url, params={"section": "calls", "limit": 1})).json()
        assert page["total_count"] == 2
        assert page["next_cursor"]
        last = (
            await client.get(
                url, params={"section": "calls", "limit": 1, "cursor": page["next_cursor"]}
            )
        ).json()
        assert last["next_cursor"] is None
        calls = page["items"] + last["items"]
        assert {c["amount"] for c in calls} == {"0.00000001", "6.13345678"}
        assert next(c for c in calls if c["amount"] == "6.13345678")["input_tokens"] == 42
        assert {c["state"] for c in calls} == {"settled"}
        assert (await read_task_trace(database, simulated, "calls", 10, None)).total_count == 0
        result = await client.get(url, params={"section": "versions"})
        assert "DO-NOT-RETURN" not in result.text
        run = result.json()["items"][0]
        assert run["model_versions"] == ["model-2026"]
        assert run["runtime_revision"] == 7
        assert run["model_id"] == "frozen-model"
        assert run["prompts"] == [
            {"code": "PT-999", "template_id": str(template), "id": str(old), "revision": 1}
        ]
        historical = await read_task_trace(database, simulated, "versions", 10, None)
        assert historical.model_dump()["items"][0]["runtime_revision"] is None
        links = []
        cursor = None
        for _ in range(4):
            batch = await read_task_trace(database, task_id, "relations", 1, cursor)
            assert batch.total_count == 4
            links.extend(batch.model_dump(mode="json")["items"])
            cursor = batch.next_cursor
        assert cursor is None
        assert {link["relation"] for link in links} == {
            "upstream",
            "downstream",
            "original",
            "rerun",
        }
        assert {link["id"] for link in links} == {str(original), str(rerun)}
        with pytest.raises(TaskNotFound):
            await read_task_trace(database, hidden, "relations", 1, None)
        with pytest.raises(InvalidTaskInput):
            await read_task_trace(database, task_id, "calls", 1, "bad")


async def _check_filters(
    database: Database, client: httpx.AsyncClient, task_id: UUID, version: UUID
) -> None:
    start = datetime(2037, 2, 1, 16, tzinfo=UTC)
    end = start + timedelta(days=1)
    kind = f"fixture.filters.{uuid4().hex}"
    wanted: dict[str, UUID] = {}
    async with database.session_factory.begin() as db:
        live, account = (
            await db.execute(
                select(LiveSession.id, LiveSession.account_id)
                .join(Task, Task.content_id == LiveSession.content_id)
                .where(Task.id == task_id)
            )
        ).one()
        for state, reason, attention in (
            ("RETRY_WAITING", None, False),
            ("RETRY_WAITING", "unknown_external_side_effect", True),
            ("WAITING_AUTH", None, True),
            ("WAITING_BUDGET", None, True),
            ("WAITING_DEPENDENCY", None, False),
            ("FAILED", None, True),
            ("PARTIAL_SUCCESS", None, False),
            ("FAILED", "hidden", False),
            ("FAILED", "excluded_end", False),
        ):
            key = uuid4()
            db.add(
                Task(
                    id=key,
                    state=state,
                    kind=kind,
                    idempotency_key=str(key),
                    control_reason=reason,
                    created_at=end if reason == "excluded_end" else start,
                    updated_at=start + timedelta(seconds=len(wanted)),
                )
            )
            if reason == "hidden":
                db.add(Setting(key=f"history.deleted.task.{key}", value={}))
            if attention:
                wanted[state] = key
        await db.flush()
        # 旧尝试更长，最近一次仅 1.5 毫秒。真实零时长和没有执行时间必须分开。
        for state, number, micros in (
            ("FAILED", 1, 10_000_000),
            ("FAILED", 2, 1500),
            ("WAITING_AUTH", 1, 2000),
            ("WAITING_BUDGET", 1, 0),
        ):
            db.add(
                TaskAttempt(
                    task_id=wanted[state],
                    attempt_no=number,
                    fence=number,
                    dispatch_generation=0,
                    state="FAILED",
                    started_at=start,
                    ended_at=start + timedelta(microseconds=micros),
                )
            )

    # 同一真实调用多笔账单及对账调整，仅记一个任务。快照中的自由文本不作为登记模型。
    linked = {
        "include_summary": "true",
        "account_id": str(account),
        "live_session_id": str(live),
        "platform": "bilibili",
        "prompt_version_id": str(version),
        "model_id": "management-test-model",
        "billing_state": "settled",
    }
    response = await client.get("/tasks", params=linked)
    assert response.status_code == 200
    assert "DO-NOT-RETURN" not in response.text
    page = response.json()
    assert page["total_count"] == page["summary"]["active"] == 1
    assert [row["id"] for row in page["items"]] == [str(task_id)]
    for mismatch in (
        {"account_id": str(uuid4())},
        {"live_session_id": str(uuid4())},
        {"platform": "douyin"},
        {"model_id": "frozen-model"},
        {"billing_state": "unknown"},
        {"prompt_version_id": str(uuid4())},
    ):
        empty = (await client.get("/tasks", params=linked | mismatch)).json()
        assert empty["total_count"] == 0
        assert not empty["items"]
        assert not any(empty["summary"].values())

    scope = {
        "kind": kind,
        "include_summary": "true",
        "created_from": start.isoformat(),
        "created_before": end.isoformat(),
        "limit": "1",
        "focus": "attention",
    }
    # 同一创建时刻跨页按主键排序。焦点仅缩小列表，状态和时间范围同时缩小列表及摘要。
    found: list[str] = []
    params = scope
    for _ in range(len(wanted)):
        page = (await client.get("/tasks", params=params)).json()
        assert page["total_count"] == 4
        assert page["summary"] == {
            "active": 5,
            "waiting": 5,
            "attention": 4,
            "partial": 1,
            "archived": 0,
            "recovered": 0,
            "replaced": 0,
            "cancelled": 0,
            "unresolved": 1,
            # 一项未知副作用没有对应费用预留，只计其他待核，不推断欠费。
            "reconciling": 1,
            "billing_pending": 0,
            "delivered_pending": 0,
            "manually_closed": 0,
            "delivery_pending": 0,
            "other_pending": 1,
            "completed_today": 0,
        }
        (row,) = page["items"]
        found.append(row["id"])
        if not page["next_cursor"]:
            break
        params = scope | {"cursor": page["next_cursor"]}
    assert not page["next_cursor"]
    assert found == sorted(map(str, wanted.values()), reverse=True)
    for sort, order in (
        ("updated", ("FAILED", "WAITING_BUDGET", "WAITING_AUTH", "RETRY_WAITING")),
        ("state", ("FAILED", "WAITING_AUTH", "WAITING_BUDGET", "RETRY_WAITING")),
        ("duration", ("WAITING_AUTH", "FAILED", "WAITING_BUDGET", "RETRY_WAITING")),
    ):
        params = scope | {"sort": sort}
        elapsed = []
        for state in order:
            page = (await client.get("/tasks", params=params)).json()
            assert page["sort"] == sort
            assert page["total_count"] == page["summary"]["attention"] == 4
            (row,) = page["items"]
            assert row["id"] == str(wanted[state])
            elapsed.append(row.get("duration_ms"))
            params = params | {"cursor": page["next_cursor"]}
        assert not page["next_cursor"]
        if sort == "duration":
            assert elapsed == [2, 1, 0, None]

    # 本场只有一个校对任务有真实入账；模拟任务无可比金额。跨页不能因流水多次入账重计。
    cost_scope = {
        "live_session_id": str(live),
        "kind": "live_segment.correct",
        "sort": "cost",
        "limit": "1",
    }
    paid = (await client.get("/tasks", params=cost_scope)).json()
    assert paid["total_count"] == 2
    assert paid["items"][0]["id"] == str(task_id)
    assert paid["next_cursor"]
    missing = (
        await client.get("/tasks", params=cost_scope | {"cursor": paid["next_cursor"]})
    ).json()
    assert missing["items"][0]["id"] != str(task_id)
    assert not missing["items"][0]["context"]["bills"]
    assert not missing["next_cursor"]
    page = (
        await client.get("/tasks", params=scope | {"states": "WAITING_AUTH", "focus": "partial"})
    ).json()
    assert page["total_count"] == 0
    assert not page["items"]
    assert page["summary"]["attention"] == page["summary"]["active"] == 1
