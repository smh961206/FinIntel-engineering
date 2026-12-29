"""专用角色的真实 PG17 集成验证，仅由临时容器脚本启用。"""

import asyncio
import base64
import json
import multiprocessing
import os
import secrets
import tempfile
import time
from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest

from finintel.app_runtime import RuntimeContext
from finintel.auth.channel import CollectorAuth, Command, Reply, call_collector
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionBlocked, SessionLease, Unauthorized, Verdict
from finintel.auth.scan_sessions import Scan, ScanSessions
from finintel.collection.accounts import AccountStore, ProfileIdentity
from finintel.collection.binding import Bind, Refresh, StaleBinding, account_view
from finintel.collection.creator_models import AccountWrite, AfterLive
from finintel.config.models import Role
from finintel.db.models import PlatformAccount
from finintel.main import create_app
from finintel.runtime.errors import StaleDispatchGeneration
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, TaskWorker
from finintel.secret_store.crypto import CredentialDecryptionError

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif("M101_TEST_PORT" not in os.environ, reason="需要临时 PG17"),
]


def connect(role: str) -> psycopg.Connection[tuple[object, ...]]:
    return psycopg.connect(
        host="127.0.0.1",
        port=os.environ["M101_TEST_PORT"],
        dbname="finintel",
        user=f"finintel_{role}",
        password=os.environ["POSTGRES_PASSWORD"] + "-" + role,
        autocommit=True,
    )


