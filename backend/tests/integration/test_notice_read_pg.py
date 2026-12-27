"""UI-029 仅限隔离 PG17。真实会话、行锁、回执和 SSE 事务，合成通知。"""

import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from test_notice_pipeline import _fixture
from test_notices import API, ORIGIN, _app, _signal

from finintel import notice_api, notice_read, notices
from finintel.db.models import DomainEvent, Notification, Outbox, Task, UsageReservation
from finintel.db.session import Database, DatabaseSettings
from finintel.notices import Signal, sync_notices
from finintel.runtime.snapshot import SnapshotService

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]
BATCHES = API + "/read-batches"


@pytest.fixture
def heartbeat(monkeypatch: pytest.MonkeyPatch) -> str:
    key = f"fixture.{uuid4()}"
    monkeypatch.setattr(notices, "HEARTBEAT_KEY", key)
    monkeypatch.setattr(notice_api, "HEARTBEAT_KEY", key)
    return key


def test_all_pages_are_frozen_before_new_evidence(
    heartbeat: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 全部已读仅在外层回滚事务中测试。分页读取沿用保存点，不切换连接隔离级别。
    async def use_savepoint(db: AsyncSession) -> None:
        await db.connection()

    monkeypatch.setattr(notice_api, "page_snapshot", use_savepoint)
    asyncio.run(_all_pages(heartbeat))


async def _all_pages(prefix: str) -> None:
    async with _fixture() as (database, db, _, now):
        app = _app(database)
        first = _signal(prefix)
        second = replace(first, key=prefix + "second")
        late = replace(first, key=prefix + "late")
        await sync_notices(db, [first, second], now, prefix=prefix)
        rows = {
            row.incident_key: row
            for row in await db.scalars(
                select(Notification).where(Notification.incident_key.startswith(prefix))
            )
        }
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}
            ) as client,
        ):
            token = (await client.get("/api/v1/session")).json()["csrf_token"]
            headers = {"Idempotency-Key": str(uuid4()), "X-CSRF-Token": token}
            page = (await client.get(API, params={"filter": "active", "limit": 1})).json()
            assert page["next_cursor"]
            request = {"mode": "all", "filter": "active"}
            prepared = (
                await client.post(BATCHES + "/prepare", json=request, headers=headers)
            ).json()
            assert prepared["total"] >= 2
            assert prepared["status"] == "prepared"
            await sync_notices(
                db,
                [replace(first, evidence="new"), second, late],
                now + timedelta(seconds=1),
                prefix=prefix,
            )
            assert (
                await client.post(BATCHES + "/prepare", json=request, headers=headers)
            ).json() == prepared
            before = (await client.get(API + "/health")).json()
            path = f"{BATCHES}/{prepared['batch_id']}/apply"
            result = (await client.post(path, headers=headers)).json()
            assert result["skipped_ids"] == [str(rows[first.key].id)]
            assert result["updated"] == prepared["total"] - 1
            assert result["already_read"] == 0
            after = (await client.get(API + "/health")).json()
            assert after["unread"] == before["unread"] - result["updated"]
            assert after["critical"] == before["critical"]
            assert after["active"] == before["active"]
            assert (await client.get(API, params={"filter": "unread"})).json()["total"] == after[
                "unread"
            ]
            current = {
                row.incident_key: row
                for row in await db.scalars(
                    select(Notification)
                    .where(Notification.incident_key.startswith(prefix))
                    .execution_options(populate_existing=True)
                )
            }
            assert current[first.key].read_at is None
            assert current[first.key].occurrences == 2
            assert current[late.key].read_at is None
            assert current[second.key].read_at
            assert current[second.key].resolved_at is None


def test_parallel_submit_lost_response_and_event_rollback(heartbeat: str) -> None:
    asyncio.run(_concurrent(heartbeat))


async def _concurrent(prefix: str) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    app = _app(database)
    now = datetime.now(UTC)
    signal = _signal(prefix)

    async def emit(seconds: int, *signals: Signal) -> None:
        async with database.session_factory.begin() as db:
            await sync_notices(db, list(signals), now + timedelta(seconds=seconds), prefix=prefix)

    async def counts() -> list[int]:
        async with database.session() as db:
            return [
                (await db.scalar(select(func.count()).select_from(model))) or 0
                for model in (Task, Outbox, UsageReservation)
            ]

    try:
        await emit(0, signal)
        async with database.session() as db:
            uid = (
                await db.scalars(
                    select(Notification.id).where(Notification.incident_key == signal.key)
                )
            ).one()
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}
            ) as client,
        ):
            before = await counts()
            token = (await client.get("/api/v1/session")).json()["csrf_token"]
            key = {"Idempotency-Key": str(uuid4())}
            headers = {**key, "X-CSRF-Token": token}
            request = {
                "mode": "selected",
                "filter": "active",
                "items": [{"id": str(uid), "revision": 1}],
            }
            prepare = BATCHES + "/prepare"
            receipt = BATCHES + "/receipt"
            assert (await client.get(receipt, headers=key)).status_code == 404
            assert (
                await client.post(prepare, json={**request, "items": []}, headers=headers)
            ).status_code == 422
            prepared, same = await asyncio.gather(
                client.post(prepare, json=request, headers=headers),
                client.post(prepare, json=request, headers=headers),
            )
            assert prepared.status_code == same.status_code == 200
            assert prepared.json() == same.json()
            path = f"{BATCHES}/{prepared.json()['batch_id']}/apply"
            assert (
                await client.post(path, headers={**key, "X-CSRF-Token": "wrong"})
            ).status_code == 403
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url=ORIGIN, headers={"Origin": ORIGIN}
            ) as anonymous:
                assert (await anonymous.get(receipt, headers=key)).status_code == 401
                assert (await anonymous.post(path, headers=headers)).status_code == 401
            # 已 flush 的行和回执也必须随 SSE 失败一起回滚。
            with patch.object(notice_read, "notify_change", side_effect=HTTPException(503)):
                assert (await client.post(path, headers=headers)).status_code == 503
            assert (await client.get(receipt, headers=key)).json() == prepared.json()
            assert (await client.get(f"{API}/{uid}")).json()["read_at"] is None
            first, retry = await asyncio.gather(
                client.post(path, headers=headers), client.post(path, headers=headers)
            )
            # 模拟写响应丢失，先读原键回执再核实并发重试。
            checked = await client.get(receipt, headers=key)
            assert checked.headers["cache-control"] == "no-store"
            assert checked.json()["status"] == "applied"
            assert checked.json()["updated"] == 1
            assert first.json() == retry.json() == checked.json()
            async with database.session() as db:
                events = (
                    await db.scalars(
                        select(DomainEvent).where(
                            DomainEvent.object_id == uid,
                            DomainEvent.topic == "notification.updated",
                        )
                    )
                ).all()
                assert [event.payload["revision"] for event in events] == [2]
            view = await client.get(f"{API}/{uid}")
            assert view.json()["read_at"]
            assert view.json()["resolved_at"] is None
            manual = {**headers, "Idempotency-Key": str(uuid4()), "If-Match": view.headers["etag"]}
            assert (await client.post(f"{API}/{uid}/unread", headers=manual)).status_code == 200
            assert (await client.post(path, headers=headers)).json() == checked.json()
            assert (await client.get(f"{API}/{uid}")).json()["read_at"] is None
            health = (await client.get(API + "/health")).json()
            assert (await SnapshotService(database).build()).unread_notifications == health[
                "unread"
            ]
            assert await counts() == before
    finally:
        try:
            await emit(1)
        finally:
            await database.dispose()
