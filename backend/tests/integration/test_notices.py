"""ADR-300 通知并发、巡检顺序、事件一致性和已认证 HTTP 接口。仅临时 PG17。"""

import asyncio
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from finintel import notice_api, notices
from finintel.app_runtime import RuntimeContext
from finintel.auth.service import SessionService
from finintel.auth.store import MemorySessionStore
from finintel.config.loader import load_effective_settings
from finintel.config.models import Role
from finintel.db.models import (
    DomainEvent,
    Notification,
    NotificationEvidence,
    Outbox,
    Setting,
    Task,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.main import create_app
from finintel.notices import Signal, mark_inspection_failed, sync_notices
from finintel.runtime.snapshot import SnapshotService
from finintel.secret_store.keys import KeyMaterial, KeyRing, KeyRingDocument

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]
ROOT = Path(__file__).resolve().parents[3]
API = "/api/v1/notifications"
ORIGIN = "http://localhost:8080"


def _app(database: Database) -> FastAPI:
    settings = load_effective_settings(
        role=Role.API,
        config_dir=ROOT / "config",
        environment={
            "FININTEL_CONFIG_DIR": str(ROOT / "config"),
            "FININTEL_DB_NAME": "finintel",
            "FININTEL_DB_HOST": "db",
            "FININTEL_DB_USER": "finintel_app",
            "FININTEL_DB_PASSWORD_FILE": "/tmp/unused_db",
            "FININTEL_SESSION_KEY_FILE": "/tmp/unused_session",
            "FININTEL_PROVIDER_KEY_FILE": "/tmp/unused_provider",
            "FININTEL_PASSWORD_HASH_FILE": "/tmp/unused_password",
            "FININTEL_PUBLIC_ORIGIN": ORIGIN,
            "FININTEL_ALLOWED_HOSTS": "localhost,127.0.0.1,::1",
            "FININTEL_ALLOWED_ORIGINS": ORIGIN,
            "FININTEL_PASSWORD_REQUIRED": "false",
        },
    )
    ring = KeyRingDocument(active_key_id="v1", keys=(KeyMaterial(key_id="v1", key=b"a" * 32),))
    service = SessionService(
        settings=settings,
        store=MemorySessionStore(),
        keyring=KeyRing(ring),
        password_verifier=None,
    )
    return create_app(
        runtime=RuntimeContext(settings=settings, database=database, session_service=service)
    )


def _signal(prefix: str) -> Signal:
    return Signal(
        key=prefix + "verify",
        reason="AUTH_VERIFY",
        title="等待本人完成验证",
        body="请打开授权页确认。",
        severity="critical",
        target="auth",
        platform="douyin",
        evidence="first-observation",
    )


@pytest.fixture
def heartbeat(monkeypatch: pytest.MonkeyPatch) -> str:
    # 每个用例使用独立水位，避免污染同时使用临时库的其他巡检测试。
    key = f"fixture.{uuid4()}"
    monkeypatch.setattr(notices, "HEARTBEAT_KEY", key)
    monkeypatch.setattr(notice_api, "HEARTBEAT_KEY", key)
    return key


def test_concurrent_evidence_replay_recurrence_and_rollback(heartbeat: str) -> None:
    asyncio.run(_exercise_sync(heartbeat))