def test_role_boundaries() -> None:
    with connect("app") as app:
        app.execute("SELECT id, platform, state FROM finintel.platform_credentials")
        for sql in (
            "SELECT ciphertext FROM finintel.platform_credentials",
            "UPDATE finintel.platform_credentials SET ciphertext='x'",
            "UPDATE finintel.platform_credentials SET state='VALID'",
            "INSERT INTO finintel.platform_credentials(platform,ciphertext,key_id,state) "
            "VALUES ('douyin','x','v1','VALID')",
            "SET ROLE finintel_collector",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                app.execute(sql)
    with connect("collector") as collector:
        collector.execute("SELECT id, ciphertext FROM finintel.platform_credentials")
        for sql in (
            "DELETE FROM finintel.platform_credentials",
            "UPDATE finintel.platform_credentials SET platform='douyin'",
            "SELECT created_at FROM finintel.platform_credentials",
            "SELECT * FROM finintel.tasks",
            "SELECT * FROM finintel.local_sessions",
            "SELECT * FROM procrastinate.procrastinate_jobs",
            "CREATE TABLE finintel.forbidden(id int)",
            "SET ROLE finintel_app",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege):
                collector.execute(sql)
    with connect("backup") as backup:
        backup.execute("SELECT ciphertext FROM finintel.platform_credentials")
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            backup.execute("UPDATE finintel.platform_credentials SET ciphertext='x'")


@pytest.fixture
def collector_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for key in list(os.environ):
        if key.startswith("FININTEL_"):
            monkeypatch.delenv(key)
    for role in ("collector", "app"):
        path = tmp_path / role
        path.write_text(os.environ["POSTGRES_PASSWORD"] + "-" + role)
        path.chmod(0o400)
    ring = tmp_path / "platform_key"
    ring.write_text(
        json.dumps(
            {
                "active_key_id": "v1",
                "keys": [
                    {
                        "key_id": "v1",
                        "key": base64.urlsafe_b64encode(secrets.token_bytes(32)).decode(),
                    }
                ],
            }
        )
    )
    ring.chmod(0o400)
    for key, value in {
        "CONFIG_DIR": str(Path(__file__).resolve().parents[3] / "config"),
        "DB_HOST": "127.0.0.1",
        "DB_PORT": os.environ["M101_TEST_PORT"],
        "DB_NAME": "finintel",
        "DB_USER": "finintel_app",
        "DB_PASSWORD_FILE": str(tmp_path / "app"),
        "COLLECTOR_DB_PASSWORD_FILE": str(tmp_path / "collector"),
        "PLATFORM_KEY_FILE": str(ring),
    }.items():
        monkeypatch.setenv("FININTEL_" + key, value)


@pytest.mark.usefixtures("collector_env")
def test_encrypted_cas() -> None:
    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            store = context.platform_credentials("fixture")
            assert await store.active("douyin") is None
            first = await asyncio.gather(
                *(
                    store.save_verified("douyin", b"synthetic-first", expected=None)
                    for _ in range(2)
                )
            )
            assert sum(first) == 1
            current = await store.active("douyin")
            assert current is not None
            assert store.decrypt(current) == b"synthetic-first"
            assert b"synthetic-first" not in current.ciphertext
            assert "ciphertext" not in repr(current)
            with pytest.raises(CredentialDecryptionError):
                context.platform_credentials("other").decrypt(current)
            results = await asyncio.gather(
                *(
                    store.save_verified("douyin", state, expected=current)
                    for state in (b"one", b"two")
                )
            )
            assert sum(results) == 1
            assert not await store.revoke(current)
            updated = await store.active("douyin")
            assert updated is not None
            assert store.decrypt(updated) == (b"one" if results[0] else b"two")
            assert await store.revoke(updated)
            assert not await store.save_verified("douyin", b"late", expected=updated)
            assert await store.active("douyin") is None
        finally:
            await context.close()

    asyncio.run(exercise())


class FixtureAdapter:
    def __init__(self) -> None:
        self.ready = asyncio.Event()
        self.accept = asyncio.Event()
        self.count = 0
        self.checks = 0
        self.verdict = Verdict.VALID

    async def scan(self, platform: Platform, publish: Callable[[bytes | None], None]) -> bytes:
        self.publish = publish
        self.count += 1
        publish(b"\x89PNG\r\n\x1a\nfixture")
        self.ready.set()
        await self.accept.wait()
        return b"verified-fixture"

    async def verify(self, platform: Platform, storage_state: bytes) -> Verdict:
        self.checks += 1
        return self.verdict


async def finished(scans: ScanSessions, scan: Scan) -> str:
    async with asyncio.timeout(4):
        while (status := await scans.status(scan)) in ("pending", "scanned"):  # noqa: ASYNC110
            await asyncio.sleep(0.01)
        return status


@pytest.mark.usefixtures("collector_env")
def test_session_lifecycle() -> None:
    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        adapter = FixtureAdapter()
        sessions = await context.platform_sessions(adapter)
        scans = ScanSessions(context.database, sessions, adapter)
        other = ScanSessions(context.database, await context.platform_sessions(adapter), adapter)
        try:
            results = await asyncio.gather(
                *((scans if n % 2 else other).start("douyin") for n in range(20))
            )
            scan = results[0]
            assert isinstance(scan, Scan)
            assert all(r == scan for r in results)
            await asyncio.wait_for(adapter.ready.wait(), 2)
            assert adapter.count == 1
            assert (await scans.image(scan) or await other.image(scan)) is not None
            adapter.publish(None)
            assert await scans.status(scan) == "pending"
            assert await scans.image(scan) is None
            assert await other.image(scan) is None
            adapter.accept.set()
            assert await finished(scans, scan) == "confirmed"
            assert await scans.image(scan) is None
            assert await other.image(scan) is None
            lease = await scans.start("douyin")
            assert isinstance(lease, SessionLease)
            assert await sessions.acquire("douyin") is lease
            assert adapter.count == 1
            calls = []

            async def request(data: bytes) -> int:
                assert data == b"verified-fixture"
                calls.append(1)
                return 1

            assert await sessions.request("douyin", lease, request) == 1
            with pytest.raises(SessionBlocked, match="STALE"):
                await sessions.request("bilibili", lease, request)
            restarted = await context.platform_sessions(adapter)
            assert (await restarted.acquire("douyin")).credential_id == lease.credential_id

            async def unauthorized(data: bytes) -> int:
                raise Unauthorized

            checks = adapter.checks
            with pytest.raises(SessionBlocked, match="PERMISSION_DENIED"):
                await sessions.request("douyin", lease, unauthorized)
            assert adapter.checks == checks + 1
            before = await sessions.store.active("douyin")
            assert before
            clock = time.monotonic()
            sessions._clock = lambda: clock
            for verdict in (Verdict.PERMISSION_DENIED, Verdict.UNKNOWN):
                adapter.verdict = verdict
                with pytest.raises(SessionBlocked, match=verdict.value):
                    await sessions.acquire("douyin", force=True)
                with pytest.raises(SessionBlocked, match=verdict.value):
                    await scans.start("douyin")
                clock += 901
            assert adapter.count == 1
            adapter.verdict = Verdict.VALID
            current = await sessions.acquire("douyin")
            adapter.verdict = Verdict.EXPIRED
            with pytest.raises(SessionBlocked, match="EXPIRED"):
                await sessions.request("douyin", current, unauthorized)
            record = await sessions.store.active("douyin")
            assert record
            assert record.state == "EXPIRED"
            failed = await scans.start("douyin")
            assert isinstance(failed, Scan)
            assert await finished(scans, failed) == "failed"
            saved = await sessions.store.active("douyin")
            assert saved
            assert saved.ciphertext == before.ciphertext
            adapter.verdict = Verdict.VALID
            adapter.accept.clear()
            pending = await scans.start("douyin")
            assert isinstance(pending, Scan)
            assert await other.cancel(pending)
            adapter.accept.set()
            assert await finished(scans, pending) == "cancelled"
            adapter.accept.clear()
            expired = await scans.start("douyin", ttl=1)
            assert isinstance(expired, Scan)
            assert await finished(scans, expired) == "expired"
            stale = await scans.start("douyin")
            assert isinstance(stale, Scan)
            assert await sessions.store.save_verified("douyin", b"newer", expected=saved)
            adapter.accept.set()
            assert await finished(scans, stale) == "failed"
            latest = await sessions.store.active("douyin")
            assert latest
            assert sessions.store.decrypt(latest) == b"newer"
            with pytest.raises(SessionBlocked, match="STALE"):
                await sessions.request("douyin", lease, request)
            assert calls == [1]
            current = await sessions.acquire("douyin")
            prior = await sessions.store.active("douyin")
            assert prior

            async def late(data: bytes) -> int:
                assert await sessions.store.save_verified("douyin", b"replacement", expected=prior)
                raise SessionBlocked("EXPIRED", platform="douyin")

            with pytest.raises(SessionBlocked, match="STALE"):
                await sessions.request("douyin", current, late)
            latest = await sessions.store.active("douyin")
            assert latest
            assert latest.state == "VALID"
            assert sessions.store.decrypt(latest) == b"replacement"
            assert await sessions.store.revoke(latest)
        finally:
            await scans.close()
            await other.close()
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
def test_local_channel(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def exercise(path: Path) -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        adapter = FixtureAdapter()
        sessions = await context.platform_sessions(adapter)
        scans = ScanSessions(context.database, sessions, adapter)
        profiles = Profiles()
        profiles.owner = "sec-api"
        server = CollectorAuth(
            context.database,
            sessions,
            scans,
            accounts=AccountStore(context.database, sessions, profiles),
        )
        for field in ("PLATFORM_KEY_FILE", "COLLECTOR_DB_PASSWORD_FILE"):
            monkeypatch.delenv("FININTEL_" + field)
        for field in ("SESSION_KEY_FILE", "PROVIDER_KEY_FILE"):
            key_file = tmp_path / field
            key_file.write_bytes((tmp_path / "platform_key").read_bytes())
            key_file.chmod(0o400)
            monkeypatch.setenv("FININTEL_" + field, str(key_file))
        api = await RuntimeContext.build(Role.API)
        app = create_app(runtime=api, auth_socket=path)
        origin = "http://localhost:8080"
        try:
            async with (
                server.serve(path),
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url=origin + "/api/v1/",
                    headers={"Origin": origin},
                ) as client,
            ):
                assert (await client.get("credentials")).status_code == 401
                assert (await asyncio.to_thread(path.stat)).st_mode & 0o777 == 0o600
                with pytest.raises(BlockingIOError):
                    async with server.serve(path):
                        pytest.fail("第二个 Collector 不应接管活动的套接字")
                local = await client.get("session")
                second = await client.get("session")
                assert second.json()["csrf_token"] == local.json()["csrf_token"]
                headers = {"Idempotency-Key": "fixture-one"}
                body = {"platform": "douyin"}
                denied = await client.post("auth-sessions", json=body, headers=headers)
                assert denied.status_code in (403, 422)
                headers["X-CSRF-Token"] = local.json()["csrf_token"]
                foreign = await client.post(
                    "auth-sessions",
                    json=body,
                    headers={**headers, "Origin": "http://192.168.1.8:8080"},
                )
                assert foreign.status_code == 403
                assert adapter.count == 0
                owner = {**headers, "Idempotency-Key": "original", "X-Handoff-Lease": "a" * 64}
                other = {**headers, "Idempotency-Key": "other", "X-Handoff-Lease": "b" * 64}
                with patch("finintel.auth.scan_sessions.PAGE_IDLE_SECONDS", 0.6):
                    first = await client.post("auth-sessions", json=body, headers=owner)
                    pending = await scans.lookup(UUID(first.json()["id"]))
                    endpoint = "auth-sessions/" + str(pending.id)
                    assert (
                        await client.post("auth-sessions", json=body, headers=other)
                    ).status_code == 409
                    assert (await client.get(endpoint, headers=other)).status_code == 403
                    for _ in range(3):
                        await asyncio.sleep(0.25)
                        assert (await client.get(endpoint, headers=owner)).json()[
                            "state"
                        ] == "pending"
                    assert await finished(scans, pending) == "expired"
                adapter.ready.clear()
                result, parallel = await asyncio.gather(
                    client.post("auth-sessions", json=body, headers=headers),
                    client.post(
                        "auth-sessions",
                        json=body,
                        headers={**headers, "Idempotency-Key": "second-tab"},
                    ),
                )
                assert parallel.status_code == 200
                assert parallel.json()["id"] == result.json()["id"]
                assert result.status_code == 200
                again = await client.post("auth-sessions", json=body, headers=headers)
                assert again.json() == result.json()
                conflict = await client.post(
                    "auth-sessions", json={"platform": "bilibili"}, headers=headers
                )
                assert conflict.status_code == 409
                url = "auth-sessions/" + result.json()["id"]
                await asyncio.wait_for(adapter.ready.wait(), 3)
                image = await client.get(url + "/qr")
                assert image.headers["cache-control"] == "no-store"
                assert image.content.startswith(b"\x89PNG")
                assert result.json()["qr_url"] is None
                adapter.accept.set()
                scan = await scans.lookup(UUID(result.json()["id"]))
                assert await finished(scans, scan) == "confirmed"
                assert (await client.get(url + "/qr")).status_code == 404
                page = await client.get("credentials")
                assert page.json()["items"][1]["reusable"] is True
                first_page = (await client.get("credentials?limit=1")).json()
                assert len(first_page["items"]) == 1
                second_page = (
                    await client.get("credentials", params={"cursor": first_page["next_cursor"]})
                ).json()
                assert second_page["items"] == [page.json()["items"][1]]
                assert "ciphertext" not in page.text
                assert "verified-fixture" not in page.text
                await verify_binding(client, headers["X-CSRF-Token"], profiles)
                await verify_profile_creation(client, headers["X-CSRF-Token"])
                # 本机注销只终止管理会话，不能顺带撤销平台凭据。
                logout = await client.post(
                    "session/logout", headers={**headers, "Idempotency-Key": "local-logout"}
                )
                assert logout.status_code == 200
                assert (await client.get("credentials")).status_code == 401
                assert await sessions.store.active("douyin") is not None
                fresh = (await client.get("session")).json()["csrf_token"]
                assert fresh != headers["X-CSRF-Token"]
                headers["Idempotency-Key"] = "fixture-two"
                stale = await client.post("auth-sessions", json=body, headers=headers)
                assert stale.status_code == 403
                headers["X-CSRF-Token"] = fresh

                async def drop_after_commit(socket: Path, cmd: Command) -> Reply:
                    saved = await call_collector(socket, cmd)
                    assert saved.status == 200
                    return Reply(status=503)

                with patch(
                    "finintel.auth.platform_api.call_collector", side_effect=drop_after_commit
                ):
                    lost = await client.post("auth-sessions", json=body, headers=headers)
                    assert lost.status_code == 503
                checks = adapter.checks
                reused = await client.post("auth-sessions", json=body, headers=headers)
                assert adapter.checks == checks
                assert reused.json()["state"] == "valid"
                assert adapter.count == 2
                check_headers = {**headers, "Idempotency-Key": "identity-recheck"}
                checked = await client.post("credentials/douyin/recheck", headers=check_headers)
                assert checked.status_code == 200
                assert checked.json()["state"] == "valid"
                assert adapter.count == 2
                repeated = await client.post("credentials/douyin/recheck", headers=check_headers)
                assert repeated.json() == checked.json()
                response = await client.post("credentials/douyin/revoke", headers=headers)
                assert response.json() == {"ok": True}
                with patch(
                    "finintel.auth.platform_api.call_collector", return_value=Reply(status=503)
                ) as failed:
                    missing = {**headers, "Idempotency-Key": "no-confirmation"}
                    for code in (503, 409):
                        retry = await client.post("auth-sessions", json=body, headers=missing)
                        assert retry.status_code == code
                    failed.assert_awaited_once()
                assert await sessions.store.active("douyin") is None
                assert (await client.get("credentials")).status_code == 200
        finally:
            await api.close()
            await context.close()

    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        asyncio.run(exercise(Path(folder) / "test.sock"))


class Profiles:
    async def play_status(self, room_id: str, state: bytes) -> dict[str, object]:
        return await self.bilibili_room(room_id, state)

    owner = "sec-person"
    provider_room_id = 111
    web_rid = "222"
    live = True
    failures = False
    reflows = 0

    async def profile_identity(
        self, platform: Platform, external_uid: str, state: bytes
    ) -> ProfileIdentity:
        if platform == "douyin":
            if external_uid == "sec-new-profile":
                return ProfileIdentity("9987", {"nickname": "主页直添"})
            if external_uid == "sec-taken":
                return ProfileIdentity("90", {})
            if external_uid in ("sec-replace", "sec-invalid"):
                return ProfileIdentity("89" if external_uid == "sec-replace" else "invalid", {})
            return ProfileIdentity("88", {"unique_id": "sea.77", "nickname": "海风"})
        self.mid = external_uid
        return ProfileIdentity(external_uid, {"nickname": "海风财经"}, "333")

    async def douyin_status(self, uid: str, state: bytes) -> dict[str, object]:
        if self.failures:
            raise TimeoutError
        entries = (
            [{"user_id": uid, "live_status": 1, "room_id": self.provider_room_id}]
            if self.live
            else []
        )
        return {"status_code": 0, "data": [{"user_live": entries}]}

    async def douyin_reflow(self, room_id: str, sec_uid: str, state: bytes) -> dict[str, object]:
        assert sec_uid == self.owner
        self.reflows += 1
        return {
            "status_code": 0,
            "data": {
                "room": {
                    "id": room_id,
                    "status": 2 if self.live else 4,
                    "title": f"抖音直播 {room_id}",
                    "owner": {"sec_uid": self.owner, "web_rid": self.web_rid},
                }
            },
        }

    async def bilibili_room(self, room_id: str, state: bytes) -> dict[str, object]:
        assert room_id == "333"
        return {
            "code": 0,
            "data": {"uid": self.mid, "room_id": 333, "short_id": 5, "live_status": 0},
        }


@pytest.mark.usefixtures("collector_env")
def test_account_binding() -> None:
    def task_ids() -> set[object]:
        with connect("app") as db:
            return {row[0] for row in db.execute("SELECT id FROM finintel.tasks")}

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        sessions = await context.platform_sessions(FixtureAdapter())
        profiles = Profiles()
        accounts = AccountStore(context.database, sessions, profiles)
        try:
            before = task_ids()
            creator = await accounts.create("测试博主")
            assert task_ids() == before
            profiles.web_rid = "220"
            url = "https://www.douyin.com/user/sec-person"
            with pytest.raises(SessionBlocked, match="MISSING"):
                await accounts.attach(creator, "douyin", url, live=True, publications=True)
            for platform in ("douyin", "bilibili"):
                old = await sessions.store.active(platform)
                assert await sessions.store.save_verified(
                    platform, b"verified-fixture", expected=old
                )
            dy = await accounts.attach(creator, "douyin", url, live=True, publications=True)
            assert task_ids() == before
            bili = await accounts.attach(
                creator, "bilibili", "https://space.bilibili.com/77", live=False, publications=True
            )
            assert task_ids() == before
            with pytest.raises(ValueError, match="版本冲突"):
                await accounts.refresh(dy, 0)
            profiles.live = False
            assert (await accounts.refresh(dy, 1)).status == "OFFLINE"
            profiles.failures = True
            assert (await accounts.refresh(dy, 2)).status == "UNKNOWN"
            assert profiles.reflows == 1
            from finintel.collection.live_poll import LivePoll
            from finintel.collection.rooms import Observation
            from finintel.live_read import monitor_page

            poll = LivePoll(context.database, sessions, profiles, "douyin")
            await poll.tick()
            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].state == "UNKNOWN"
                target = await db.get(PlatformAccount, dy)
                assert target
            profiles.failures = False
            await poll.poll(target)
            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].state == "OFFLINE"
            # 凭证复核中的异常游标在同一密文官方复核成功后自动恢复监听。
            record = await sessions.store.active("douyin")
            assert record
            assert await sessions.store.record_check(record, "UNKNOWN")
            for _ in range(4):
                await poll.save(target, Observation(), "ERROR", None, diagnostic="SESSION_UNKNOWN")
            async with context.database.session() as db:
                item = (await monitor_page(db)).items[0]
                assert item.reason == "AUTH_CHECKING"
                assert item.next_poll_at
                assert item.consecutive_failures == 4
            await sessions.recheck_due("douyin")
            await poll.tick()
            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].state == "OFFLINE"
            recovered = await sessions.store.active("douyin")
            assert recovered
            assert recovered.ciphertext == record.ciphertext
            profiles.live = True
            await poll.poll(target)
            await poll.poll(target)
            assert profiles.reflows == 2
            from sqlalchemy import delete, select

            from finintel.collection.after_live import apply_after_live, configure, pending
            from finintel.collection.live_control import release_monitor
            from finintel.db.models import (
                AuditLog,
                Content,
                Creator,
                DomainEvent,
                LiveSession,
                RecordingRun,
            )
            from finintel.live_read import session_query
            from finintel.live_read import sessions as read_sessions

            live_rows = select(LiveSession).where(LiveSession.creator_id == creator)
            dy_rows = live_rows.where(LiveSession.account_id == dy)
            bili_open = live_rows.where(
                LiveSession.account_id == bili, LiveSession.state == "ACTIVE"
            )

            async def confirm_offline(poller: LivePoll, account: PlatformAccount) -> None:
                start = datetime.now(UTC) + timedelta(seconds=1)
                for seconds in (0, 60, 119, 120, 121, 181, 240, 241):
                    profiles.failures = seconds == 120
                    with patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock:
                        clock.now.return_value = start + timedelta(seconds=seconds)
                        await poller.poll(account)
                    async with context.database.session() as db:
                        latest = await db.scalar(dy_rows.order_by(LiveSession.detected_at.desc()))
                        assert latest
                        if seconds != 241:
                            assert await pending(db, creator)
                        if seconds == 120:
                            assert latest.platform_state == "UNKNOWN"
                            assert latest.state == "ACTIVE"
                        elif seconds == 241:
                            assert latest.state == "CLOSED"
                        else:
                            assert latest.state == "SUSPECT_END"
                            if seconds == 0:
                                events = (
                                    await db.scalars(
                                        select(DomainEvent).where(
                                            DomainEvent.object_id == latest.id,
                                            DomainEvent.topic == "live.recording.updated",
                                        )
                                    )
                                ).all()
                                assert any(
                                    event.payload["session_state"] == "SUSPECT_END"
                                    for event in events
                                )
                            if seconds == 119:
                                await release_monitor(db, creator)
                                assert latest.state == "INTERRUPTED"
                                await db.rollback()

            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].state == "LIVE"
                assert (await monitor_page(db)).items[0].platform_nickname == "海风"
                changes = (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.operation == "account.live_changed", AuditLog.object_id == dy
                        )
                    )
                ).all()
                assert len(changes) == 1
                assert changes[0].changes["previous"] == "OFFLINE"
                assert changes[0].changes["status"] == "LIVE"
                bound = await db.get(PlatformAccount, dy)
                assert bound
                assert bound.web_rid == "220"
                first_live = (await db.scalars(dy_rows)).one()
                assert first_live.external_session_key == "111"
                assert first_live.room_id == "220"
                assert first_live.started_at is None
                assert first_live.detected_at == first_live.clock_origin_at
                assert first_live.account_id == dy
                assert first_live.state == "ACTIVE"
                assert first_live.platform_state == "LIVE"
                views = await read_sessions(
                    db, session_query().where(LiveSession.id == first_live.id)
                )
                assert views[0].recording_state == "NOT_RECORDED"
                assert views[0].revision == 1
                assert views[0].title == "抖音直播 111"
                assert views[0].platform_nickname == "海风"
            # 双平台独立监听：抖音在直播时仍能轮询 B 站并展示真实状态。
            from finintel.collection.accounts import set_account_live

            async with context.database.session_factory.begin() as db:
                await db.get(Creator, creator, with_for_update=True)
                other_account = await db.get(PlatformAccount, bili, with_for_update=True)
                assert other_account
                await set_account_live(db, other_account, True)
            other_poll = LivePoll(context.database, sessions, profiles, "bilibili")
            await other_poll.poll(other_account)
            async with context.database.session() as db:
                states = {
                    item.account_id: item.state
                    for item in (await monitor_page(db)).items
                    if item.creator_id == creator
                }
                assert states == {dy: "LIVE", bili: "OFFLINE"}
            lease = await sessions.acquire("bilibili")
            credential = await sessions.store.active("bilibili")
            assert credential
            await other_poll.save(
                other_account,
                Observation("LIVE", binding="333"),
                None,
                None,
                verified=(lease, credential),
            )
            async with context.database.session_factory.begin() as db:
                states = {
                    item.account_id: item.state
                    for item in (await monitor_page(db)).items
                    if item.creator_id == creator
                }
                assert states == {dy: "LIVE", bili: "LIVE"}
                assert (
                    len((await db.scalars(live_rows.where(LiveSession.state == "ACTIVE"))).all())
                    == 2
                )
                await db.get(Creator, creator, with_for_update=True)
                other_account = await db.get(PlatformAccount, bili, with_for_update=True)
                assert other_account
                await set_account_live(db, other_account, False)
                assert (await db.scalars(dy_rows)).one().state == "ACTIVE"
            async with context.database.session() as db:
                await release_monitor(db, creator, bili)
                assert (await db.scalars(dy_rows)).one().state == "ACTIVE"
            await accounts.select_live(creator, None)
            async with context.database.session() as db:
                assert (await db.scalars(dy_rows)).one().state == "INTERRUPTED"
            await accounts.select_live(creator, dy)
            async with context.database.session() as db:
                bound = await db.get(PlatformAccount, dy)
                assert bound
            await poll.poll(bound)
            async with context.database.session() as db:
                assert (await db.scalars(dy_rows)).one().state == "ACTIVE"
            # AT-042 新场次必须重新核对主播和长期地址，旧场次的响应不能写回。
            profiles.provider_room_id = 112
            profiles.web_rid = "222"
            await poll.poll(bound)
            assert profiles.reflows == 4
            await poll.save(bound, Observation("LIVE", "111", "220"), None, None)
            async with context.database.session() as db:
                updated = await db.get(PlatformAccount, dy)
                assert updated
                assert updated.web_rid == "222"
                assert updated.room_id is None
                assert updated.room_binding_revision == bound.room_binding_revision + 1
                assert updated.room_id_source == "DOUYIN_PROFILE"
                history = (await db.scalars(dy_rows.order_by(LiveSession.detected_at))).all()
                assert [(s.external_session_key, s.state) for s in history] == [
                    ("111", "CLOSED"),
                    ("112", "ACTIVE"),
                ]
                assert [s.platform_title for s in history] == ["抖音直播 111", "抖音直播 112"]
            # 重启后重新核验到已结束的旧场，不能回写旧地址或挤掉当前场。
            profiles.provider_room_id, profiles.web_rid = 111, "220"
            await LivePoll(context.database, sessions, profiles, "douyin").poll(updated)
            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].state == "UNKNOWN"
                assert (
                    await db.scalar(select(PlatformAccount.web_rid).where(PlatformAccount.id == dy))
                    == "222"
                )
            profiles.provider_room_id, profiles.web_rid = 112, "222"
            await poll.poll(updated)
            profiles.live = False
            async with context.database.session_factory.begin() as db:
                owner = await db.get(Creator, creator, with_for_update=True)
                assert owner
                await configure(
                    db, owner, AfterLive(session_id=history[-1].id, action="switch", target_id=bili)
                )
            # 关闭原连接池，重建监听上下文；原会话经历 UNKNOWN 和新的连续下播确认。
            await context.database.dispose()
            restarted = await RuntimeContext.build(Role.COLLECTOR)
            try:
                restored = await restarted.platform_sessions(FixtureAdapter())
                await confirm_offline(
                    LivePoll(restarted.database, restored, profiles, "douyin"), updated
                )
            finally:
                await restarted.close()
            async with context.database.session() as db:
                assert not await pending(db, creator)
                assert await db.scalar(
                    select(PlatformAccount.live_enabled).where(PlatformAccount.id == bili)
                )
            await poll.save(target, Observation("LIVE"), None, None)
            await LivePoll(context.database, sessions, profiles, "bilibili").tick()
            async with context.database.session() as db:
                rows = (await monitor_page(db)).items
                assert [(m.account_id, m.state) for m in rows] == [(bili, "OFFLINE")]
            async with context.database.session() as db:
                first = await db.get(PlatformAccount, dy)
                second = await db.get(PlatformAccount, bili)
                assert first
                assert second
                assert first.platform_user_id == "88"
                assert account_view(first).douyin_handle == "sea.77"
                assert account_view(second).douyin_handle is None
                assert account_view(first).platform_nickname == "海风"
                assert account_view(second).platform_nickname == "海风财经"
                assert first.web_rid == "222"
                assert first.room_id is None
                assert first.room_binding_state == "VERIFIED"
                assert second.room_id == "333"
                assert second.live_enabled
                assert not first.live_enabled
            poll_bili = LivePoll(context.database, sessions, profiles, "bilibili")
            record = await sessions.store.active("bilibili")
            assert record
            assert await sessions.store.record_check(record, "UNKNOWN")
            for _ in range(4):
                await poll_bili.save(
                    second, Observation(), "ERROR", None, diagnostic="SESSION_UNKNOWN"
                )
            await sessions.recheck_due("bilibili")
            await poll_bili.tick()
            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].state == "OFFLINE"
            with patch.object(profiles, "play_status", return_value={"code": -101}) as read:
                await poll_bili.poll(second)
                await poll_bili.poll(second)
                read.assert_awaited_once()
            expired = await sessions.store.active("bilibili")
            assert expired
            assert expired.state == "EXPIRED"
            async with context.database.session() as db:
                item = (await monitor_page(db)).items[0]
                assert (item.state, item.reason) == ("UNKNOWN", "AUTH")
            assert await sessions.store.save_verified("bilibili", b"renewed", expected=expired)
            await poll_bili.poll(second)
            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].state == "OFFLINE"
            lease = await sessions.acquire("bilibili")
            record = await sessions.store.active("bilibili")
            assert record
            assert record.checked_at
            live_result = Observation("LIVE", binding="333")
            await poll_bili.save(
                second,
                live_result,
                None,
                None,
                verified=(lease, record),
                started=datetime.now(UTC) - timedelta(minutes=1),
            )
            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].state == "OFFLINE"
            await poll_bili.save(
                second, live_result, None, None, verified=(lease, replace(record, checked_at=None))
            )
            async with context.database.session() as db:
                assert (await monitor_page(db)).items[0].reason == "AUTH"
                assert not await db.scalar(bili_open)
            await poll_bili.poll(second)
            room_data = {"uid": 77, "room_id": 333, "live_status": 1}
            payload = {"code": 0, "data": room_data}
            metadata = {"code": 0, "data": {**room_data, "title": "B站直播标题"}}
            with (
                patch.object(profiles, "play_status", return_value=payload),
                patch.object(profiles, "bilibili_room", return_value=metadata) as room_info,
            ):
                with (
                    patch(
                        "finintel.collection.live_sessions.DomainEventWriter.append",
                        side_effect=RuntimeError("事件回滚"),
                    ),
                    pytest.raises(RuntimeError, match="事件回滚"),
                ):
                    await poll_bili.poll(second)
                async with context.database.session() as db:
                    assert (await monitor_page(db)).items[0].state == "OFFLINE"
                    assert not await db.scalar(bili_open)
                room_info.return_value = payload
                await asyncio.gather(poll_bili.poll(second), poll_bili.poll(second))
                async with context.database.session() as db:
                    scene = await db.scalar(bili_open)
                    assert scene
                    assert scene.platform_title is None
                # 首次发现不等待可选标题补取；已有活动场次后才在该轮补标题。
                assert room_info.await_count == 0
                run_id = uuid4()
                async with context.database.session_factory.begin() as db:
                    db.add(
                        RecordingRun(
                            id=run_id,
                            session_id=scene.id,
                            run_no=1,
                            fence=1,
                            state="RECORDING",
                            started_at=datetime.now(UTC),
                            process_info={"synthetic": False, "continuous": True},
                        )
                    )
                room_info.return_value = metadata
                await LivePoll(context.database, sessions, profiles, "bilibili").poll(second)
                room_info.assert_awaited_once()
                # 仅为本标题场景模拟已开始录制；移除后继续原有账号/后续操作断言。
                async with context.database.session_factory.begin() as db:
                    await db.execute(delete(RecordingRun).where(RecordingRun.id == run_id))
            async with context.database.session() as db:
                rows_live = (await db.scalars(live_rows)).all()
                assert len(rows_live) == 4
                current = next(s for s in rows_live if s.account_id == bili and s.state == "ACTIVE")
                assert current.room_id == "333"
                assert current.external_session_key is None
                assert current.platform_title == "B站直播标题"
                assert (
                    await db.scalar(select(Content.title).where(Content.id == current.content_id))
                    == "B站直播标题"
                )
                views = await read_sessions(db, session_query().where(LiveSession.id == current.id))
                assert views[0].title == "B站直播标题"
                assert views[0].platform_nickname == "海风财经"
                ids = {s.id for s in rows_live}
                contents = await db.scalars(select(Content.id).where(Content.creator_id == creator))
                assert set(contents) == {s.content_id for s in rows_live}
                assert not await db.scalar(
                    select(RecordingRun.id).where(RecordingRun.session_id.in_(ids))
                )
                topics = list(
                    await db.scalars(
                        select(DomainEvent.topic).where(DomainEvent.object_id.in_(ids))
                    )
                )
                assert topics.count("live.started") == 4
                assert topics.count("live.ended") == 2
            from finintel.collection.creator_api import detail

            async with context.database.session() as db:
                owner = await db.get(Creator, creator, with_for_update=True)
                assert owner
                applied = (await detail(db, creator)).after_live_history[0]
                assert applied.status == "applied"
                applied_session = await db.get(LiveSession, applied.session_id)
                assert applied_session
                applied_account = await db.get(PlatformAccount, applied_session.account_id)
                assert applied_account
                assert applied.platform == applied_account.platform
                await configure(
                    db, owner, AfterLive(session_id=current.id, action="switch", target_id=dy)
                )
                await release_monitor(db, creator, dy)
                await db.flush()
                view = await detail(db, creator)
                assert not view.after_live
                assert view.live_platform == "bilibili"
                assert view.after_live_history[0].status == "expired"
                assert view.after_live_history[0].reason == "target_unavailable"
                await db.rollback()
            # 在同一场次上回滚两种执行结果，下次仍须能看到原始状态。
            for operation in ("disable", "deactivate"):
                async with context.database.session() as db:
                    owner = await db.get(Creator, creator, with_for_update=True)
                    source = await db.get(PlatformAccount, bili)
                    scene = await db.get(LiveSession, current.id)
                    assert owner
                    assert source
                    assert scene
                    assert owner.active
                    assert source.live_enabled
                    command = AfterLive.model_validate(
                        {"action": operation, "session_id": scene.id}
                    )
                    await configure(db, owner, command)
                    assert not await apply_after_live(db, owner, source, scene)
                    assert await pending(db, creator)
                    scene.state = "CLOSED"
                    scene.ended_at = datetime.now(UTC)
                    assert await apply_after_live(db, owner, source, scene)
                    assert not await apply_after_live(db, owner, source, scene)
                    assert owner.active == (operation == "disable")
                    assert source.live_enabled == (operation == "deactivate")
                    await db.rollback()
            assert task_ids() == before
            await sessions.store.commit_auth("douyin", await sessions.store.active("douyin"))
        finally:
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("interrupted", [False, True])
def test_live_poll_renews_before_slow_query_and_can_confirm_end(
    platform: Platform, interrupted: bool
) -> None:
    """模拟多次 60 秒授权租约更新，慢轮询不得把真实下播降级为 UNKNOWN。"""
    from sqlalchemy import select

    from finintel.auth.platform_sessions import PlatformSessions
    from finintel.collection.live_poll import LivePoll
    from finintel.collection.rooms import Observation
    from finintel.db.models import Creator, DomainEvent, LiveSession, MonitorCursor

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            adapter = FixtureAdapter()
            original = await context.platform_sessions(adapter)
            old = await original.store.active(platform)
            assert await original.store.save_verified(platform, b"poll-clock-fixture", expected=old)
            elapsed = 0.0
            base = datetime.now(UTC)
            sessions = PlatformSessions(
                original.store, adapter, clock=lambda: elapsed, douyin_direct=platform == "douyin"
            )
            owner = Creator(id=uuid4(), name="慢轮询租约复验")
            account = PlatformAccount(
                id=uuid4(),
                creator_id=owner.id,
                platform=platform,
                external_uid=str(uuid4().int),
                room_id="333" if platform == "bilibili" else None,
                web_rid="222" if platform == "douyin" else None,
                platform_user_id=str(uuid4().int) if platform == "douyin" else None,
                room_binding_state="VERIFIED",
                live_enabled=True,
            )
            async with context.database.session_factory.begin() as db:
                db.add(owner)
                await db.flush()
                db.add(account)
            poll = LivePoll(context.database, sessions, Profiles(), platform)
            is_live = True
            unknown = False

            async def observe(target: PlatformAccount, lease: SessionLease) -> Observation:
                async def read(state: bytes) -> Observation:
                    nonlocal elapsed
                    assert state == b"poll-clock-fixture"
                    elapsed += 8
                    if unknown:
                        return Observation(error="STATUS_UNKNOWN")
                    if platform == "bilibili":
                        return Observation("LIVE" if is_live else "OFFLINE", binding="333")
                    if is_live:
                        return Observation("LIVE", provider_room_id="111", binding="222")
                    return Observation("OFFLINE")

                await poll.current(target)
                return await sessions.request(platform, lease, read)

            with (
                patch.object(poll, "observe", side_effect=observe),
                patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock,
            ):
                clock.now.side_effect = lambda _: base + timedelta(seconds=elapsed)
                await poll.poll(account)
                is_live = False
                # AT-054：首次离线后第 119 秒仍未关场，未知后从零重新累计。
                offsets = (
                    [0, 60, 119, 132, 145, 205, 251, 265]
                    if interrupted
                    else list(range(0, 131, 13))
                )
                first = elapsed + 13
                for offset in offsets:
                    unknown = interrupted and offset == 132
                    elapsed = first + offset - 8
                    await poll.poll(account)
                    async with context.database.session() as db:
                        cursor = await db.scalar(
                            select(MonitorCursor).where(MonitorCursor.account_id == account.id)
                        )
                        assert cursor
                        assert cursor.state == ("UNKNOWN" if unknown else "OFFLINE")
                        assert cursor.cursor_data["errors"] == int(unknown)
                        if interrupted and offset < 265:
                            active = (
                                await db.scalars(
                                    select(LiveSession).where(LiveSession.account_id == account.id)
                                )
                            ).one()
                            assert active.state == ("ACTIVE" if unknown else "SUSPECT_END")
                            assert active.ended_at is None
                            since = cursor.cursor_data.get("offline_since")
                            if unknown:
                                assert since is None
                            else:
                                start = first + (145 if offset >= 145 else 0)
                                assert since == (base + timedelta(seconds=start)).isoformat()
            async with context.database.session() as db:
                live = (
                    await db.scalars(
                        select(LiveSession).where(LiveSession.account_id == account.id)
                    )
                ).one()
                assert (live.state, live.platform_state) == ("CLOSED", "OFFLINE")
                events = list(
                    await db.scalars(
                        select(DomainEvent).where(
                            DomainEvent.object_id == live.id, DomainEvent.topic == "live.ended"
                        )
                    )
                )
                assert len(events) == 1
            # 同场重复观测全部保留，包括最终关闭游标的那一轮，后续空闲轮询不串入。
            from finintel.collection.poll_history import poll_page

            async with context.database.session() as db:
                page = await poll_page(db, live.id, None)
                assert len(page.items) >= 2
                assert page.items[-1].status == "LIVE"
                if interrupted:
                    assert [row.status for row in page.items[:-1]] == (
                        ["OFFLINE"] * 4 + ["UNKNOWN"] + ["OFFLINE"] * 3
                    )
                    assert live.ended_at == base + timedelta(seconds=first + 265)
                else:
                    assert all(row.status == "OFFLINE" for row in page.items[:-1])
                assert all(row.duration_ms == 8000 for row in page.items)
                assert page.items[0].checked_at == live.ended_at
                assert len({row.id for row in page.items}) == len(page.items)
                assert page.next_cursor is None
        finally:
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_direct_transport_polls_live_and_offline_while_identity_is_unknown(
    platform: Platform,
) -> None:
    class DirectProfiles(Profiles):
        owner = "sec-direct-fixture"

        async def profile_identity(
            self, platform: Platform, external_uid: str, state: bytes
        ) -> ProfileIdentity:
            if platform == "bilibili":
                return await super().profile_identity(platform, external_uid, state)
            assert external_uid == "sec-direct-fixture"
            return ProfileIdentity("701", {"nickname": "直连样本", "unique_id": "direct"})

        async def bilibili_room(self, room_id: str, state: bytes) -> dict[str, object]:
            data = await super().bilibili_room(room_id, state)
            return {
                **data,
                "data": {"uid": self.mid, "room_id": 333, "live_status": int(self.live)},
            }

    class CountingAdapter(FixtureAdapter):
        async def verify(self, platform: Platform, storage_state: bytes) -> Verdict:
            self.checks += 1
            return await super().verify(platform, storage_state)

    async def exercise() -> None:
        from sqlalchemy import select

        from finintel.collection.live_poll import LivePoll
        from finintel.db.models import LiveSession, MonitorCursor
        from finintel.live_read import monitor_page

        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            adapter = CountingAdapter()
            sessions = await context.platform_sessions(
                adapter, douyin_direct=True, bilibili_direct=True
            )
            profiles = DirectProfiles()
            profiles.live = False
            accounts = AccountStore(context.database, sessions, profiles)
            old = await sessions.store.active(platform)
            assert await sessions.store.save_verified(platform, b"direct-fixture", expected=old)
            creator = await accounts.create(f"直连监控样本 {platform}")
            account_id = await accounts.attach(
                creator,
                platform,
                "https://www.douyin.com/user/sec-direct-fixture"
                if platform == "douyin"
                else "https://space.bilibili.com/701",
                live=True,
                publications=False,
            )
            record = await sessions.store.active(platform)
            assert record
            assert await sessions.store.record_check(record, "UNKNOWN")
            async with context.database.session() as db:
                account = await db.get(PlatformAccount, account_id)
                assert account
            checks = adapter.checks
            profiles.live = True
            poll = LivePoll(context.database, sessions, profiles, platform)
            await poll.poll(account)
            assert adapter.checks == checks
            async with context.database.session() as db:
                item = next(
                    row for row in (await monitor_page(db)).items if row.account_id == account_id
                )
                cursor = await db.scalar(
                    select(MonitorCursor).where(MonitorCursor.account_id == account_id)
                )
                assert item.state == "LIVE"
                assert item.reason is None
                assert cursor
                assert cursor.state == "LIVE"
                current = await sessions.store.active(platform)
                assert current
                assert current.state == "UNKNOWN"
                live = (
                    await db.scalars(
                        select(LiveSession).where(LiveSession.account_id == account_id)
                    )
                ).one()
                if platform == "douyin":
                    assert live.external_session_key == "111"
                assert live.room_id == ("222" if platform == "douyin" else "333")
                assert live.platform_state == "LIVE"
                account = await db.get(PlatformAccount, account_id)
                assert account
            profiles.live = False
            await poll.poll(account)
            assert adapter.checks == checks
            async with context.database.session() as db:
                item = next(
                    row for row in (await monitor_page(db)).items if row.account_id == account_id
                )
                cursor = await db.scalar(
                    select(MonitorCursor).where(MonitorCursor.account_id == account_id)
                )
                assert item.state == "OFFLINE"
                assert item.reason is None
                assert cursor
                assert cursor.state == "OFFLINE"
            # 同一凭证 ID 上发生新的身份复核，旧观测不能再解除授权复核角标。
            current = await sessions.store.active(platform)
            assert current
            assert await sessions.store.record_check(current, "UNKNOWN")
            async with context.database.session() as db:
                item = next(
                    row for row in (await monitor_page(db)).items if row.account_id == account_id
                )
                assert item.state == "UNKNOWN"
                assert item.reason == "AUTH_CHECKING"
        finally:
            await context.close()

    asyncio.run(exercise())


