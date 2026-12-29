"""Temporary PG17: external service policy publication and real-adapter admission (no network)."""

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
from sqlalchemy import select
from task_trace_checks import check_trace

from finintel.ai.budget import BudgetLimits, BudgetReservation, BudgetService, BudgetWaiting
from finintel.ai.service_admin import build_service_admin_router, scene_spend
from finintel.ai.service_policy import external_admission
from finintel.db.models import (
    AgentRun,
    BudgetPeriod,
    Document,
    DocumentVersion,
    LiveSession,
    Notification,
    ProviderConfig,
    Report,
    Setting,
    Task,
    TaskAttempt,
    ToolCall,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.notice_api import _views
from finintel.runtime.task_context import read_task_bills, read_task_contexts
from finintel.runtime.task_trace import read_task_trace

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_external_service_policy_publish_and_admission() -> None:
    asyncio.run(scenario())


async def scenario() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    second = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    actor, content, live = await create_live(database)
    _another, other_content, other_live = await create_live(database)
    real_id, fake_id, asr_id = uuid4(), uuid4(), uuid4()
    task_ids: dict[UUID, UUID] = {}
    async with database.session_factory.begin() as db:
        db.add_all(
            [
                ProviderConfig(
                    id=real_id,
                    provider="deepseek",
                    capability="chat",
                    model_id="management-test-model",
                    config={"price_version": "fixture", "secret": "DO-NOT-RETURN"},
                ),
                ProviderConfig(
                    id=fake_id, provider="fake", capability="chat", model_id="management-test-fake"
                ),
                ProviderConfig(
                    id=asr_id,
                    provider="deepseek",
                    capability="asr",
                    model_id="management-asr-fixture",
                ),
            ]
        )
        await db.flush()

        async def run_for(
            provider_id: UUID | None,
            content_id: UUID,
            *,
            snapshot: dict[str, object] | None = None,
            kind: str = "live_segment.correct",
        ) -> UUID:
            task_id, attempt_id, run_id = uuid4(), uuid4(), uuid4()
            db.add(
                Task(
                    id=task_id,
                    kind=kind,
                    content_id=content_id,
                    state="PENDING",
                    idempotency_key=str(task_id),
                )
            )
            await db.flush()
            db.add(
                TaskAttempt(
                    id=attempt_id,
                    task_id=task_id,
                    dispatch_generation=0,
                    attempt_no=1,
                    fence=1,
                    state="SUCCEEDED",
                )
            )
            await db.flush()
            db.add(
                AgentRun(
                    id=run_id,
                    provider_config_id=provider_id,
                    task_attempt_id=attempt_id,
                    agent_kind="pipeline",
                    model_snapshot=snapshot or {},
                    input_manifest={},
                    state="RUNNING",
                )
            )
            await db.flush()
            task_ids[run_id] = task_id
            return run_id

        real_run = await run_for(
            real_id,
            content,
            snapshot={
                "model_id": "frozen-model",
                "runtime_revision": 7,
                "private": "DO-NOT-RETURN",
            },
        )
        other_run = await run_for(real_id, other_content)
        fake_run = await run_for(fake_id, content)
        legacy_asr = await run_for(
            None,
            content,
            kind="live_segment.asr",
            snapshot={
                "provider": "deepseek",
                "model_id": "management-asr-fixture",
                "provider_config_id": str(asr_id),
                "simulated": False,
            },
        )
        unregistered_asr = await run_for(
            None,
            content,
            kind="live_segment.asr",
            snapshot={
                "provider": "deepseek",
                "model_id": "management-asr-fixture",
                "provider_config_id": "invalid",
                "simulated": False,
            },
        )
    app = FastAPI()

    async def allow() -> None:
        pass

    app.include_router(
        build_service_admin_router(
            database,
            lambda raw: hashlib.sha256(raw).hexdigest(),
            require_session=allow,
            require_csrf=allow,
        )
    )
    budgets = BudgetService(database, BudgetLimits(Decimal("2"), Decimal("4"), "CNY"))
    budgets2 = BudgetService(second, BudgetLimits(Decimal("2"), Decimal("4"), "CNY"))
    moment = datetime(2037, 2, 1, 8, tzinfo=UTC)

    async def reserve(
        run: UUID, amount: str = "0.1", budget: BudgetService = budgets
    ) -> BudgetReservation | BudgetWaiting:
        return await budget.reserve(
            request_key=str(uuid4()), amount=Decimal(amount), agent_run_id=run, at=moment
        )

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            state = await client.get("/external-services")
            assert state.status_code == 200
            assert "DO-NOT-RETURN" not in state.text
            assert str(fake_id) not in state.text
            catalog = {item["key"]: item for item in state.json()["catalog"]}
            assert set(catalog) == {
                "deepseek.asr",
                "deepseek.flash",
                "deepseek.pro",
                "deepseek.search",
                "deepseek.fetch",
                "deepseek.ocr",
                "hithink.financial",
                "tushare.financial",
                "longbridge.financial",
            }
            assert str(asr_id) in catalog["deepseek.asr"]["registration_ids"]
            assert not catalog["deepseek.search"]["registered_active"]
            assert catalog["hithink.financial"]["source_selected"] is True
            assert catalog["tushare.financial"]["source_selected"] is False
            assert state.json()["a_share_provider"] == "hithink"
            initial = state.json()["published"]
            assert initial["revision"] == 0
            assert (await client.get("/external-services/versions")).json()["items"][0][
                "revision"
            ] == 0
            policy = initial["policy"]

            async def publish(
                revision: int, value: dict[str, object], key: str | None = None
            ) -> httpx.Response:
                return await client.post(
                    "/external-services/versions",
                    json={"base_revision": revision, "policy": value},
                    headers={"Idempotency-Key": key or str(uuid4())},
                )

            for invalid in (None, "disabled", ["hithink", "tushare"]):
                assert (await publish(0, {"a_share_provider": invalid})).status_code == 422
            assert (
                await publish(0, {"disabled_service_keys": ["hithink.financial"]})
            ).status_code == 422
            scenes = {s["code"]: s for s in state.json()["scenes"]}
            route = {**scenes["PT-025"]["defaults"], "model": "pro", "thinking": True}
            for code in ("PT-012", "PT-999"):
                assert (await publish(0, {"routes": {code: route}})).status_code == 422
            assert (await publish(0, {"routes": {"PT-025": route}})).status_code == 409
            route["model"] = "flash"
            assert (
                await publish(0, {"routes": {"PT-025": {**route, "auto_apply": False}}})
            ).status_code == 422
            assert (
                await publish(
                    0,
                    {
                        "routes": {
                            "PT-010": {
                                **scenes["PT-010"]["defaults"],
                                "adaptive_pages": True,
                            }
                        }
                    },
                )
            ).status_code == 422
            summary = {**scenes["PT-010"]["defaults"], "model": "flash"}
            assert set(summary.pop("profiles")) == {
                "chapter_page",
                "chapter_merge",
                "overview",
                "detail",
            }
            profiles = {
                key: {**summary, "max_tokens": 3000 + i}
                for i, key in enumerate(("chapter_page", "chapter_merge", "overview", "detail"))
            }
            summary["profiles"] = profiles
            profiles["detail"]["model"] = "pro"
            assert (await publish(0, {"routes": {"PT-010": summary}})).status_code == 409
            profiles["detail"]["model"] = "flash"
            disabled = {
                "routes": {"PT-025": route, "PT-010": summary},
                "a_share_provider": "tushare",
                **policy,
                "disabled_provider_ids": [str(real_id)],
                "disabled_service_keys": ["deepseek.asr"],
            }
            key = str(uuid4())
            first = await publish(0, disabled, key)
            assert first.status_code == 200
            assert first.json()["policy"]["routes"]["PT-025"] == route
            assert first.json()["policy"]["routes"]["PT-010"] == summary
            assert (await publish(0, disabled, key)).json() == first.json()
            assert (await publish(0, policy, key)).status_code == 409
            assert (await publish(0, policy)).status_code == 409
            changed = (await client.get("/external-services")).json()
            assert changed["a_share_provider"] == "tushare"
            assert [item["provider"] for item in changed["catalog"] if item["source_selected"]] == [
                "tushare"
            ]
            published_policy = first.json()["policy"]
            assert published_policy["disabled_provider_ids"] == []
            assert published_policy["disabled_service_keys"] == []
            assert published_policy["scope"] == "authorized"
            allowed = await reserve(real_run)
            assert isinstance(allowed, BudgetReservation)
            await budgets.release_before_send(allowed.id)
            legacy_allowed = await reserve(legacy_asr)
            assert isinstance(legacy_allowed, BudgetReservation)
            await budgets.release_before_send(legacy_allowed.id)
            unregistered = await reserve(unregistered_asr)
            assert isinstance(unregistered, BudgetWaiting)
            assert unregistered.reason == "external_provider_unregistered"
            simulated = await reserve(fake_run)
            assert isinstance(simulated, BudgetReservation)
            await budgets.release_before_send(simulated.id)
            assert (
                await publish(
                    1,
                    {
                        **policy,
                        "scope": "creators",
                        "scope_ids": [str(actor)],
                        "daily_limit": "0.2",
                        "monthly_limit": "0.3",
                    },
                )
            ).status_code == 200
            scoped = (await client.get("/external-services")).json()["published"]["policy"]
            assert scoped["scope"] == "authorized"
            assert scoped["scope_ids"] == []
            unscoped = await reserve(other_run)
            assert isinstance(unscoped, BudgetReservation)
            await budgets.release_before_send(unscoped.id)
            outcomes = await asyncio.gather(
                *(reserve(real_run, "0.1", budgets if i % 2 else budgets2) for i in range(5))
            )
            accepted = [item for item in outcomes if isinstance(item, BudgetReservation)]
            assert len(accepted) == 5
            for item in accepted:
                await budgets.release_before_send(item.id)
            assert (
                await publish(2, {**policy, "scope": "sessions", "scope_ids": [str(live)]})
            ).status_code == 200
            assert isinstance(await reserve(real_run), BudgetReservation)
            session_allowed = await reserve(other_run)
            assert isinstance(session_allowed, BudgetReservation)
            await budgets.release_before_send(session_allowed.id)
            assert (
                await publish(3, {**policy, "scope": "sessions", "scope_ids": [str(uuid4())]})
            ).status_code == 422
            assert (await publish(3, {**policy, "paused": True})).status_code == 200
            paused = await reserve(real_run)
            assert isinstance(paused, BudgetReservation)
            await budgets.release_before_send(paused.id)
            assert (await publish(4, policy)).status_code == 200
            assert isinstance(await reserve(other_run), BudgetReservation)
            entries = (await client.get("/external-services/versions")).json()["items"]
            assert [item["revision"] for item in entries] == [5, 4, 3, 2, 1, 0]
            assert (await client.get("/external-services")).json()["published"]["revision"] == 5
            published = await asyncio.gather(
                publish(5, {**policy, "paused": True}),
                publish(5, {**policy, "monthly_limit": "1"}),
            )
            assert sorted(item.status_code for item in published) == [200, 409]
            assert (await publish(6, policy)).status_code == 200
            assert (await client.get("/external-services")).json()["a_share_provider"] == "tushare"
            draft = await client.post(
                "/external-services/drafts",
                json={"base_revision": 7, "policy": {**policy, "a_share_provider": "hithink"}},
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert draft.status_code == 200
            assert draft.json()["state"] == "draft"
            assert (await client.get("/external-services")).json()["a_share_provider"] == "tushare"
            discarded = await client.post(
                f"/external-services/drafts/{draft.json()['revision']}/discard",
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert discarded.status_code == 200
            assert (
                await client.post(
                    f"/external-services/drafts/{draft.json()['revision']}/publish",
                    headers={"Idempotency-Key": str(uuid4())},
                )
            ).status_code == 409
            history = (await client.get("/external-services/versions")).json()["items"]
            discarded_rows = [item for item in history if item["state"] == "discarded"]
            assert [item["revision"] for item in discarded_rows] == [draft.json()["revision"]]
            finance_id, finance_run = uuid4(), uuid4()
            async with database.session_factory.begin() as db:
                db.add(
                    ProviderConfig(
                        id=finance_id,
                        provider="tushare",
                        capability="financial",
                        model_id="fixture",
                    )
                )
                await db.flush()
                db.add(
                    AgentRun(
                        id=finance_run,
                        provider_config_id=finance_id,
                        agent_kind="pipeline",
                        model_snapshot={"provider": "tushare"},
                        input_manifest={},
                        state="RUNNING",
                    )
                )
            switch: dict[str, object] = {"a_share_provider": "hithink"}
            assert (await publish(7, switch)).status_code == 409
            async with database.session_factory.begin() as db:
                admission = await external_admission(db, finance_run)
                assert admission
                assert admission.blocked_reason is None
                run = await db.get(AgentRun, finance_run)
                assert run
                run.finished_at = datetime.now(UTC)
                run.state = "SUCCEEDED"
            assert (await publish(7, switch)).status_code == 200
            async with database.session() as db:
                admission = await external_admission(db, finance_run)
                assert admission
                assert admission.blocked_reason == "external_a_share_source_mismatch"
            current_revision = (await client.get("/external-services")).json()["published"][
                "revision"
            ]
            ready = await client.post(
                "/external-services/drafts",
                json={
                    "base_revision": current_revision,
                    "policy": {**policy, "a_share_provider": "tushare"},
                },
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert ready.status_code == 200
            published_draft = await client.post(
                f"/external-services/drafts/{ready.json()['revision']}/publish",
                headers={"Idempotency-Key": str(uuid4())},
            )
            assert published_draft.status_code == 200
            assert (await client.get("/external-services")).json()["a_share_provider"] == "tushare"
            legacy_reservation = await reserve(legacy_asr)
            assert isinstance(legacy_reservation, BudgetReservation)
            usage = (await client.get("/external-services/usage?limit=100")).json()["items"]
            assert any(
                item["reservation_id"] == str(legacy_reservation.id)
                and item["model_id"] == "management-asr-fixture"
                for item in usage
            )
            assert any(
                item["reservation_id"] == str(legacy_reservation.id)
                and item["task_id"] == str(task_ids[legacy_asr])
                and item["task_kind"] == "live_segment.asr"
                for item in usage
            )
            async with database.session() as db:
                assert (
                    await db.scalar(
                        select(UsageReservation.id).where(UsageReservation.agent_run_id == real_run)
                    )
                    is not None
                )
                assert await db.get(LiveSession, other_live) is not None
            # 旧版本未设额度、发布低额度、全局暂停都不能阻止记账。
            budgets.account_mode = budgets2.account_mode = True
            large = await reserve(real_run, "6")
            assert isinstance(large, BudgetReservation)
            before = await budgets.snapshot(at=moment)
            assert before.day_reserved >= 6
            current_revision = (await client.get("/external-services")).json()["published"][
                "revision"
            ]
            assert (
                await publish(
                    current_revision,
                    {**policy, "daily_limit": "0", "monthly_limit": "0", "paused": True},
                )
            ).status_code == 200
            pending = await reserve(real_run, "0.01", budgets2)
            assert isinstance(pending, BudgetReservation)
            after = await budgets2.snapshot(at=moment)
            assert after.day_reserved == before.day_reserved + Decimal("0.01")
            assert after.month_reserved == before.month_reserved + Decimal("0.01")
            initial = (await client.get("/external-services")).json()["budget"]
            for entry, is_simulation in [(large, False), (legacy_reservation, True)]:
                await budgets.mark_submitted(entry.id)
                await budgets.settle(
                    entry.id,
                    actual_amount=Decimal("6.12345678"),
                    provider="fixture",
                    provider_request_id=None,
                    pricing_snapshot={"price_version": "last-price", "secret": "DO-NOT-RETURN"},
                    usage={
                        "input_tokens": 42,
                        "output_tokens": 8,
                        "cache_hit_input_tokens": 10,
                        "model_version": "model-2026",
                    },
                    simulated=is_simulation,
                )
            overview = (await client.get("/external-services")).json()
            invoice = overview["budget"]
            assert overview["as_of"]
            assert overview["pending_calls"] > 0
            assert overview["unknown_calls"] == 0
            assert not any(row["last_success_at"] for row in overview["activity"])
            for period in overview["settlements"]:
                if period["currency"] == invoice["currency"]:
                    assert period["amount"] == invoice[period["period"] + "_spent"]
                    assert Decimal(period["amount"]) == sum(
                        Decimal(source["amount"]) for source in period["cost_sources"]
                    )
            for key in ("day_spent", "month_spent"):
                assert Decimal(invoice[key]) == Decimal(initial[key]) + Decimal("6.12345678")
            for key in ("day_tokens", "month_tokens"):
                assert invoice[key] == (initial[key] or 0) + 50
            async with database.session_factory() as db:
                tasks = list(await db.scalars(select(Task).where(Task.id.in_(task_ids.values()))))
                contexts = await read_task_contexts(db, tasks)
                billed = contexts[task_ids[real_run]].bills
                assert len(billed) == 1
                assert billed[0].amount == "6.12345678"
                assert billed[0].tokens == 50
                assert billed[0].audio_seconds is None
                assert not billed[0].pending
                assert not billed[0].unknown
                assert not contexts[task_ids[legacy_asr]].bills
                assert not contexts[task_ids[fake_run]].bills
                await budgets2.mark_submitted(pending.id)
                details = await read_task_contexts(db, tasks, detail=True)
                assert details[task_ids[real_run]].bills[0].pending
                await budgets2.mark_unknown(pending.id)
                details = await read_task_contexts(db, tasks, detail=True)
                bill = details[task_ids[real_run]].bills[0]
                assert bill.unknown
                assert not bill.pending
                assert bill.amount == "6.12345678"
                trace = await read_task_trace(database, task_ids[real_run], "calls", 10, None)
                assert trace.total_count == 2
                assert any(
                    item["state"] == "unknown" and item["amount"] is None
                    for item in trace.model_dump()["items"]
                )
                await budgets2.reconcile_unknown(
                    pending.id,
                    actual_amount=Decimal("0.00000001"),
                    provider="fixture",
                    provider_request_id=None,
                    pricing_snapshot={},
                    usage={"audio_seconds": "61.125", "input_tokens": 0, "output_tokens": 0},
                    simulated=False,
                )
                details = await read_task_contexts(db, tasks, detail=True)
                bill = details[task_ids[real_run]].bills[0]
                assert not bill.unknown
                assert bill.amount == "6.12345679"
                assert bill.tokens == 50
                assert bill.audio_seconds == Decimal("61.125")
            await check_trace(database, task_ids[real_run], real_run, task_ids[legacy_asr])
            records = (await client.get("/external-services/usage?limit=100")).json()["items"]
            rows_by_id = {row["reservation_id"]: row for row in records}
            assert rows_by_id[str(large.id)]["tokens"] == 50
            row = rows_by_id[str(large.id)]
            assert row["price_versions"] == ["last-price"]
            assert row["live_session_id"] == str(live)
            assert row["attempt_no"] == 1
            assert row["runtime_revision"] == 7
            assert row["model_id"] == "frozen-model"
            assert row["settled_at"]
            assert row["cache_hit_tokens"] == 10
            assert row["cache_miss_tokens"] is None
            assert "DO-NOT-RETURN" not in str(row)
            assert rows_by_id[str(pending.id)]["audio_seconds"] == "61.125"
            assert all(
                row["reservation_id"] not in {str(legacy_reservation.id), str(simulated.id)}
                for row in records
            )
            # 统一时间戳以验证同一微秒多条记录的分页顺序，北京时间零点按自然日归属。
            start = datetime(2037, 2, 1, 16, tzinfo=UTC)
            ids = {uuid4() for _ in range(53)}
            async with database.session_factory.begin() as db:
                template = await db.get(UsageReservation, large.id)
                assert template
                for record_id in ids:
                    db.add(
                        UsageReservation(
                            id=record_id,
                            request_key=str(record_id),
                            agent_run_id=real_run,
                            day_budget_id=template.day_budget_id,
                            month_budget_id=template.month_budget_id,
                            state="released",
                            estimated_amount=Decimal("0.01"),
                            created_at=start,
                        )
                    )
            params = {
                "date_from": "2037-02-02",
                "date_to": "2037-02-02",
                "task_kind": "live_segment.correct",
                "provider": "deepseek",
                "state": "released",
                "q": "校对 离线测试",
                "limit": "10",
            }
            url = "/external-services/usage"
            found: list[UUID] = []
            for _ in range(6):
                response = await client.get(url, params=params)
                assert response.status_code == 200, response.text
                page = response.json()
                assert page["total_count"] == 53
                if not found:
                    (total,) = page["totals"]
                    assert total["calls"] == 53
                    assert total["amount"] is None
                else:
                    assert not page["totals"]
                found.extend(UUID(x["reservation_id"]) for x in page["items"])
                params["cursor"] = page["next_cursor"]
            assert page["next_cursor"] is None
            assert found == sorted(ids, reverse=True)
            del params["cursor"]
            by_stage = await client.get(url, params={**params, "group_by": "stage"})
            (group,) = by_stage.json()["groups"]
            exact = {
                "stage": group["group_id"],
                "purpose": group["purpose"],
                "currency": group["currency"],
            }
            scope_params = {**params, **exact, "group_by": "day"}
            first_page = (await client.get(url, params=scope_params)).json()
            assert first_page["total_count"] == first_page["groups"][0]["calls"] == 53
            second_page = (
                await client.get(url, params={**scope_params, "cursor": first_page["next_cursor"]})
            ).json()
            assert second_page["total_count"] == 53
            assert not second_page["totals"]
            assert not second_page["groups"]
            two_pages = first_page["items"] + second_page["items"]
            assert [UUID(x["reservation_id"]) for x in two_pages] == found[:20]

            for other in (
                {"stage": "live.summary"},
                {"purpose": "evaluation"},
                {"currency": "EUR"},
            ):
                checked = await client.get(url, params={**params, **exact, **other})
                assert checked.json()["total_count"] == 0
            trend = await client.get(url, params={**params, "group_by": "day"})
            (midnight,) = trend.json()["groups"]
            assert midnight["group_id"] == midnight["group_name"] == "2037-02-02"
            assert midnight["calls"] == 53
            assert midnight["amount"] is None
            for query, count in ((task_ids[real_run], 53), (found[0], 1), (uuid4(), 0)):
                filtered = await client.get(url, params={**params, "q": str(query)})
                assert filtered.status_code == 200
                assert filtered.json()["total_count"] == count
                if count == 1:
                    assert filtered.json()["items"][0]["reservation_id"] == str(query)
            grouped = await client.get(
                url,
                params={**params, "task_kind": "live_segment.correct,live.summary"},
            )
            assert grouped.status_code == 200, grouped.text
            assert grouped.json()["total_count"] == 53
            for patch in (
                {"date_from": "2037-02-01", "date_to": "2037-02-01"},
                {"provider": "fake"},
                {"state": "unknown"},
                {"task_kind": "live.summary"},
                {"q": "%"},
            ):
                assert (await client.get(url, params={**params, **patch})).json()[
                    "total_count"
                ] == 0
            for patch in (
                {"cursor": "bad"},
                {"group_by": "sql"},
                {"stage": ""},
                {"purpose": "fake"},
                {"currency": "cny"},
                {"task_id": "bad"},
                {"limit": "101"},
                {"date_to": "2037-01-01"},
                {"state": "bad"},
            ):
                assert (await client.get(url, params={**params, **patch})).status_code == 422
            state_before_rollback = (await client.get("/external-services")).json()
            current = state_before_rollback["published"]
            history = (await client.get("/external-services/versions")).json()["items"]
            target = max(
                (item for item in history if item["state"] == "retired"),
                key=lambda item: item["revision"],
            )
            rollback_key = str(uuid4())
            rollback_body = {
                "expected_published_revision": current["revision"],
                "reason": "恢复上一发布策略",
            }
            restored = await client.post(
                f"/external-services/versions/{target['revision']}/rollback",
                json=rollback_body,
                headers={"Idempotency-Key": rollback_key},
            )
            assert restored.status_code == 200
            assert restored.json()["revision"] == current["revision"] + 1
            assert restored.json()["policy"] == target["policy"]
            assert (
                await client.post(
                    f"/external-services/versions/{target['revision']}/rollback",
                    json=rollback_body,
                    headers={"Idempotency-Key": rollback_key},
                )
            ).json() == restored.json()
            assert (
                await client.post(
                    f"/external-services/versions/{target['revision']}/rollback",
                    json={**rollback_body, "reason": "另一个原因"},
                    headers={"Idempotency-Key": rollback_key},
                )
            ).status_code == 409
            assert (
                await client.post(
                    f"/external-services/versions/{restored.json()['revision']}/rollback",
                    json={
                        "expected_published_revision": restored.json()["revision"],
                        "reason": "不能回滚当前发布版",
                    },
                    headers={"Idempotency-Key": str(uuid4())},
                )
            ).status_code == 409
            await check_charge_sources(
                database, client, real_run, task_ids[real_run], large.id, simulated.id
            )
            await check_evaluation_and_currency(database, client, real_id, large.id)
    finally:
        await database.dispose()
        await second.dispose()


async def check_charge_sources(
    database: Database,
    client: httpx.AsyncClient,
    run_id: UUID,
    task_id: UUID,
    billed_id: UUID,
    fake_id: UUID,
) -> None:
    """同任务两笔待确认、工具预留与多来源混合，不能混用定位与金额。"""
    first, second, settled = uuid4(), uuid4(), uuid4()
    async with database.session_factory.begin() as db:
        template = await db.get(UsageReservation, billed_id)
        run = await db.get(AgentRun, run_id)
        assert template
        assert run
        run.agent_kind = "PT-302"
        tool = ToolCall(
            id=uuid4(),
            agent_run_id=run_id,
            call_no=302,
            tool_name="fixture-tool",
            tool_version="1",
            arguments={},
            state="SUCCESS",
        )
        db.add(tool)
        await db.flush()
        for rid in (first, second, settled):
            db.add(
                UsageReservation(
                    id=rid,
                    agent_run_id=run_id if rid == first else None,
                    tool_call_id=tool.id if rid != first else None,
                    request_key=str(rid),
                    day_budget_id=template.day_budget_id,
                    month_budget_id=template.month_budget_id,
                    estimated_amount=Decimal("0.12"),
                    state="settled" if rid == settled else "unknown",
                )
            )
        await db.flush()
        for quality, value, basis in (
            ("reconciled", "0.12", "reserved_upper_bound"),
            ("reconciled", "-0.01", "adjustment"),
            ("reported", "0.02", "usage"),
            ("estimated", "0", "price"),
        ):
            db.add(
                UsageLedger(
                    reservation_id=settled,
                    entry_key=str(uuid4()),
                    provider="deepseek",
                    native_amount=Decimal(value),
                    native_currency="CNY",
                    budget_amount=Decimal(value),
                    budget_currency="CNY",
                    fx_rate=1,
                    quality=quality,
                    pricing_snapshot={},
                    usage={"real_supplier_spend": True, "basis": basis},
                )
            )

    def notice(key: UUID | str | None, target: UUID = task_id) -> Notification:
        return Notification(
            id=uuid4(),
            title="费用",
            body="待核对",
            severity="critical",
            reason="BILLING_UNKNOWN",
            target="billing",
            object_id=target,
            revision=1,
            occurrences=1,
            incident_key=f"pipeline.billing.{key}" if key is not None else None,
            created_at=datetime.now(UTC),
            last_seen_at=datetime.now(UTC),
        )

    expected = [
        {"source": "manual_upper_bound", "amount": "0.12000000"},
        {"source": "estimated", "amount": "0.00000000"},
        {"source": "reported", "amount": "0.02000000"},
        {"source": "reconciled", "amount": "-0.01000000"},
    ]
    async with database.session() as db:
        views = await _views(
            db,
            [
                notice(first),
                notice(second),
                notice(None),
                notice("bad"),
                notice(first, uuid4()),
                notice(uuid4()),
                notice(fake_id),
                notice(None, uuid4()),
            ],
        )
        assert [item.reservation_id for item in views[:3]] == [first, second, None]
        assert all(item.object_id == task_id for item in views[:3])
        assert all(item.reservation_id is None and item.object_id is None for item in views[3:])
        task = await db.get(Task, task_id)
        assert task
        (bill,) = (await read_task_bills(db, [task]))[task_id]
        assert bill.unknown
        assert bill.estimated
        # check_trace 另向首笔写入了 0.01 元调整。
        assert Decimal(bill.amount or "0") == Decimal("6.13345679") + Decimal("0.13")
        assert bill.amount is not None
        assert bill.cost_sources[0].model_dump() == expected[0]
        assert sum(Decimal(item.amount) for item in bill.cost_sources) == Decimal(bill.amount)
        (scene,) = [s for s in await scene_spend(db) if s.code == "PT-302"]
        assert scene.calls == 1
        assert scene.model_dump()["cost_sources"] == expected
    calls = await read_task_trace(database, task_id, "calls", 50, None)
    (call,) = [item for item in calls.model_dump()["items"] if item["id"] == settled]
    assert call["estimated"]
    assert call["cost_sources"] == expected
    assert call["tool"] == "fixture-tool"
    for rid in (first, second, settled):
        data = (await client.get("/external-services/usage", params={"q": str(rid)})).json()
        assert data["total_count"] == 1
        (item,) = data["items"]
        assert item["task_id"] == str(task_id)
        assert item["reservation_id"] == str(rid)
        assert item["cost_sources"] == (expected if rid == settled else [])
        (total,) = data["totals"]
        assert total["cost_sources"] == item["cost_sources"]
        assert total["calls"] == 1
        assert total["amount"] == ("0.13000000" if rid == settled else None)
        assert total["unknown"] == (0 if rid == settled else 1)

    overview = (await client.get("/external-services")).json()
    assert overview["unknown_calls"] == 2
    assert sum(row["unknown"] for row in overview["activity"]) == 2
    assert all(row["last_success_at"] is None for row in overview["activity"])
    for group in ("model", "creator", "content", "stage", "attempt"):
        result = (
            await client.get(
                "/external-services/usage",
                params={
                    "task_id": str(task_id),
                    "group_by": group,
                    "limit": 1,
                },
            )
        ).json()
        (summary,) = result["totals"]
        assert summary["calls"] == result["total_count"] > len(result["items"])
        assert summary["purpose"] == "business"
        assert summary["amount"] == bill.amount
        assert summary["unknown"] == 2
        assert summary["cache_hit_tokens"] == 10
        assert sum(Decimal(part["amount"]) for part in result["groups"]) == Decimal(bill.amount)
        assert result["groups"][0]["group_name"]
        assert not result["groups_truncated"]
    await check_hourly_cost(database, client, task_id, settled)
    mismatch = await client.get(
        "/external-services/usage",
        params={
            "task_id": str(uuid4()),
            "reservation_id": str(first),
        },
    )
    assert mismatch.json()["total_count"] == 0
    assert not mismatch.json()["totals"]

    async with database.session_factory.begin() as db:
        db.add(Setting(key=f"history.deleted.task.{task_id}", value={}))
    for key in (task_id, second):
        data = (
            await client.get("/external-services/usage", params={"q": str(key), "limit": 100})
        ).json()
        (item,) = [i for i in data["items"] if i["reservation_id"] == str(second)]
        assert item["task_id"] is None
        assert item["task_kind"] is None
        assert item["task_stage"] is None
        assert item["creator_name"] is None
        assert item["content_title"] is None
        assert item["live_session_id"] is None
        assert item["live_started_at"] is None
        assert item["attempt_no"] is None
        assert item["state"] == "unknown"
    for stage, count in [("unassigned", 1), ("live_segment.correct", 0)]:
        scoped = await client.get(
            "/external-services/usage",
            params={"reservation_id": str(second), "stage": stage},
        )
        assert scoped.json()["total_count"] == count
    hidden = (
        await client.get(
            "/external-services/usage",
            params={
                "reservation_id": str(second),
                "group_by": "creator",
            },
        )
    ).json()
    assert hidden["groups"][0]["group_name"] is None
    assert hidden["groups"][0]["group_id"] is None
    hidden_task = await client.get("/external-services/usage", params={"task_id": str(task_id)})
    assert hidden_task.json()["total_count"] == 0
    async with database.session() as db:
        (view,) = await _views(db, [notice(second)])
        assert view.reservation_id == second


async def check_evaluation_and_currency(
    database: Database, client: httpx.AsyncClient, provider_id: UUID, template_id: UUID
) -> None:
    """同一供应商的不同用途、币种和同一次预留的调整不得相互污染。"""
    finished = datetime.now(UTC)
    async with database.session_factory.begin() as db:
        template = await db.get(UsageReservation, template_id)
        assert template
        periods = []
        for key in (template.day_budget_id, template.month_budget_id):
            base = await db.get(BudgetPeriod, key)
            assert base
            period = BudgetPeriod(
                id=uuid4(),
                kind=base.kind,
                currency="USD",
                limit_amount=Decimal("5"),
                period_start=base.period_start,
                period_end=base.period_end,
            )
            db.add(period)
            periods.append(period.id)
        for i, kind in enumerate(("prompt.test", "prompt.test.summary")):
            task_id, attempt_id, run_id, rid = uuid4(), uuid4(), uuid4(), uuid4()
            db.add(Task(id=task_id, kind=kind, state="SUCCESS", idempotency_key=str(task_id)))
            await db.flush()
            db.add(
                TaskAttempt(
                    id=attempt_id,
                    task_id=task_id,
                    dispatch_generation=0,
                    attempt_no=i + 1,
                    fence=1,
                    state="SUCCEEDED",
                )
            )
            await db.flush()
            db.add(
                AgentRun(
                    id=run_id,
                    provider_config_id=provider_id,
                    task_attempt_id=attempt_id,
                    agent_kind="evaluation",
                    model_snapshot={"model_id": {"private": "DO-NOT-RETURN"}},
                    input_manifest={},
                    state="VALIDATED",
                    finished_at=finished,
                )
            )
            await db.flush()
            db.add(
                UsageReservation(
                    id=rid,
                    agent_run_id=run_id,
                    request_key=str(rid),
                    day_budget_id=periods[0],
                    month_budget_id=periods[1],
                    estimated_amount=Decimal("1"),
                    state="settled",
                )
            )
            await db.flush()
            for value, quality in (("0.5", "reported"), ("-0.01", "reconciled")):
                db.add(
                    UsageLedger(
                        reservation_id=rid,
                        entry_key=str(uuid4()),
                        provider="deepseek",
                        native_amount=Decimal(value),
                        native_currency="USD",
                        budget_amount=Decimal(value),
                        budget_currency="USD",
                        fx_rate=1,
                        quality=quality,
                        pricing_snapshot={"price_version": "v1"},
                        usage={"real_supplier_spend": True},
                    )
                )
    response = await client.get("/external-services/usage", params={"group_by": "attempt"})
    assert response.status_code == 200
    assert "DO-NOT-RETURN" not in response.text
    data = response.json()
    (review,) = [row for row in data["totals"] if row["currency"] == "USD"]
    assert review["purpose"] == "evaluation"
    assert review["calls"] == review["settled"] == 2
    assert Decimal(review["amount"]) == Decimal("0.98")
    assert {row["group_name"] for row in data["groups"] if row["currency"] == "USD"} == {
        "first",
        "retry",
    }
    scoped = await client.get(
        "/external-services/usage",
        params={
            "stage": "prompt.test.summary",
            "purpose": "evaluation",
            "currency": "USD",
            "state": "settled",
            "group_by": "attempt",
        },
    )
    (detail,) = scoped.json()["items"]
    (charge,) = scoped.json()["groups"]
    assert detail["task_stage"] == "prompt.test.summary"
    assert charge["group_id"] == "retry"
    assert charge["calls"] == charge["settled"] == 1
    assert Decimal(charge["amount"]) == Decimal(detail["actual_amount"]) == Decimal("0.49")
    summary = (await client.get("/external-services")).json()
    (registration,) = [r for r in summary["activity"] if r["registration_id"] == str(provider_id)]
    assert datetime.fromisoformat(registration["last_success_at"]) == finished
    periods_by_currency = [r for r in summary["settlements"] if r["currency"] == "USD"]
    assert {row["period"] for row in periods_by_currency} == {"day", "month"}
    assert all(Decimal(row["amount"]) == Decimal("0.98") for row in periods_by_currency)


async def check_hourly_cost(
    database: Database, client: httpx.AsyncClient, task_id: UUID, settled: UUID
) -> None:
    """有效小时仅取当前正式报告的整场覆盖快照。混有未决金额时不折算。"""
    scope = {"group_by": "content", "task_id": str(task_id)}
    one = {**scope, "reservation_id": str(settled)}
    before = (await client.get("/external-services/usage", params=one)).json()
    assert before["groups"][0]["audio_hourly_cost"] is None
    async with database.session_factory.begin() as db:
        task = await db.get(Task, task_id)
        assert task
        cid = task.content_id
        live = await db.scalar(select(LiveSession).where(LiveSession.content_id == cid))
        assert live
        doc = Document(kind="report", content_id=cid)
        db.add(doc)
        await db.flush()
        db.add(
            Report(
                document_id=doc.id,
                content_id=cid,
                kind="live_transcript",
                report_key=f"transcript_final_v1:{live.id}",
            )
        )
        version = DocumentVersion(
            document_id=doc.id,
            revision=1,
            origin="ai",
            schema_version="transcript_final_v1",
            input_hash="fixture",
            payload={
                "simulated": False,
                "view": {"simulated": False},
                "coverage": {
                    "session_id": str(live.id),
                    "content_id": str(cid),
                    "duration_ms": 2100000,
                    "audio_ms": 1800000,
                    "partial": True,
                },
            },
        )
        db.add(version)
        await db.flush()
        doc.current_version_id = version.id
    page = (await client.get("/external-services/usage", params=one)).json()
    (row,) = page["groups"]
    assert row["audio_hourly_cost"] == {
        "amount": "0.26000000",
        "report_revision": 1,
        "audio_seconds": "1800",
        "partial": True,
    }
    mixed = (await client.get("/external-services/usage", params=scope)).json()
    assert mixed["groups"][0]["unknown"] == 2
    assert mixed["groups"][0]["audio_hourly_cost"] is None