async def _exercise_sync(heartbeat: str) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    prefix = f"fixture:{uuid4()}:"
    signal = _signal(prefix)
    other = replace(signal, key=f"other:{uuid4()}")
    initial = datetime.now(UTC) - timedelta(seconds=20)

    async def emit(seconds: int, *signals: Signal) -> None:
        async with database.session_factory.begin() as db:
            await sync_notices(
                db, list(signals), initial + timedelta(seconds=seconds), prefix=prefix
            )

    async def counts() -> list[int]:
        async with database.session() as db:
            return [
                (await db.scalar(select(func.count()).select_from(model))) or 0
                for model in (Task, Outbox, UsageReservation)
            ]

    try:
        before = await counts()
        await asyncio.gather(emit(0, signal, other), emit(0, signal, signal))
        await emit(1, signal)
        claimed = replace(signal, evidence="claimed", title="已领取验证")
        await emit(3, claimed, claimed, signal)
        await emit(4, signal)
        await emit(2)
        query = select(Notification).where(Notification.incident_key == signal.key)
        async with database.session() as db:
            row = (await db.scalars(query)).one()
            assert row.created_at == initial
            assert row.read_at is None
            assert row.resolved_at is None
            assert row.last_seen_at == initial + timedelta(seconds=3)
            assert row.title == claimed.title
            assert row.occurrences == row.revision == 2
            assert (
                await db.scalar(select(Notification).where(Notification.incident_key == other.key))
                is None
            )
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(NotificationEvidence)
                    .where(NotificationEvidence.notification_id == row.id)
                )
                == 2
            )
            water = await db.scalar(select(Setting.value).where(Setting.key == heartbeat))
            assert water
            assert "checked_at" not in water
        # 落后于局部交接的全局扫描不能覆盖该范围。回滚也不得留下新事件。
        async with database.session() as db:
            await sync_notices(db, [other], initial + timedelta(seconds=3))
            still_open = (await db.scalars(query)).one()
            assert still_open.resolved_at is None
            transient = (
                await db.scalars(select(Notification).where(Notification.incident_key == other.key))
            ).one()
            transient_id = transient.id
            assert await db.scalar(select(DomainEvent).where(DomainEvent.object_id == transient_id))
            await db.rollback()
        await emit(5)
        await emit(6, signal)
        async with database.session() as db:
            old, new = (await db.scalars(query.order_by(Notification.created_at))).all()
            assert old.id == row.id
            assert old.resolved_at
            assert old.resolution
            assert old.read_at is None
            assert new.id != row.id
            assert new.resolved_at is None
            assert new.read_at is None
            assert new.occurrences == new.revision == 1
            assert await db.get(Notification, transient_id) is None
            assert (
                await db.scalar(select(DomainEvent).where(DomainEvent.object_id == transient_id))
                is None
            )
            events = (
                await db.scalars(
                    select(DomainEvent)
                    .where(DomainEvent.object_id.in_([old.id, new.id]))
                    .order_by(DomainEvent.event_id)
                )
            ).all()
            assert [event.topic for event in events] == [
                "notification.created",
                "notification.updated",
                "notification.updated",
                "notification.created",
            ]
            assert [event.payload["revision"] for event in events] == [1, 2, 3, 1]
            assert all(
                set(event.payload) == {"resource_id", "revision", "version_id"} for event in events
            )
        await emit(7)
        assert await counts() == before
    finally:
        await database.dispose()


def test_notice_api_and_heartbeat(heartbeat: str) -> None:
    asyncio.run(_exercise_api(heartbeat))