def _check_cooldown_in_fresh_process(platform: Platform, account_id: UUID, base: datetime) -> None:
    """只继承临时库环境，重建进程、连接池与调度器。"""
    from finintel.collection.live_poll import Changed, LivePoll

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            sessions = await context.platform_sessions(FixtureAdapter())
            poll = LivePoll(context.database, sessions, Profiles(), platform)
            async with context.database.session() as db:
                waiting = await db.get(PlatformAccount, account_id)
                assert waiting
            with patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock:
                clock.now.return_value = base + timedelta(seconds=89)
                with pytest.raises(Changed):
                    await poll.current(waiting)
                clock.now.return_value = base + timedelta(seconds=90)
                await poll.current(waiting)
        finally:
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("late", [True, False])
def test_monitor_cooldown_overlapping_results(platform: Platform, late: bool) -> None:
    """AT-055：取流与状态请求交错完成，保留独立的本人验证与平台冷却。"""
    from sqlalchemy import select

    from finintel.collection.live_poll import LivePoll
    from finintel.collection.monitor_limits import platform_cooldown
    from finintel.collection.rooms import Observation
    from finintel.db.models import Creator, MonitorCursor

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            sessions = await context.platform_sessions(FixtureAdapter())
            poll = LivePoll(context.database, sessions, Profiles(), platform)
            owner = Creator(id=uuid4(), name=f"交错限频 {uuid4()}")
            account = PlatformAccount(
                id=uuid4(),
                creator_id=owner.id,
                platform=platform,
                external_uid=str(uuid4().int),
                live_enabled=True,
            )
            async with context.database.session_factory.begin() as db:
                db.add(owner)
                await db.flush()
                db.add(account)
            base = datetime.now(UTC) + timedelta(days=1)
            with patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock:
                clock.now.return_value = base
                if not late:
                    await poll.capture_limited(account, 90)
                await poll.save(account, Observation(), "VERIFY", None)
                if late:
                    await poll.save(
                        account, Observation(), "LIMITED", 90, started=base - timedelta(seconds=1)
                    )
                await poll.capture_limited(account, 5)
                async with context.database.session() as db:
                    cursor = await db.scalar(
                        select(MonitorCursor).where(MonitorCursor.account_id == account.id)
                    )
                    assert cursor
                    assert cursor.cursor_data["reason"] == "VERIFY"
                    assert cursor.next_poll_at is None
                    assert await db.scalar(
                        platform_cooldown(platform, base + timedelta(seconds=89))
                    )
                    assert not await db.scalar(
                        platform_cooldown(platform, base + timedelta(seconds=90))
                    )
                # 过期后普通失败不应再形成平台级等待。迟到且未给出等待时间也须退避。
                after = base + timedelta(seconds=91)
                clock.now.return_value = after
                await poll.save(account, Observation(), "ERROR", None)
                with patch("finintel.collection.live_poll.random.uniform", return_value=1):
                    await poll.save(account, Observation(), "LIMITED", None, started=base)
                async with context.database.session() as db:
                    assert await db.scalar(
                        platform_cooldown(platform, after + timedelta(seconds=9))
                    )
                    assert not await db.scalar(
                        platform_cooldown(platform, after + timedelta(seconds=900))
                    )
                clock.now.return_value = after + timedelta(seconds=901)
                await poll.save(account, Observation(), "ERROR", None)
        finally:
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("source", ["live", "publication"])
def test_monitor_cooldown_rechecks_waiters_across_accounts(
    platform: Platform, source: str, tmp_path: Path
) -> None:
    """AT-055/058：不连接平台，作品只注入游标，模拟另一账号请求排队后才收到 429。"""
    from unittest.mock import AsyncMock

    from sqlalchemy import select

    from finintel.collection.live_poll import Changed, LivePoll
    from finintel.collection.monitor_limits import platform_cooldown
    from finintel.collection.rooms import Observation
    from finintel.db.models import Creator, MonitorCursor
    from finintel.recording.bili_trial import BiliTrial

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            sessions = await context.platform_sessions(FixtureAdapter())
            other: Platform = "douyin" if platform == "bilibili" else "bilibili"
            owners = [Creator(id=uuid4(), name=f"冷却测试 {uuid4()}") for _ in range(3)]
            sender, waiting, independent = accounts = [
                PlatformAccount(
                    id=uuid4(),
                    creator_id=owner.id,
                    platform=site,
                    external_uid=str(uuid4().int),
                    live_enabled=True,
                    publication_enabled=True,
                )
                for owner, site in zip(owners, (platform, platform, other), strict=True)
            ]
            async with context.database.session_factory.begin() as db:
                db.add_all(owners)
                await db.flush()
                db.add_all(accounts)
            poll = LivePoll(context.database, sessions, Profiles(), platform)

            def media(site: Platform) -> BiliTrial:
                return BiliTrial(
                    uuid4(),
                    context.database,
                    sessions,
                    AsyncMock(),
                    tmp_path,
                    tmp_path / "unused",
                    direct=True,
                    platform=site,
                    provider_room_id="2",
                )

            with (
                patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock,
                patch("finintel.recording.bili_trial.datetime", clock),
            ):
                base = datetime.now(UTC) + timedelta(days=1)
                clock.now.return_value = base
                await poll.current(waiting)
                trial = media(platform)
                assert not await trial._cooling_down()
                if source == "live":
                    await poll.save(sender, Observation(), "LIMITED", 5)
                    await poll.save(
                        sender, Observation(), "LIMITED", 90, started=base - timedelta(seconds=1)
                    )
                    await poll.save(sender, Observation(), "LIMITED", 5)
                else:
                    async with context.database.session_factory.begin() as db:
                        db.add(
                            MonitorCursor(
                                account_id=sender.id,
                                kind=source,
                                state="UNKNOWN",
                                cursor_data={"reason": "LIMITED", "checkpoint": "unchanged"},
                                next_poll_at=base + timedelta(seconds=90),
                            )
                        )
                async with context.database.session_factory.begin() as db:
                    row = await db.get(PlatformAccount, sender.id)
                    assert row
                    row.live_enabled = row.publication_enabled = False
                worker = multiprocessing.get_context("spawn").Process(
                    target=_check_cooldown_in_fresh_process, args=(platform, waiting.id, base)
                )
                worker.start()
                try:
                    await asyncio.to_thread(worker.join, 20)
                    assert worker.exitcode == 0
                finally:
                    if worker.is_alive():
                        worker.terminate()
                        worker.join()
                restarted = LivePoll(context.database, sessions, Profiles(), platform)
                clock.now.return_value = base + timedelta(seconds=89)
                assert await trial._cooling_down()
                assert not await media(other)._cooling_down()
                with pytest.raises(Changed):
                    await poll.current(waiting)
                with patch.object(restarted, "observe", AsyncMock()) as observe:
                    assert await restarted.poll(waiting) is None
                    observe.assert_not_awaited()
                with patch.object(restarted, "poll", AsyncMock()) as submit:
                    await restarted.tick()
                    submit.assert_not_awaited()
                await LivePoll(context.database, sessions, Profiles(), other).current(independent)
                async with context.database.session_factory.begin() as db:
                    row = await db.get(PlatformAccount, sender.id)
                    assert row
                    row.live_enabled = row.publication_enabled = True
                with pytest.raises(Changed):
                    await restarted.current(sender)
                # M2-01 仅验证候选查询可复用同一个条件，不启动作品读取或创建任务。
                async with context.database.session() as db:
                    candidates = select(PlatformAccount.id).where(
                        PlatformAccount.id.in_([sender.id, waiting.id]),
                        PlatformAccount.publication_enabled,
                    )
                    for second, expected in [(89, set()), (90, {sender.id, waiting.id})]:
                        gate = platform_cooldown(platform, base + timedelta(seconds=second))
                        assert set(await db.scalars(candidates.where(~gate.exists()))) == expected
                clock.now.return_value = base + timedelta(seconds=90)
                await restarted.current(waiting)
                assert not await trial._cooling_down()
                async with context.database.session_factory.begin() as db:
                    cursor = await db.scalar(
                        select(MonitorCursor).where(MonitorCursor.account_id == sender.id)
                    )
                    assert cursor
                    assert cursor.next_poll_at == base + timedelta(seconds=90)
                    if source == "publication":
                        assert cursor.cursor_data["checkpoint"] == "unchanged"
                    # 仅还原本例的临时游标和开关，后续测试不继承模拟时间和待调度账号。
                    cursor.next_poll_at = datetime.now(UTC) - timedelta(seconds=1)
                    for target in accounts:
                        row = await db.get(PlatformAccount, target.id)
                        assert row
                        row.live_enabled = row.publication_enabled = False
        finally:
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
@pytest.mark.parametrize("source", ["live", "publication", "overlap", "late"])
def test_monitor_cooldown_survives_unlink(platform: Platform, source: str) -> None:
    """AT-058：解绑清除监控状态，保留平台等待，迟到的 429 也不能重建在监控账号。"""
    from sqlalchemy import delete, select

    from finintel.collection.accounts import archive_account
    from finintel.collection.live_poll import LivePoll
    from finintel.collection.monitor_limits import platform_cooldown
    from finintel.db.models import Creator, MonitorCursor

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        owner = Creator(id=uuid4(), name=f"解绑限频 {uuid4()}")
        account = PlatformAccount(
            id=uuid4(),
            creator_id=owner.id,
            platform=platform,
            external_uid=str(uuid4().int),
            live_enabled=True,
            publication_enabled=True,
        )
        query = select(MonitorCursor).where(MonitorCursor.account_id == account.id)
        base = datetime.now(UTC) + timedelta(days=2)
        deadline = base + timedelta(seconds=90)
        try:
            async with context.database.session_factory.begin() as db:
                db.add(owner)
                await db.flush()
                db.add(account)
                await db.flush()
                for kind in ("live", "publication"):
                    data = {"checkpoint": "old", "last_known": "LIVE"}
                    if source == kind:
                        data["reason"] = "LIMITED"
                    elif source == "overlap" and kind == "live":
                        data.update(reason="VERIFY", limited_until=deadline.isoformat())
                    db.add(
                        MonitorCursor(
                            account_id=account.id,
                            kind=kind,
                            state="UNKNOWN",
                            cursor_data=data,
                            next_poll_at=deadline if source == kind else None,
                            last_success_at=base - timedelta(minutes=1),
                        )
                    )
            async with context.database.session_factory.begin() as db:
                row = await db.get(PlatformAccount, account.id, with_for_update=True)
                assert row
                await archive_account(db, row)
            async with context.database.session() as db:
                if source == "late":
                    assert not await db.scalar(query)
                else:
                    assert await db.scalar(
                        platform_cooldown(platform, base + timedelta(seconds=89))
                    )
            sessions = await context.platform_sessions(FixtureAdapter())
            poll = LivePoll(context.database, sessions, Profiles(), platform)
            with patch("finintel.collection.live_poll.datetime", wraps=datetime) as clock:
                clock.now.return_value = base
                if source == "late":
                    await poll.capture_limited(account, 90)
                await poll.capture_limited(account, 5)
            async with context.database.session() as db:
                cursors = list(await db.scalars(query))
                assert cursors
                for cursor in cursors:
                    assert cursor.state == "ARCHIVED"
                    assert cursor.next_poll_at is None
                    assert cursor.last_success_at is None
                    assert set(cursor.cursor_data) == {"limited_until"}
                assert await db.scalar(platform_cooldown(platform, base + timedelta(seconds=89)))
                assert not await db.scalar(platform_cooldown(platform, deadline))
        finally:
            async with context.database.session_factory.begin() as db:
                await db.execute(
                    delete(MonitorCursor).where(MonitorCursor.account_id == account.id)
                )
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_runtime_interval_only_applies_to_idle_accounts(platform: Platform) -> None:
    from sqlalchemy import delete, select

    from finintel.collection.live_poll import LivePoll
    from finintel.collection.rooms import Observation
    from finintel.db.models import Creator, MonitorCursor, Setting
    from finintel.runtime_settings import STORAGE_KEY

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            sessions = await context.platform_sessions(FixtureAdapter())
            owner = Creator(id=uuid4(), name=f"离线间隔 {platform}")
            account = PlatformAccount(
                id=uuid4(),
                creator_id=owner.id,
                platform=platform,
                external_uid=str(uuid4().int),
                room_id="333" if platform == "bilibili" else None,
                web_rid="222" if platform == "douyin" else None,
                platform_user_id=str(uuid4().int) if platform == "douyin" else None,
                room_binding_state="VERIFIED",
                live_enabled=True,
            )
            async with context.database.session_factory.begin() as db:
                db.add(owner)
                await db.flush()
                db.add(account)
                db.add(Setting(key=STORAGE_KEY, value={"values": {"poll_seconds": 45}}))

            poll = LivePoll(context.database, sessions, Profiles(), platform)
            old = await sessions.store.active(platform)
            assert await sessions.store.save_verified(platform, b"interval-fixture", expected=old)
            lease = await sessions.acquire(platform)
            credential = await sessions.store.active(platform)
            assert credential
            binding = "333" if platform == "bilibili" else "222"
            offline = Observation("OFFLINE", binding=binding)
            live = Observation("LIVE", "111" if platform == "douyin" else None, binding)
            for result, reason, delay, expected in [
                (offline, None, None, 45),
                (Observation(), "ERROR", None, 5),
                (live, None, None, 5),
                (offline, None, None, 5),
                (Observation(), "LIMITED", 120, 120),
            ]:
                await poll.save(
                    account,
                    result,
                    reason,
                    delay,
                    verified=(lease, credential),
                    diagnostic="NO_RESPONSE" if reason == "ERROR" else None,
                )
                async with context.database.session_factory.begin() as db:
                    cursor = await db.scalar(
                        select(MonitorCursor).where(MonitorCursor.account_id == account.id)
                    )
                    assert cursor
                    assert cursor.next_poll_at
                    assert cursor.next_poll_at - datetime.fromisoformat(
                        str(cursor.cursor_data["checked"])
                    ) == timedelta(seconds=expected)
                    if reason == "LIMITED":
                        cursor.next_poll_at = datetime.now(UTC) - timedelta(seconds=1)
        finally:
            async with context.database.session_factory.begin() as db:
                await db.execute(delete(Setting).where(Setting.key == STORAGE_KEY))
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_transient_poll_failure_persists_shared_fast_retry_and_respects_rate_limit(
    platform: Platform,
) -> None:
    from sqlalchemy import select

    from finintel.collection.live_poll import LivePoll
    from finintel.collection.rooms import Observation
    from finintel.db.models import Creator, MonitorCursor

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            sessions = await context.platform_sessions(FixtureAdapter())
            owner = Creator(id=uuid4(), name=f"临时失败恢复 {platform}")
            account = PlatformAccount(
                id=uuid4(),
                creator_id=owner.id,
                platform=platform,
                external_uid=str(uuid4().int),
                room_id="333" if platform == "bilibili" else None,
                web_rid="222" if platform == "douyin" else None,
                platform_user_id=str(uuid4().int) if platform == "douyin" else None,
                room_binding_state="VERIFIED",
                live_enabled=True,
            )
            async with context.database.session_factory.begin() as db:
                db.add(owner)
                await db.flush()
                db.add(account)
            poll = LivePoll(context.database, sessions, Profiles(), platform)
            for expected in (5, 5, 10, 10, 15, 15):
                await poll.save(account, Observation(), "ERROR", None, diagnostic="NO_RESPONSE")
                async with context.database.session() as db:
                    cursor = await db.scalar(
                        select(MonitorCursor).where(MonitorCursor.account_id == account.id)
                    )
                    assert cursor
                    assert cursor.next_poll_at
                    assert cursor.state == "UNKNOWN"
                    assert cursor.cursor_data["reason"] == "ERROR"
                    assert cursor.next_poll_at - datetime.fromisoformat(
                        str(cursor.cursor_data["checked"])
                    ) == timedelta(seconds=expected)
            await poll.save(account, Observation(), "LIMITED", 120)
            async with context.database.session_factory.begin() as db:
                cursor = await db.scalar(
                    select(MonitorCursor).where(MonitorCursor.account_id == account.id)
                )
                assert cursor
                assert cursor.next_poll_at
                assert cursor.cursor_data["reason"] == "LIMITED"
                assert cursor.next_poll_at - datetime.fromisoformat(
                    str(cursor.cursor_data["checked"])
                ) == timedelta(seconds=120)
                # 此用例与后续监控验收共用临时库，不向其他用例遗留平台级冷却。
                cursor.next_poll_at = datetime.now(UTC) - timedelta(seconds=1)
        finally:
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
@pytest.mark.parametrize("binding_changed", [False, True])
def test_verified_douyin_enter_discovers_live_before_uid_status(binding_changed: bool) -> None:
    class EnterFirstProfiles(Profiles):
        owner = "sec-enter-rebind" if binding_changed else "sec-enter-first"
        provider_room_id = 111
        web_rid = "220"
        enters = 0
        enter_ready = False

        async def profile_identity(
            self, platform: Platform, external_uid: str, state: bytes
        ) -> ProfileIdentity:
            assert platform == "douyin"
            assert external_uid == self.owner
            return ProfileIdentity(
                "703" if binding_changed else "702",
                {"nickname": "房间先开播", "unique_id": self.owner},
            )

        async def douyin_enter(self, room: str, state: bytes) -> dict[str, object]:
            assert room == "220"
            self.enters += 1
            if not self.enter_ready:
                return {"status_code": 0, "data": {"data": []}}
            return {
                "status_code": 0,
                "data": {
                    "user": {"sec_uid": self.owner},
                    "data": [
                        {
                            "id_str": "111",
                            "status": 4 if binding_changed else 2,
                            "title": "官方房间先确认",
                            "owner": {"sec_uid": self.owner, "web_rid": "220"},
                        }
                    ],
                },
            }

    async def exercise() -> None:
        from sqlalchemy import select

        from finintel.collection.live_poll import LivePoll
        from finintel.db.models import LiveSession, MonitorCursor

        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            sessions = await context.platform_sessions(FixtureAdapter())
            profiles = EnterFirstProfiles()
            accounts = AccountStore(context.database, sessions, profiles)
            old = await sessions.store.active("douyin")
            assert await sessions.store.save_verified("douyin", b"verified-fixture", expected=old)
            creator = await accounts.create("官方房间发现样本")
            account_id = await accounts.attach(
                creator,
                "douyin",
                f"https://www.douyin.com/user/{profiles.owner}",
                live=True,
                publications=False,
            )
            async with context.database.session() as db:
                account = await db.get(PlatformAccount, account_id)
                assert account
                assert account.room_binding_state == "VERIFIED"
                assert account.web_rid == "220"

            # 真实事故形状：enter 为空、数字 UID 返回未开播时保存 UNKNOWN；
            # 下一轮房间确认 LIVE 后立即建场，即使媒体 URL 还未发布。
            profiles.live = False
            reflows = profiles.reflows
            poll = LivePoll(context.database, sessions, profiles, "douyin")
            await poll.poll(account)
            assert profiles.enters == 1
            async with context.database.session() as db:
                cursor = await db.scalar(
                    select(MonitorCursor).where(MonitorCursor.account_id == account_id)
                )
                assert cursor
                assert cursor.state == "UNKNOWN"
                assert cursor.cursor_data["diagnostic"] == "OFFLINE_UNCONFIRMED"
                assert not await db.scalar(
                    select(LiveSession.id).where(LiveSession.account_id == account_id)
                )
            profiles.enter_ready = True
            if binding_changed:
                # 已核验旧长期房间明确离线，新场须由数字 UID + reflow
                # 自动取得新长期房间并持久化后才能交接录制。
                profiles.live = True
                profiles.provider_room_id = 112
                profiles.web_rid = "221"
            await poll.poll(account)
            assert profiles.enters == 2
            assert profiles.reflows == reflows + int(binding_changed)
            async with context.database.session() as db:
                updated = await db.get(PlatformAccount, account_id)
                assert updated
                assert updated.web_rid == profiles.web_rid
                assert updated.room_id_source == "DOUYIN_PROFILE"
                assert updated.room_binding_revision == account.room_binding_revision + int(
                    binding_changed
                )
                live = (
                    await db.scalars(
                        select(LiveSession).where(LiveSession.account_id == account_id)
                    )
                ).one()
                assert live.state == "ACTIVE"
                assert live.platform_state == "LIVE"
                assert live.external_session_key == str(profiles.provider_room_id)
                assert live.room_id == profiles.web_rid
                assert live.platform_title == (
                    "抖音直播 112" if binding_changed else "官方房间先确认"
                )
                cursor = await db.scalar(
                    select(MonitorCursor).where(MonitorCursor.account_id == account_id)
                )
                assert cursor
                assert cursor.state == "LIVE"
                assert cursor.cursor_data["provider_room_id"] == str(profiles.provider_room_id)
            assert poll.capture_hints[live.id][1] == ("reflow" if binding_changed else "enter")
            assert poll.capture_hints[live.id][2]["status_code"] == 0
        finally:
            await context.close()

    asyncio.run(exercise())


