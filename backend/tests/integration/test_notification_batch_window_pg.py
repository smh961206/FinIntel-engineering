"""M1-09 / UI-029 集成补验。仅在本机 M004 临时 PG17 空库中先于其他通知用例运行。

每例使用单连接外层回滚和请求保存点。双连接并发另见 test_notice_read_pg.py。
"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from test_notices import API, ORIGIN, _app

from finintel import notice_api, notice_read
from finintel.db.models import ApiIdempotency, DomainEvent, Notification
from finintel.db.session import Database, DatabaseSettings
from finintel.notices import notify_change

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要本机 M004 临时 PG17"),
]
BATCH = API + "/read-batches"
PREPARE = BATCH + "/prepare"
RECEIPT = BATCH + "/receipt"


def _local_db() -> Database:
    port = os.environ.get("PGPORT", "")
    if not (
        port.isdecimal()
        and 1024 <= int(port) <= 65535
        and int(port) != 5432
        and os.getenv("PGHOST") == "127.0.0.1"
        and not any(os.getenv(k) for k in ("PGHOSTADDR", "PGSERVICE", "PGSERVICEFILE", "PGOPTIONS"))
        and os.getenv("M004_APP_ASYNC_DSN")
        == f"postgresql+psycopg://finintel_app@127.0.0.1:{port}/finintel"
    ):
        pytest.fail("仅允许脚本导出的本机临时数据库", pytrace=False)
    return Database(DatabaseSettings.from_environment("M004_APP_ASYNC_DSN"))


@asynccontextmanager
async def _client() -> AsyncIterator[tuple[httpx.AsyncClient, Database, str]]:
    database = _local_db()

    async def savepoint(session: AsyncSession) -> None:
        # 外层已固定连接，请求不能在保存点中重设隔离级别。
        await session.connection()

    try:
        async with database.engine.connect() as conn:
            await conn.begin()
            assert (
                await conn.scalar(text("SELECT current_setting('server_version_num')::int / 10000"))
                == 17
            )
            assert await conn.scalar(select(func.count()).select_from(Notification)) == 0
            database.session_factory = async_sessionmaker(
                conn,
                expire_on_commit=False,
                autoflush=False,
                join_transaction_mode="create_savepoint",
            )
            app = _app(database)
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url=ORIGIN,
                    headers={"Origin": ORIGIN},
                ) as client,
            ):
                token = (await client.get("/api/v1/session")).json()["csrf_token"]
                with patch.object(notice_api, "page_snapshot", savepoint):
                    yield client, database, token
            await conn.rollback()
    finally:
        await database.dispose()


def _headers(token: str) -> dict[str, str]:
    return {"Idempotency-Key": str(uuid4()), "X-CSRF-Token": token}


async def _seed(database: Database, n: int) -> list[UUID]:
    stamp = datetime.now(UTC)
    ids = [uuid4() for _ in range(n)]
    async with database.session_factory.begin() as session:
        for i, uid in enumerate(ids, 1):
            session.add(
                Notification(
                    id=uid,
                    dedup_key=str(uid),
                    incident_key=str(uid) if i <= 95 else None,
                    title="合成巡检",
                    body="核对",
                    severity="critical" if i <= 10 else "warning",
                    read_at=stamp if i % 3 == 0 else None,
                    changed_at=stamp,
                    created_at=stamp,
                    last_seen_at=stamp,
                    resolved_at=stamp if 61 <= i <= 95 else None,
                    revision=1,
                )
            )
    return ids


async def _events(database: Database) -> int:
    async with database.session() as session:
        return int(await session.scalar(select(func.count()).select_from(DomainEvent)) or 0)


async def _health(client: httpx.AsyncClient) -> tuple[int, int, int]:
    data = (await client.get(API + "/health")).json()
    return data["unread"], data["active"], data["critical"]


def test_equal_timestamps_filter_boundaries_and_rollback_after_first_event() -> None:
    asyncio.run(_pages())


async def _pages() -> None:
    async with _client() as (client, database, token):
        ids = await _seed(database, 105)
        initial = await _events(database)
        assert await _health(client) == (70, 60, 10)
        batches: dict[str, tuple[dict[str, str], str]] = {}
        for scope, total in (("all", 70), ("active", 40), ("resolved", 24), ("unread", 70)):
            params = {"filter": scope, "limit": "50"}
            got: list[str] = []
            expected = [
                uid
                for i, uid in enumerate(ids, 1)
                if {
                    "all": True,
                    "active": i <= 60,
                    "resolved": 61 <= i <= 95,
                    "unread": i % 3 != 0,
                }[scope]
            ]
            while True:
                page = (await client.get(API, params=params)).json()
                got.extend(row["id"] for row in page["items"])
                assert len(got) <= page["total"] == len(expected)
                if not page["next_cursor"]:
                    break
                assert page["items"]
                params["cursor"] = page["next_cursor"]
            assert got == list(map(str, sorted(expected, reverse=True)))
            headers = _headers(token)
            req = {"mode": "all", "filter": scope}
            snap = (await client.post(PREPARE, headers=headers, json=req)).json()
            assert (snap["status"], snap["total"]) == ("prepared", total)
            assert (await client.post(PREPARE, headers=headers, json=req)).json() == snap
            batches[scope] = (headers, f"{BATCH}/{snap['batch_id']}/apply")

        original = notify_change
        calls: list[UUID] = []

        async def fail_second(session: AsyncSession, row: Notification) -> None:
            calls.append(row.id)
            if len(calls) == 2:
                raise HTTPException(503)
            await original(session, row)

        headers, url = batches["active"]
        assert (await client.post(batches["unread"][1], headers=headers)).status_code == 409
        with patch.object(notice_read, "notify_change", side_effect=fail_second):
            assert (await client.post(url, headers=headers)).status_code == 503
        assert len(calls) == 2
        assert await _events(database) == initial
        assert await _health(client) == (70, 60, 10)
        assert (await client.get(RECEIPT, headers=headers)).json()["status"] == "prepared"
        async with database.session() as session:
            assert set(await session.scalars(select(Notification.revision))) == {1}

        # 四个批次均在写入前准备，后申请的旧版本不能二次处理。
        for scope, count, skip in (
            ("active", 40, 0),
            ("resolved", 24, 0),
            ("unread", 6, 64),
            ("all", 0, 70),
        ):
            headers, url = batches[scope]
            res = (await client.post(url, headers=headers)).json()
            assert res["status"] == "applied"
            assert (res["updated"], res["already_read"], len(res["skipped_ids"])) == (
                count,
                0,
                skip,
            )
            assert res["total"] == count + skip
            assert (await client.post(url, headers=headers)).json() == res
            assert (await client.get(RECEIPT, headers=headers)).json() == res
        assert await _events(database) == initial + 70
        assert await _health(client) == (0, 60, 10)
        async with database.session() as session:
            rows = {row.id: row for row in await session.scalars(select(Notification))}
            for i, uid in enumerate(ids, 1):
                assert rows[uid].revision == (1 if i % 3 == 0 else 2)
                assert rows[uid].read_at is not None
                assert (rows[uid].resolved_at is not None) == (61 <= i <= 95)


@pytest.mark.parametrize("applied", [False, True], ids=["prepared", "applied"])
def test_collision_revocation_and_expired_confirmation(applied: bool) -> None:
    asyncio.run(_expiry(applied))


async def _expiry(applied: bool) -> None:
    async with _client() as (client, database, token):
        (uid,) = await _seed(database, 1)
        headers = _headers(token)
        initial = await _events(database)
        request = {"mode": "selected", "filter": "all", "items": [{"id": str(uid), "revision": 1}]}
        newer = {"mode": "selected", "filter": "all", "items": [{"id": str(uid), "revision": 2}]}
        for version in (1, 2):
            invalid = {**request, "items": [{"id": str(uid), "revision": n} for n in (1, version)]}
            assert (await client.post(PREPARE, headers=headers, json=invalid)).status_code == 422
            assert (await client.get(RECEIPT, headers=headers)).status_code == 404
        snap = (await client.post(PREPARE, headers=headers, json=request)).json()
        assert snap["status"] == "prepared"
        url = f"{BATCH}/{snap['batch_id']}/apply"
        assert (await client.post(PREPARE, headers=headers, json=newer)).status_code == 409
        invalid_csrf = {**headers, "X-CSRF-Token": "invalid"}
        assert (await client.post(url, headers=invalid_csrf)).status_code == 403
        cookies = httpx.Cookies(client.cookies)
        client.cookies.clear()
        assert (await client.post(url, headers=headers)).status_code == 401
        assert (await client.get(RECEIPT, headers=headers)).status_code == 401
        client.cookies.clear()
        client.cookies.update(cookies)
        assert (await client.get(RECEIPT, headers=headers)).json() == snap
        assert await _health(client) == (1, 1, 1)
        if applied:
            assert (await client.post(url, headers=headers)).json()["updated"] == 1
        # 将这一条测试回执的有效期设为已到期，不改系统时钟或其他批次。
        async with database.session_factory.begin() as session:
            stmt = select(ApiIdempotency).where(
                ApiIdempotency.response_body["receipt"]["batch_id"].astext == snap["batch_id"]
            )
            record = (await session.scalars(stmt)).one()
            record.expires_at = datetime.now(UTC) - timedelta(seconds=1)
        assert (await client.get(RECEIPT, headers=headers)).status_code == 409
        assert (await client.post(url, headers=headers)).status_code == 409
        assert (await client.post(PREPARE, headers=headers, json=request)).status_code == 409
        fresh = _headers(token)
        next_batch = (
            await client.post(PREPARE, headers=fresh, json=newer if applied else request)
        ).json()
        assert next_batch["batch_id"] != snap["batch_id"]
        assert (await client.post(url, headers=fresh)).status_code == 409
        assert await _events(database) == initial + int(applied)
        assert await _health(client) == (int(not applied), 1, 1)