async def _exercise_api(heartbeat: str) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    app = _app(database)
    prefix = f"fixture:{uuid4()}:"
    signal = _signal(prefix)
    missing = replace(
        signal, key=prefix + "missing", target="live", object_id=uuid4(), severity="warning"
    )
    initial = datetime.now(UTC) - timedelta(seconds=20)
    try:
        async with (
            app.router.lifespan_context(app),
            httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app),
                base_url=ORIGIN,
                headers={"Origin": ORIGIN},
            ) as client,
        ):
            for path in (API, API + "/health", f"{API}/{uuid4()}"):
                assert (await client.get(path)).status_code == 401
            token = (await client.get("/api/v1/session")).json()["csrf_token"]
            health = API + "/health"
            baseline = (await client.get(health)).json()
            assert baseline["status"] == "unknown"
            assert baseline["checked_at"] is None
            async with database.session_factory.begin() as db:
                db.add(
                    Setting(
                        key=heartbeat,
                        value={"checked_at": (initial - timedelta(minutes=2)).isoformat()},
                    )
                )
            expired = (await client.get(health)).json()
            assert expired["status"] == "unknown"
            assert expired["checked_at"]
            async with database.session_factory.begin() as db:
                await sync_notices(db, [signal, missing], initial, prefix=prefix)
                row = (
                    await db.scalars(
                        select(Notification).where(Notification.incident_key == signal.key)
                    )
                ).one()
                absent = (
                    await db.scalars(
                        select(Notification).where(Notification.incident_key == missing.key)
                    )
                ).one()
            assert (await client.get(health)).json()["checked_at"] == expired["checked_at"]
            async with database.session_factory.begin() as db:
                await sync_notices(db, [signal, missing], initial + timedelta(seconds=1))
            fresh = (await client.get(health)).json()
            assert fresh["status"] == "attention"
            assert fresh["active"] == 2
            assert fresh["critical"] == 1
            assert fresh["unread"] == baseline["unread"] + 2
            assert (await SnapshotService(database).build()).unread_notifications == fresh["unread"]
            async with database.session_factory.begin() as db:
                await mark_inspection_failed(db, initial + timedelta(seconds=2))
            assert (await client.get(health)).json() == {**fresh, "status": "unknown"}
            path = f"{API}/{row.id}"
            view = await client.get(path)
            assert view.headers["cache-control"] == "no-store"
            assert view.headers["etag"] == '"notification-revision-1"'
            assert view.json()["platform"] == "douyin"
            assert prefix not in view.text
            assert signal.evidence not in view.text
            assert (await client.get(f"{API}/{absent.id}")).json()["object_id"] is None
            assert (await client.get(f"{API}/{uuid4()}")).status_code == 404
            assert (await client.get(API, params={"cursor": "invalid"})).status_code == 400
            page = (await client.get(API, params={"filter": "active", "limit": 1})).json()
            assert page["total"] == 2
            assert page["next_cursor"]
            second = (
                await client.get(
                    API, params={"filter": "active", "cursor": page["next_cursor"], "limit": 1}
                )
            ).json()
            assert second["total"] == 2
            assert second["next_cursor"] is None
            assert {p["items"][0]["id"] for p in (page, second)} == {str(row.id), str(absent.id)}
            headers = {
                "Idempotency-Key": str(uuid4()),
                "If-Match": view.headers["etag"],
                "X-CSRF-Token": "wrong",
            }
            assert (await client.post(path + "/read", headers=headers)).status_code == 403
            headers["X-CSRF-Token"] = token
            assert (await client.post(path + "/read", headers=headers)).json() == {"ok": True}
            assert (await client.post(path + "/read", headers=headers)).json() == {"ok": True}
            assert (await client.post(path + "/unread", headers=headers)).status_code == 409
            headers["Idempotency-Key"] = str(uuid4())
            assert (await client.post(path + "/unread", headers=headers)).status_code == 412
            read = (await client.get(path)).json()
            assert read["revision"] == 2
            assert read["read_at"]
            assert read["resolved_at"] is None
            assert (await client.get(API, params={"filter": "unread"})).json()["total"] == fresh[
                "unread"
            ] - 1
            async with database.session_factory.begin() as db:
                await sync_notices(
                    db, [replace(signal, evidence="new")], initial + timedelta(seconds=3)
                )
                await mark_inspection_failed(db, initial + timedelta(seconds=2))
            assert (await client.get(health)).json()["status"] == "attention"
            updated = await client.get(path)
            assert updated.json()["read_at"] == read["read_at"]
            assert updated.json()["revision"] == 3
            headers["If-Match"] = updated.headers["etag"]
            assert (await client.post(path + "/unread", headers=headers)).status_code == 200
            async with database.session_factory.begin() as db:
                await sync_notices(db, [], initial + timedelta(seconds=4))
            final = (await client.get(health)).json()
            assert final["status"] == "ok"
            assert final["active"] == 0
            assert final["critical"] == 0
            assert final["unread"] == fresh["unread"]
            history = (await client.get(API, params={"filter": "resolved"})).json()
            assert str(row.id) in {item["id"] for item in history["items"]}
            assert (await client.get(path)).json()["read_at"] is None
    finally:
        await database.dispose()