@pytest.mark.usefixtures("collector_env")
def test_bili_direct_and_manual_lookup() -> None:
    class Rooms(Profiles):
        spaces = 0
        owner_mid = "99001"
        canonical = "500"
        paused = False

        def __init__(self) -> None:
            self.requests: list[str] = []
            self.started = asyncio.Event()
            self.resume = asyncio.Event()

        async def profile_identity(
            self, platform: Platform, external_uid: str, state: bytes
        ) -> ProfileIdentity:
            self.spaces += 1
            return ProfileIdentity(external_uid, {})

        async def bilibili_room(self, room_id: str, state: bytes) -> dict[str, object]:
            self.requests.append(room_id)
            if self.failures:
                raise TimeoutError
            if self.paused:
                self.started.set()
                await self.resume.wait()
            return {
                "code": 0,
                "data": {"uid": self.owner_mid, "room_id": self.canonical, "live_status": 0},
            }

    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            sessions = await context.platform_sessions(FixtureAdapter())
            assert await sessions.store.save_verified(
                "bilibili", b"verified-fixture", expected=await sessions.store.active("bilibili")
            )
            rooms = Rooms()
            store = AccountStore(context.database, sessions, rooms)
            creator = await store.create("直查测试")
            aid = await store.attach(
                creator,
                "bilibili",
                "https://space.bilibili.com/99001",
                live=False,
                publications=True,
            )

            async def manual(number: str) -> int:
                async with context.database.session() as db, db.begin():
                    row = await db.get(PlatformAccount, aid, with_for_update=True)
                    assert row
                    row.room_id = number
                    row.room_id_source = "MANUAL"
                    row.room_binding_state = "UNRESOLVED"
                    row.room_binding_revision += 1
                    return row.room_binding_revision

            def command(version: int) -> Refresh:
                return Refresh(
                    account_id=aid, revision=version, key=uuid4().hex * 2, checksum="f" * 64
                )

            assert rooms.spaces == 1
            assert not rooms.requests
            assert (await store.refresh(aid, 1)).status == "UNKNOWN"
            assert rooms.spaces == 2
            assert not rooms.requests
            rev = await manual("400")
            rooms.failures = True
            assert (await store.refresh(aid, rev, command(rev))).error == "NETWORK_UNKNOWN"
            rooms.failures = False
            rooms.owner_mid = "99999"
            assert (await store.refresh(aid, rev + 1, command(rev + 1))).error == "TARGET_MISMATCH"
            async with context.database.session() as db:
                row = await db.get(PlatformAccount, aid)
                assert row
                assert row.room_id == "400"
                assert row.room_id_source == "MANUAL"
                assert row.room_binding_state == "UNRESOLVED"

            rooms.owner_mid = "99001"
            rooms.paused = True
            pending = asyncio.create_task(store.refresh(aid, rev + 2, command(rev + 2)))
            await asyncio.wait_for(rooms.started.wait(), 3)
            rev = await manual("401")
            rooms.resume.set()
            with pytest.raises(StaleBinding):
                await pending
            confirmed = await store.refresh(aid, rev, command(rev))
            assert confirmed.binding == "500"
            assert confirmed.status == "OFFLINE"
            async with context.database.session() as db:
                row = await db.get(PlatformAccount, aid)
                assert row
                assert row.room_id == "500"
                assert row.room_id_source == "BILIBILI_PROFILE_API"
                assert row.room_binding_state == "VERIFIED"
            with pytest.raises(ValueError, match="已自动绑定"):
                await store.refresh(aid, rev + 1, command(rev + 1))
            assert (await store.refresh(aid, rev + 1)).status == "OFFLINE"
            rooms.canonical = "501"
            assert (await store.refresh(aid, rev + 2)).error == "TARGET_MISMATCH"
            async with context.database.session() as db:
                row = await db.get(PlatformAccount, aid)
                assert row
                assert row.room_id == "500"
                assert row.room_binding_state == "INVALID"
            assert rooms.spaces == 2
            assert rooms.requests == ["400", "400", "400", "401", "500", "500"]
        finally:
            await context.close()

    asyncio.run(exercise())


