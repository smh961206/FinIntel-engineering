"""专用角色的真实 PG17 集成验证，仅由临时容器脚本启用。"""

import asyncio
import base64
import json
import os
import secrets
import tempfile
from collections.abc import Callable
from pathlib import Path
from uuid import UUID

import httpx
import psycopg
import pytest

from finintel.app_runtime import RuntimeContext
from finintel.auth.channel import CollectorAuth
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionBlocked, SessionLease, Verdict
from finintel.auth.scan_sessions import Scan, ScanSessions
from finintel.collection.accounts import AccountStore
from finintel.config.models import Role
from finintel.db.models import PlatformAccount
from finintel.main import create_app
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

    async def scan(self, platform: Platform, publish: Callable[[bytes], None]) -> bytes:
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
            before = await sessions.store.active("douyin")
            assert before
            for verdict in (Verdict.PERMISSION_DENIED, Verdict.UNKNOWN):
                adapter.verdict = verdict
                with pytest.raises(SessionBlocked, match=verdict.value):
                    await sessions.acquire("douyin", force=True)
                with pytest.raises(SessionBlocked, match=verdict.value):
                    await scans.start("douyin")
            assert adapter.count == 1
            adapter.verdict = Verdict.EXPIRED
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
        server = CollectorAuth(context.database, sessions, scans)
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
                reused = await client.post("auth-sessions", json=body, headers=headers)
                assert reused.json()["state"] == "valid"
                assert adapter.count == 1
                response = await client.post("credentials/douyin/revoke", headers=headers)
                assert response.json() == {"ok": True}
                assert await sessions.store.active("douyin") is None
                assert (await client.get("credentials")).status_code == 200
        finally:
            await api.close()
            await context.close()

    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        asyncio.run(exercise(Path(folder) / "test.sock"))


class Profiles:
    live = True
    failures = False
    reflows = 0

    async def user_id(self, platform: Platform, external_uid: str, state: bytes) -> str:
        return "88" if platform == "douyin" else external_uid

    async def douyin_status(self, uid: str, state: bytes) -> dict[str, object]:
        if self.failures:
            raise TimeoutError
        entries = [{"user_id": uid, "live_status": 1, "room_id": 111}] if self.live else []
        return {"status_code": 0, "data": [{"user_live": entries}]}

    async def douyin_reflow(self, room_id: str, state: bytes) -> dict[str, object]:
        self.reflows += 1
        return {
            "status_code": 0,
            "data": {
                "room": {
                    "id": room_id,
                    "status": 2,
                    "owner": {"sec_uid": "sec-person", "web_rid": "222"},
                }
            },
        }

    async def bilibili_room(self, mid: str, state: bytes) -> dict[str, object]:
        return {"code": 0, "data": {"uid": mid, "room_id": 333, "short_id": 5, "live_status": 0}}


@pytest.mark.usefixtures("collector_env")
def test_account_binding() -> None:
    async def exercise() -> None:
        context = await RuntimeContext.build(Role.COLLECTOR)
        sessions = await context.platform_sessions(FixtureAdapter())
        profiles = Profiles()
        accounts = AccountStore(context.database, sessions, profiles)
        try:
            creator = await accounts.create("测试博主")
            url = "https://www.douyin.com/user/sec-person"
            with pytest.raises(SessionBlocked, match="MISSING"):
                await accounts.attach(creator, "douyin", url, live=True, publications=True)
            for platform in ("douyin", "bilibili"):
                old = await sessions.store.active(platform)
                assert await sessions.store.save_verified(
                    platform, b"verified-fixture", expected=old
                )
            dy = await accounts.attach(creator, "douyin", url, live=True, publications=True)
            bili = await accounts.attach(
                creator, "bilibili", "https://space.bilibili.com/77", live=False, publications=True
            )
            with pytest.raises(ValueError, match="版本冲突"):
                await accounts.refresh(dy, 0)
            profiles.live = False
            assert (await accounts.refresh(dy, 1)).status == "OFFLINE"
            profiles.failures = True
            assert (await accounts.refresh(dy, 2)).status == "UNKNOWN"
            assert profiles.reflows == 1
            await accounts.select_live(creator, bili)
            async with context.database.session() as db:
                first = await db.get(PlatformAccount, dy)
                second = await db.get(PlatformAccount, bili)
                assert first
                assert second
                assert first.platform_user_id == "88"
                assert first.web_rid == "222"
                assert first.room_id is None
                assert first.room_binding_state == "VERIFIED"
                assert second.room_id == "333"
                assert second.live_enabled
                assert not first.live_enabled
            await sessions.store.commit_auth("douyin", await sessions.store.active("douyin"))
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