def test_auth_atomicity_and_function_permissions() -> None:
    query = "SELECT finintel.commit_platform_auth('douyin',NULL,NULL,NULL,NULL,NULL)"
    for role in ("app", "backup"):
        with connect(role) as connection, pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(query)
    with connect("owner") as owner, connect("collector") as collector:
        old = owner.execute("""SELECT id,ciphertext FROM finintel.platform_credentials
            WHERE platform='douyin' AND revoked_at IS NULL""").fetchone()
        if not old:
            old = owner.execute("""INSERT INTO finintel.platform_credentials
                (platform,ciphertext,key_id,state) VALUES ('douyin','before','v1','VALID')
                RETURNING id,ciphertext""").fetchone()
        assert old
        scan = owner.execute("""INSERT INTO finintel.auth_sessions(platform,state,expires_at)
            VALUES ('douyin','scanned',now()+interval '1 minute') RETURNING id""").fetchone()
        assert scan
        with pytest.raises(psycopg.errors.UniqueViolation):
            owner.execute("""INSERT INTO finintel.auth_sessions(platform,state,expires_at)
                VALUES ('douyin','pending',now()+interval '1 minute')""")
        before = owner.execute("""SELECT last_id,(SELECT count(*) FROM finintel.audit_log)
            FROM finintel.event_cursor""").fetchone()
        owner.execute("""ALTER TABLE finintel.domain_events ADD CONSTRAINT test_fail_event
            CHECK(topic<>'auth.updated') NOT VALID""")
        try:
            with pytest.raises(psycopg.errors.CheckViolation):
                collector.execute(
                    """SELECT finintel.commit_platform_auth(
                    'douyin',%s,%s,%s,'after'::bytea,'v2')""",
                    (scan[0], *old),
                )
            assert (
                owner.execute("""SELECT last_id,(SELECT count(*) FROM finintel.audit_log)
                FROM finintel.event_cursor""").fetchone()
                == before
            )
            assert (
                owner.execute(
                    """SELECT id,ciphertext FROM finintel.platform_credentials
                WHERE id=%s""",
                    (old[0],),
                ).fetchone()
                == old
            )
            assert owner.execute(
                "SELECT state FROM finintel.auth_sessions WHERE id=%s", (scan[0],)
            ).fetchone() == ("scanned",)
        finally:
            owner.execute("ALTER TABLE finintel.domain_events DROP CONSTRAINT test_fail_event")
            owner.execute(
                "UPDATE finintel.auth_sessions SET state='cancelled' WHERE id=%s", (scan[0],)
            )


@pytest.mark.usefixtures("collector_env")
def test_creator_management(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for field in ("PLATFORM_KEY_FILE", "COLLECTOR_DB_PASSWORD_FILE"):
        monkeypatch.delenv("FININTEL_" + field)
    for field in ("SESSION_KEY_FILE", "PROVIDER_KEY_FILE"):
        key = tmp_path / field
        key.write_bytes((tmp_path / "platform_key").read_bytes())
        key.chmod(0o400)
        monkeypatch.setenv("FININTEL_" + field, str(key))

    async def exercise() -> None:
        api = await RuntimeContext.build(Role.API)
        app = create_app(runtime=api)
        origin = "http://localhost:8080"
        try:
            async with (
                app.router.lifespan_context(app),
                httpx.AsyncClient(
                    transport=httpx.ASGITransport(app=app),
                    base_url=origin + "/api/v1/",
                    headers={"Origin": origin},
                ) as client,
            ):
                assert (await client.get("creators")).status_code == 401
                csrf = (await client.get("session")).json()["csrf_token"]
                headers = {"X-CSRF-Token": csrf, "Idempotency-Key": "create-fixture"}
                body = {"name": "  档案测试  "}
                assert (await client.post("creators", json=body)).status_code in (403, 422)
                first, second = await asyncio.gather(
                    *(client.post("creators", json=body, headers=headers) for _ in range(2))
                )
                assert first.status_code == second.status_code == 200
                assert first.json() == second.json()
                assert first.json()["name"] == "档案测试"
                assert first.headers["etag"] == '"creator-revision-0"'
                conflict = await client.post("creators", json={"name": "其他"}, headers=headers)
                assert conflict.status_code == 409
                creator = first.json()["id"]
                path = f"creators/{creator}"
                assert (await client.get(path + "/accounts")).json()["items"] == []
                unavailable = await client.post(
                    path + "/accounts",
                    headers=headers,
                    json={
                        "platform": "bilibili",
                        "profile_url": "https://space.bilibili.com/77",
                        "live_enabled": False,
                        "publication_enabled": True,
                    },
                )
                assert unavailable.status_code == 503
                assert (
                    await client.patch(path, headers=headers, json={"active": False})
                ).status_code == 400
                headers["If-Match"] = first.headers["etag"]
                for invalid in ({}, {"name": None}, {"name": "   "}, {"room_id": "33"}):
                    assert (
                        await client.patch(path, headers=headers, json=invalid)
                    ).status_code == 422
                changes = await asyncio.gather(
                    *(
                        client.patch(path, headers=headers, json={"name": name})
                        for name in ("甲", "乙")
                    )
                )
                assert sorted(r.status_code for r in changes) == [200, 412]
                assert (
                    await client.post("creators", headers=headers, json=body)
                ).json() == first.json()
                headers["If-Match"] = (await client.get(path)).headers["etag"]
                with connect("app") as db:
                    accounts = db.execute(
                        """INSERT INTO finintel.platform_accounts
                        (creator_id,platform,external_uid,platform_user_id)
                        VALUES (%s,'douyin','sec-creator','144'),(%s,'bilibili','588',NULL)
                        RETURNING id""",
                        (creator, creator),
                    ).fetchall()
                    other = db.execute(
                        "SELECT id FROM finintel.platform_accounts WHERE creator_id<>%s LIMIT 1",
                        (creator,),
                    ).fetchone()
                    assert other
                live = path + "/live-platform"
                invalid_owner = await client.patch(
                    live, json={"account_id": str(other[0])}, headers=headers
                )
                assert invalid_owner.status_code == 404
                for account, platform in zip(accounts, ("douyin", "bilibili"), strict=True):
                    change = await client.patch(
                        live, json={"account_id": str(account[0])}, headers=headers
                    )
                    assert change.status_code == 200
                    assert change.json()["live_platform"] == platform
                    headers["If-Match"] = change.headers["etag"]
                listing = (await client.get(path + "/accounts")).json()["items"]
                assert sum(row["live_enabled"] for row in listing) == 1
                douyin = next(row for row in listing if row["platform"] == "douyin")
                assert douyin["web_rid"] is None
                assert douyin["platform_user_id"] == "144"
                account_path = "accounts/" + douyin["id"]
                account_headers = {
                    **headers,
                    "If-Match": f'"account-revision-{douyin["revision"]}"',
                }
                for status in (200, 412):
                    updated = await client.patch(
                        account_path, headers=account_headers, json={"publication_enabled": False}
                    )
                    assert updated.status_code == status
                # 通过账号接口开启另一平台，两个开关独立，列表和快照仍一博主一行。
                fresh = (await client.get(path + "/accounts")).json()["items"]
                dy = next(row for row in fresh if row["platform"] == "douyin")
                dy_headers = {**headers, "If-Match": f'"account-revision-{dy["revision"]}"'}
                both = await client.patch(
                    account_path, headers=dy_headers, json={"live_enabled": True}
                )
                assert both.status_code == 200
                assert both.json()["live_enabled"]
                listing = (await client.get(path + "/accounts")).json()["items"]
                assert all(row["live_enabled"] for row in listing)
                page = (await client.get("creators", params={"q": creator})).json()
                assert [row["id"] for row in page["items"]] == [creator]
                assert len(page["accounts"]) == 2
                assert (
                    sum(
                        row["id"] == creator
                        for row in (await client.get("snapshot")).json()["creators"]
                    )
                    == 1
                )
                dy_headers["If-Match"] = both.headers["etag"]
                disabled = await client.patch(
                    account_path, headers=dy_headers, json={"live_enabled": False}
                )
                assert disabled.status_code == 200
                listing = (await client.get(path + "/accounts")).json()["items"]
                assert [row["platform"] for row in listing if row["live_enabled"]] == ["bilibili"]
                headers["If-Match"] = (await client.get(path)).headers["etag"]
                await verify_after_live(
                    client, path, headers, str(accounts[1][0]), str(accounts[0][0])
                )
                headers["If-Match"] = (await client.get(path)).headers["etag"]
                off = await client.patch(live, json={"account_id": None}, headers=headers)
                assert off.json()["live_platform"] is None
                snapshot = (await client.get("snapshot")).json()
                assert off.json() in snapshot["creators"]
                page = (await client.get("creators?limit=1")).json()
                assert page["next_cursor"]
                more = (await client.get("creators", params={"cursor": page["next_cursor"]})).json()
                assert page["items"][0] not in more["items"]
                directory = page["accounts"] + more["accounts"]
                assert sum(item["creator_id"] == creator for item in directory) == 2
                assert all(
                    item["creator_id"] == page["items"][0]["id"] for item in page["accounts"]
                )
                assert (
                    await client.delete(account_path, headers=account_headers)
                ).status_code == 412
                latest = (await client.get(path + "/accounts")).json()["items"]
                assert (await client.delete(account_path)).status_code == 422
                revision = next(r["revision"] for r in latest if r["id"] == douyin["id"])
                account_headers["If-Match"] = f'"account-revision-{revision}"'
                assert (
                    await client.delete(
                        account_path, headers={**account_headers, "X-CSRF-Token": "wrong"}
                    )
                ).status_code == 403
                assert (
                    await client.delete(account_path, headers=account_headers)
                ).status_code == 204
                assert (
                    await client.patch(
                        account_path, headers=account_headers, json={"publication_enabled": True}
                    )
                ).status_code == 404
                assert len((await client.get(path + "/accounts")).json()["items"]) == 1
                headers["If-Match"] = off.headers["etag"]
                assert (await client.delete(path, headers=headers)).status_code == 412
                headers["If-Match"] = (await client.get(path)).headers["etag"]
                assert (
                    await client.patch(live, headers=headers, json={"account_id": douyin["id"]})
                ).status_code == 404
                assert (await client.delete(path, headers=headers)).status_code == 204
                assert (await client.get(path)).status_code == 404
                assert all(
                    r["id"] != creator for r in (await client.get("snapshot")).json()["creators"]
                )
                with connect("app") as db:
                    assert db.execute(
                        """SELECT count(*) FROM finintel.platform_accounts
                    WHERE creator_id=%s AND archived_at IS NOT NULL
                    AND NOT live_enabled AND NOT publication_enabled""",
                        (creator,),
                    ).fetchone() == (2,)
        finally:
            await api.close()

    asyncio.run(exercise())


async def verify_after_live(
    client: httpx.AsyncClient, path: str, headers: dict[str, str], source: str, target: str
) -> None:
    creator = path.split("/")[-1]
    sid = str(uuid4())
    with connect("app") as db:
        db.execute(
            """WITH c AS (INSERT INTO finintel.contents(creator_id,kind,title,state)
            VALUES (%s,'live','延迟操作','ACTIVE') RETURNING id,creator_id)
            INSERT INTO finintel.live_sessions(id,content_id,creator_id,account_id,room_id,
            platform_state,state,detected_at,clock_origin_at)
            SELECT %s,id,creator_id,%s,'333','LIVE','ACTIVE',now(),now() FROM c""",
            (creator, sid, source),
        )
        db.execute(
            """INSERT INTO finintel.monitor_cursors(account_id,kind,state,cursor_data)
               VALUES (%s,'live','LIVE',%s::jsonb)""",
            (source, json.dumps({"session_id": sid})),
        )
    endpoint = path + "/after-live"
    assert (await client.get(path)).json()["active_session_id"] == sid
    h = dict(headers)
    for action in ("disable", "deactivate", "switch"):
        body = {"session_id": sid, "action": action}
        if action == "switch":
            body["target_id"] = target
        result = await client.put(endpoint, json=body, headers=h)
        assert result.status_code == 200
        assert result.json()["after_live"]["action"] == action
        assert result.json()["live_platform"] == "bilibili"
        assert result.json()["active"]
        cancel = {"session_id": sid, "action": "cancel"}
        assert (await client.put(endpoint, json=cancel, headers=h)).status_code == 412
        h["If-Match"] = result.headers["etag"]
        assert (await client.put(endpoint, json=body, headers=h)).status_code == 409
        cancelled = await client.put(endpoint, json=cancel, headers=h)
        assert cancelled.json()["after_live"] is None
        events = (await client.get(path)).json()["after_live_history"]
        assert [event["status"] for event in events[:2]] == ["cancelled", "scheduled"]
        assert events[0]["action"] == action
        assert events[0]["session_id"] == sid
        assert events[0]["platform"] == "bilibili"
        assert events[0]["reason"] is None
        assert events[0]["at"] >= events[1]["at"]
        listing = (await client.get("creators")).json()["items"]
        item = next(item for item in listing if item["id"] == creator)
        assert item["after_live_history"] == events[:1]
        h["If-Match"] = cancelled.headers["etag"]
    for bad in (source, str(uuid4())):
        assert (
            await client.put(endpoint, json={**body, "target_id": bad}, headers=h)
        ).status_code == 409


async def verify_profile_creation(client: httpx.AsyncClient, csrf: str) -> None:
    path = "creators/from-profile"
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": "from-profile"}
    link = {"platform": "douyin", "profile_url": "https://www.douyin.com/user/sec-new-profile"}

    async def count() -> int:
        return int((await client.get("creators")).json()["total_count"])

    before = await count()
    assert (await client.post(path + "/preview", json=link)).status_code in (403, 422)
    invalid = {**link, "profile_url": "https://live.douyin.com/222"}
    assert (await client.post(path + "/preview", headers=headers, json=invalid)).status_code == 422
    preview = await client.post(path + "/preview", headers=headers, json=link)
    assert preview.status_code == 200, preview.text
    assert preview.json() == {
        "uid": "9987",
        "nickname": "主页直添",
        "external_id": "sec-new-profile",
        "owner_id": None,
        "owner_name": None,
    }
    assert await count() == before
    add = {
        **link,
        "uid": "9987",
        "external_id": "sec-new-profile",
        "name": "直添测试",
        "live_enabled": False,
        "publication_enabled": True,
    }
    assert (await client.post(path, headers=headers, json={**add, "uid": "12"})).status_code == 412
    assert await count() == before
    result = await client.post(path, headers=headers, json=add)
    assert result.status_code == 200, result.text
    assert (await client.post(path, headers=headers, json=add)).json() == result.json()
    assert result.json()["publication_enabled"]
    assert not result.json()["live_enabled"]
    owner = (await client.post(path + "/preview", headers=headers, json=link)).json()
    assert owner["owner_id"] == result.json()["creator_id"]
    assert owner["owner_name"] == "直添测试"
    headers["Idempotency-Key"] = "duplicate"
    assert (await client.post(path, headers=headers, json=add)).status_code in (409, 412)
    assert await count() == before + 1


async def verify_binding(client: httpx.AsyncClient, csrf: str, profiles: Profiles) -> None:
    headers = {"X-CSRF-Token": csrf, "Idempotency-Key": "creator-binding"}
    created = await client.post("creators", json={"name": "绑定测试"}, headers=headers)
    url = "creators/" + created.json()["id"] + "/accounts"
    body = {
        "platform": "douyin",
        "profile_url": "https://www.douyin.com/user/sec-api",
        "live_enabled": False,
        "publication_enabled": True,
    }
    headers["Idempotency-Key"] = "bind-example"
    for invalid in (
        {"room_id": "111"},
        {"profile_url": "https://live.douyin.com/222"},
        {"platform": "bilibili"},
    ):
        rejected = await client.post(url, json={**body, **invalid}, headers=headers)
        assert rejected.status_code == 422
    missing = await client.post(
        url,
        headers=headers,
        json={**body, "platform": "bilibili", "profile_url": "https://space.bilibili.com/999"},
    )
    assert missing.status_code == 409
    assert (await client.get(url)).json()["items"] == []
    with connect("app") as db:
        db.execute("""WITH c AS (INSERT INTO finintel.creators(name)
            VALUES ('已有博主') RETURNING id)
        INSERT INTO finintel.platform_accounts(creator_id,platform,external_uid)
        SELECT id,'bilibili','9100088' FROM c""")
    duplicate = {
        **body,
        "platform": "bilibili",
        "profile_url": "https://space.bilibili.com/9100088/",
    }
    with patch("finintel.collection.creator_api.call_collector") as collector:
        rejected = await client.post(url, json=duplicate, headers=headers)
        assert rejected.status_code == 409
        assert "B站 UID 9100088 已绑定到博主「已有博主」" in rejected.json()["detail"]
        collector.assert_not_called()
    assert (await client.get(url)).json()["items"] == []
    profiles.failures = True
    bound = await client.post(url, json=body, headers=headers)
    assert bound.status_code == 200
    row = (await client.get(url)).json()["items"][0]
    assert row["id"] == bound.json()["id"]
    assert row["room_error_code"] == "NETWORK_UNKNOWN"
    assert row["platform_user_id"] == "88"
    assert row["web_rid"] is None
    assert (await client.post(url, json=body, headers=headers)).json() == bound.json()
    same = await client.post(url, json=body, headers={**headers, "Idempotency-Key": "same-owner"})
    assert same.status_code == 409
    assert "无需重复添加" in same.json()["detail"]
    conflict = await client.post(url, json={**body, "publication_enabled": False}, headers=headers)
    assert conflict.status_code == 409
    profiles.failures = False
    refresh = "accounts/" + row["id"] + "/room-binding/refresh"
    headers["Idempotency-Key"] = "refresh-example"
    assert (await client.post(refresh, headers=headers)).status_code == 400
    headers["If-Match"] = f'"account-revision-{row["revision"]}"'
    manual = await client.post(refresh, headers=headers, json={"web_rid": "222"})
    assert manual.status_code == 422
    target = "accounts/" + row["id"]
    for bad in ("0", "123x", "1" * 33):
        assert (
            await client.patch(target, headers=headers, json={"manual_room_id": bad})
        ).status_code == 422
    saved = await client.patch(target, headers=headers, json={"manual_room_id": "987"})
    assert saved.status_code == 200
    assert saved.json()["room_id_source"] == "MANUAL"
    assert saved.json()["web_rid"] == "987"
    assert saved.json()["room_id"] is None
    assert (await client.post(refresh, headers=headers)).status_code == 412
    headers["If-Match"] = saved.headers["etag"]
    headers["Idempotency-Key"] = "manual-offline"
    profiles.live = False
    offline = await client.post(refresh, headers=headers)
    assert offline.status_code == 200
    assert offline.json()["web_rid"] == "987"
    assert offline.json()["room_id_source"] == "MANUAL"
    assert offline.json()["live_status"] == "OFFLINE"
    profiles.live = True
    headers["If-Match"] = f'"account-revision-{offline.json()["revision"]}"'
    headers["Idempotency-Key"] = "manual-verified"
    verified = await client.post(refresh, headers=headers)
    assert verified.status_code == 200
    assert verified.json()["web_rid"] == "222"
    assert verified.json()["room_binding_state"] == "VERIFIED"
    assert (await client.post(refresh, headers=headers)).json() == verified.json()
    headers["Idempotency-Key"] = "stale-example"
    assert (await client.post(refresh, headers=headers)).status_code == 412
    assert profiles.reflows == 1
    profiles.failures = True
    headers["If-Match"] = f'"account-revision-{verified.json()["revision"]}"'
    headers["Idempotency-Key"] = "failed-refresh"
    assert (await client.post(refresh, headers=headers)).status_code == 409
    assert (
        await client.patch(target, headers=headers, json={"manual_room_id": "987"})
    ).status_code == 409
    assert (await client.get(url)).json()["items"][0]["web_rid"] == "222"
    assert len((await client.get(url)).json()["items"]) == 1

    replace = url + "/" + row["id"] + "/replace"
    headers["Idempotency-Key"] = "replace-example"
    new = {"platform": "douyin", "profile_url": "https://www.douyin.com/user/sec-replace"}
    assert (
        await client.post(replace, headers={**headers, "If-Match": saved.headers["etag"]}, json=new)
    ).status_code == 412
    invalid = {**new, "profile_url": "https://www.douyin.com/user/sec-invalid"}
    assert (await client.post(replace, headers=headers, json=invalid)).status_code == 409
    assert (await client.get(url)).json()["items"][0]["id"] == row["id"]
    with connect("app") as db:
        db.execute("""WITH c AS (INSERT INTO finintel.creators(name)
            VALUES ('另一博主') RETURNING id)
        INSERT INTO finintel.platform_accounts(creator_id,platform,external_uid,platform_user_id)
        SELECT id,'douyin','sec-taken','90' FROM c""")
    taken = {**new, "profile_url": "https://www.douyin.com/user/sec-taken"}
    rejected = await client.post(replace, headers=headers, json=taken)
    assert rejected.status_code == 409
    assert "已绑定到博主「另一博主」" in rejected.json()["detail"]
    assert "sec-taken" not in rejected.json()["detail"]
    original = (await client.get(url)).json()["items"]
    assert [item["id"] for item in original] == [row["id"]]
    assert original[0]["publication_enabled"]
    with connect("app") as db:
        db.execute(
            """WITH c AS (INSERT INTO finintel.contents(creator_id,kind,title,state)
        VALUES (%s,'live','测试','ACTIVE') RETURNING id,creator_id)
        INSERT INTO finintel.live_sessions(content_id,creator_id,account_id,room_id,
            platform_state,state,detected_at,clock_origin_at)
        SELECT id,creator_id,%s,'222','LIVE','ACTIVE',now(),now() FROM c""",
            (row["creator_id"], row["id"]),
        )
        session_row = db.execute(
            "SELECT id FROM finintel.live_sessions WHERE account_id=%s", (row["id"],)
        ).fetchone()
        assert session_row
        sid = str(session_row[0])
        db.execute(
            """INSERT INTO finintel.recording_runs(session_id,run_no,fence,state,started_at)
                   VALUES (%s,1,1,'RECORDING',now())""",
            (sid,),
        )
    assert (await client.get(url)).json()["items"][0]["recording_session_id"] == str(sid)
    stop = f"live-sessions/{sid}/recording-stop"
    assert (await client.get(stop)).json() == {"state": "ACTIVE"}
    check = replace + "/preview"
    assert (
        await client.post(check, headers=headers, json={**invalid, "session_id": sid})
    ).status_code == 409
    preview = await client.post(check, headers=headers, json={**new, "session_id": sid})
    assert preview.status_code == 200, preview.text
    proof = preview.json()
    assert proof["session_id"] == sid
    assert proof["external_id"] == "sec-replace"
    stale = {**new, "confirm_stop": {**proof, "uid": "99999999999"}}
    assert (await client.post(replace, headers=headers, json=stale)).status_code == 412
    assert (await client.get(stop)).json() == {"state": "ACTIVE"}
    assert (await client.get(url)).json()["items"][0]["id"] == row["id"]
    assert (await client.put(stop)).status_code == 422
    assert (await client.put(stop, headers={"X-CSRF-Token": "wrong"})).status_code == 403
    for _ in range(2):
        stopped = await client.put(stop, headers=headers)
        assert stopped.json() == {"state": "STOPPING"}
        assert (await client.get(stop)).json() == {"state": "STOPPING"}
    assert (await client.post(replace, headers=headers, json=new)).status_code == 409
    assert (await client.delete(target, headers=headers)).status_code == 409
    parent = "creators/" + row["creator_id"]
    tag = (await client.get(parent)).headers["etag"]
    assert (await client.delete(parent, headers={**headers, "If-Match": tag})).status_code == 409
    with connect("app") as db:
        db.execute(
            "UPDATE finintel.recording_runs SET state='STOPPED',ended_at=now() WHERE session_id=%s",
            (sid,),
        )
    assert (await client.put(stop, headers=headers)).json() == {"state": "STOPPED"}
    changed = await client.post(replace, headers=headers, json=new)
    assert changed.status_code == 200
    assert changed.json()["id"] != row["id"]
    assert not changed.json()["live_enabled"]
    assert not changed.json()["publication_enabled"]
    assert (await client.post(replace, headers=headers, json=new)).json() == changed.json()
    assert (await client.get(url)).json()["items"][0]["id"] == changed.json()["id"]
    assert changed.json()["platform_nickname"] is None
    history = await client.get(f"live-sessions/{sid}")
    assert history.status_code == 200
    assert history.json()["platform_nickname"] == row["platform_nickname"] == "海风"
    assert history.json()["avatar_account_id"] is None
    with connect("app") as db:
        assert db.execute(
            """SELECT a.web_rid FROM finintel.live_sessions s JOIN finintel.platform_accounts a
        ON a.id=s.account_id WHERE a.id=%s AND a.archived_at IS NOT NULL
        AND NOT a.publication_enabled""",
            (row["id"],),
        ).fetchone() == ("222",)
    current = (await client.get(url)).json()["items"][0]
    headers["If-Match"] = f'"account-revision-{current["revision"]}"'
    assert (await client.delete("accounts/" + current["id"], headers=headers)).status_code == 204
    headers["Idempotency-Key"] = "rebind-example"
    rebound = await client.post(url, headers=headers, json=body)
    assert rebound.status_code == 200
    assert rebound.json()["id"] != row["id"]

    # 全新账号和场次。旧的运行确认不能用于新场次，封存期间只读轮询。
    async def confirm_session(concurrent_edit: bool) -> None:
        original = (await client.get(url)).json()["items"][0]
        endpoint = url + "/" + original["id"] + "/replace"
        headers["Idempotency-Key"] = f"checked-replace-{concurrent_edit}"
        headers["If-Match"] = f'"account-revision-{original["revision"]}"'
        with connect("app") as db:
            inserted_session = db.execute(
                """WITH c AS (INSERT INTO finintel.contents(creator_id,kind,title,state)
                VALUES (%s,'live','预核验','ACTIVE') RETURNING id,creator_id)
                INSERT INTO finintel.live_sessions(content_id,creator_id,account_id,room_id,
                    platform_state,state,detected_at,clock_origin_at)
                SELECT id,creator_id,%s,'222','LIVE','ACTIVE',now(),now() FROM c RETURNING id""",
                (original["creator_id"], original["id"]),
            ).fetchone()
            assert inserted_session
            current_sid = str(inserted_session[0])
            db.execute(
                """INSERT INTO finintel.recording_runs(session_id,run_no,fence,state,started_at)
                VALUES (%s,1,1,'RECORDING',now())""",
                (current_sid,),
            )
        checked = await client.post(
            endpoint + "/preview", headers=headers, json={**new, "session_id": current_sid}
        )
        assert checked.status_code == 200
        confirmation = {**new, "confirm_stop": checked.json()}
        assert (
            await client.post(endpoint, headers=headers, json={**new, "confirm_stop": proof})
        ).status_code == 409
        status_url = f"live-sessions/{current_sid}/recording-stop"
        assert (await client.get(status_url)).json() == {"state": "ACTIVE"}
        pending = asyncio.create_task(client.post(endpoint, headers=headers, json=confirmation))
        for _ in range(80):
            await asyncio.sleep(0.05)
            if (await client.get(status_url)).json() == {"state": "STOPPING"}:
                break
            if pending.done():
                raise AssertionError(pending.result().status_code)
        assert (await client.get(status_url)).json() == {"state": "STOPPING"}
        assert (await client.get(url)).json()["items"][0]["id"] == original["id"]
        with connect("app") as db:
            db.execute(
                "UPDATE finintel.recording_runs SET state='STOPPED',ended_at=now() "
                "WHERE session_id=%s",
                (current_sid,),
            )
            if concurrent_edit:
                db.execute(
                    "UPDATE finintel.platform_accounts "
                    "SET room_binding_revision=room_binding_revision+1 WHERE id=%s",
                    (original["id"],),
                )
        result = await pending
        if concurrent_edit:
            assert result.status_code == 409
            assert "本场已停录，换绑失败" in result.json()["detail"]
            assert (await client.get(status_url)).json() == {"state": "STOPPED"}
            assert (await client.get(url)).json()["items"][0]["id"] == original["id"]
            with connect("app") as db:
                db.execute(
                    "UPDATE finintel.live_sessions SET state='CLOSED',ended_at=now() WHERE id=%s",
                    (current_sid,),
                )
            return
        assert result.status_code == 200, result.text
        assert result.json()["external_id"] == "sec-replace"
        assert not result.json()["live_enabled"]
        assert (
            await client.post(endpoint, headers=headers, json=confirmation)
        ).json() == result.json()

    await confirm_session(True)
    await confirm_session(False)


class InterruptedProfiles(Profiles):
    async def bilibili_room(self, room_id: str, state: bytes) -> dict[str, object]:
        # 身份及回执已提交，模拟解析仍在等待时进程中断。
        await asyncio.Event().wait()
        raise AssertionError


def collector_process(path: Path, interrupt: bool) -> None:
    async def serve() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        adapter = FixtureAdapter()
        sessions = await context.platform_sessions(adapter)
        profiles = InterruptedProfiles() if interrupt else Profiles()
        server = CollectorAuth(
            context.database,
            sessions,
            ScanSessions(context.database, sessions, adapter),
            accounts=AccountStore(context.database, sessions, profiles),
        )
        try:
            async with server.serve(path):
                await asyncio.Event().wait()
        finally:
            await context.close()

    asyncio.run(serve())


@pytest.mark.usefixtures("collector_env")
def test_process_restart() -> None:
    async def exercise(path: Path) -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        try:
            sessions = await context.platform_sessions(FixtureAdapter())
            active = await sessions.store.active("bilibili")
            assert await sessions.store.save_verified(
                "bilibili", b"verified-fixture", expected=active
            )
            creator_id = await AccountStore(context.database, sessions, Profiles()).create(
                "进程恢复"
            )
        finally:
            await context.close()

        bind = Bind(
            creator_id=creator_id,
            key="a" * 64,
            checksum="b" * 64,
            body=AccountWrite(
                platform="bilibili",
                profile_url="https://space.bilibili.com/88314",
                live_enabled=False,
                publication_enabled=True,
            ),
        )
        for interrupt in (True, False):
            worker = multiprocessing.get_context("spawn").Process(
                target=collector_process, args=(path, interrupt)
            )
            worker.start()
            try:
                async with asyncio.timeout(15):
                    while (await call_collector(path, Command(action="ready"))).status != 200:
                        assert worker.is_alive()
                        await asyncio.sleep(0.05)
                if interrupt:
                    scan = (
                        await call_collector(
                            path, Command(action="start", platform="douyin", reauthorize=True)
                        )
                    ).session
                    assert scan
                    previous_scan_id = scan.id
                    pending = asyncio.create_task(call_collector(path, bind))
                    async with asyncio.timeout(8):
                        with connect("app") as db:
                            while not db.execute(
                                "SELECT id FROM finintel.platform_accounts WHERE creator_id=%s",
                                (creator_id,),
                            ).fetchone():
                                assert not pending.done()
                                await asyncio.sleep(0.05)
                    assert not pending.done()
                    worker.kill()
                    assert (await pending).status == 503
                else:
                    status = await call_collector(
                        path, Command(action="status", session_id=previous_scan_id)
                    )
                    assert status.session
                    assert status.session.state == "expired"
                    assert (
                        await call_collector(
                            path, Command(action="qr", session_id=previous_scan_id)
                        )
                    ).status == 404
                    saved = (await call_collector(path, bind)).account
                    assert saved
                    assert saved.creator_id == creator_id
                    refreshed = await call_collector(
                        path,
                        Refresh(
                            account_id=saved.id,
                            revision=saved.revision,
                            key="c" * 64,
                            checksum="d" * 64,
                        ),
                    )
                    assert refreshed.account
                    assert refreshed.account.room_id == "333"
                    with connect("app") as db:
                        assert db.execute(
                            "SELECT count(*) FROM finintel.platform_accounts WHERE creator_id=%s",
                            (creator_id,),
                        ).fetchone() == (1,)
            finally:
                if worker.is_alive():
                    worker.kill()
                await asyncio.to_thread(worker.join, 5)
                assert not worker.is_alive()

    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        asyncio.run(exercise(Path(folder) / "restart.sock"))


@pytest.mark.usefixtures("collector_env")
def test_authorization_recovery_gate() -> None:
    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        adapter = FixtureAdapter()
        sessions = await context.platform_sessions(adapter)
        scans = ScanSessions(context.database, sessions, adapter)
        runtime = CollectorAuth(context.database, sessions, scans).runtime
        try:
            old = await sessions.store.active("bilibili")
            if old:
                await sessions.store.commit_auth("bilibili", old)

            class PlatformHandler:
                async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
                    await sessions.acquire("bilibili")
                    return ExecutionOutcome(
                        state=TaskState.SUCCESS, result_manifest={"verified": True}
                    )

            worker = TaskWorker(
                runtime, limits=runtime.limits, handlers={"platform": PlatformHandler()}
            )
            ids = []
            for role in ("ok", "other", "cancel", "unknown", "paused", "unscoped"):
                task_id = uuid4()
                ids.append(task_id)
                await runtime.create_task(
                    TaskDraft(
                        task_id=task_id,
                        kind="runtime.fake",
                        queue="batch_analysis",
                        workflow_key="test",
                        workflow_version="1",
                        scope_key=str(task_id),
                        node_id="fake",
                        semantic_inputs={"id": str(task_id)},
                        config_signature="test",
                        handler="platform" if role == "paused" else "fake",
                        external_side_effects=True,
                    )
                )
                if role == "paused":
                    assert (
                        await worker.execute(
                            task_id=task_id, dispatch_generation=1, worker_id="test"
                        )
                        == "deferred:WAITING_AUTH"
                    )
                    continue
                claim = await runtime.claim(
                    task_id=task_id, dispatch_generation=1, worker_id="auth"
                )
                assert not hasattr(claim, "reason")
                if role == "ok":
                    first = claim
                if role == "unknown":
                    await runtime.record_side_effect_state(claim, "unknown")
                await runtime.defer_attempt(
                    claim,
                    state=TaskState.WAITING_AUTH,
                    reason="expired",
                    result_manifest={}
                    if role == "unscoped"
                    else {"auth_platform": "douyin" if role == "other" else "bilibili"},
                )
            ok, other, cancel, unknown, paused, unscoped = ids
            with connect("app") as db:
                db.execute(
                    "UPDATE finintel.tasks SET available_at=clock_timestamp() WHERE id=ANY(%s)",
                    (ids,),
                )
            await runtime.request_cancel(cancel, reason="user_cancel")
            await runtime.request_pause(paused, reason="user_pause")
            await runtime.resume(paused)
            await runtime.release_waiting_tasks()
            assert (await runtime.get_task(paused)).task.state == TaskState.WAITING_AUTH
            assert await runtime.release_authorized_tasks(sessions, "bilibili") == 0
            assert adapter.count == 0
            scan = await scans.start("bilibili")
            assert isinstance(scan, Scan)
            adapter.accept.set()
            assert await finished(scans, scan) == "confirmed"
            clock = time.monotonic()
            sessions._clock = lambda: clock
            for verdict in (Verdict.UNKNOWN, Verdict.PERMISSION_DENIED):
                adapter.verdict = verdict
                assert await runtime.release_authorized_tasks(sessions, "bilibili") == 0
                clock += 901
            adapter.verdict = Verdict.VALID
            with connect("app") as db:
                db.execute(
                    "UPDATE finintel.tasks SET available_at=clock_timestamp()-interval '1 hour' "
                    "WHERE id=%s",
                    (unknown,),
                )
            assert await runtime.release_authorized_tasks(sessions, "bilibili", limit=1) == 1
            assert await runtime.release_authorized_tasks(sessions, "bilibili", limit=1) == 1
            prior_checks = adapter.checks
            assert await runtime.release_authorized_tasks(sessions, "bilibili") == 0
            assert adapter.checks == prior_checks
            for item in (ok, paused):
                assert (await runtime.get_task(item)).task.dispatch_generation == 2
            assert (
                await worker.execute(task_id=paused, dispatch_generation=2, worker_id="test")
                == "completed:SUCCESS"
            )
            for item in (other, unknown, unscoped):
                assert (await runtime.get_task(item)).task.state == TaskState.WAITING_AUTH
            assert (await runtime.get_task(cancel)).task.state == TaskState.CANCELLED
            with pytest.raises(StaleDispatchGeneration):
                await runtime.record_side_effect_state(first, "confirmed")
        finally:
            await scans.close()
            await context.close()

    asyncio.run(exercise())
