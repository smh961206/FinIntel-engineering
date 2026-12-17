"""专用角色的真实 PG17 集成验证，仅由临时容器脚本启用。"""

import asyncio
import base64
import json
import multiprocessing
import os
import secrets
import tempfile
from collections.abc import Callable
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest

from finintel.app_runtime import RuntimeContext
from finintel.auth.channel import CollectorAuth, Command, Reply, call_collector
from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import SessionBlocked, SessionLease, Verdict
from finintel.auth.scan_sessions import Scan, ScanSessions
from finintel.collection.accounts import AccountStore
from finintel.collection.binding import Bind, Refresh
from finintel.collection.creator_models import AccountWrite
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
                assert adapter.count == 1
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
    owner = "sec-person"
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

    async def douyin_reflow(self, room_id: str, sec_uid: str, state: bytes) -> dict[str, object]:
        assert sec_uid == self.owner
        self.reflows += 1
        return {
            "status_code": 0,
            "data": {
                "room": {
                    "id": room_id,
                    "status": 2,
                    "owner": {"sec_uid": self.owner, "web_rid": "222"},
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
        finally:
            await api.close()

    asyncio.run(exercise())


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
    profiles.failures = True
    bound = await client.post(url, json=body, headers=headers)
    assert bound.status_code == 200
    row = (await client.get(url)).json()["items"][0]
    assert row["id"] == bound.json()["id"]
    assert row["room_error_code"] == "NETWORK_UNKNOWN"
    assert row["platform_user_id"] == "88"
    assert row["web_rid"] is None
    assert (await client.post(url, json=body, headers=headers)).json() == bound.json()
    conflict = await client.post(url, json={**body, "publication_enabled": False}, headers=headers)
    assert conflict.status_code == 409
    profiles.failures = False
    refresh = "accounts/" + row["id"] + "/room-binding/refresh"
    headers["Idempotency-Key"] = "refresh-example"
    assert (await client.post(refresh, headers=headers)).status_code == 400
    headers["If-Match"] = f'"account-revision-{row["revision"]}"'
    manual = await client.post(refresh, headers=headers, json={"web_rid": "222"})
    assert manual.status_code == 422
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
    failed = await client.post(refresh, headers=headers)
    assert failed.json()["web_rid"] == "222"
    assert failed.json()["room_error_code"] == "NETWORK_UNKNOWN"
    assert len((await client.get(url)).json()["items"]) == 1


class InterruptedProfiles(Profiles):
    async def bilibili_room(self, mid: str, state: bytes) -> dict[str, object]:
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
            for verdict in (Verdict.UNKNOWN, Verdict.PERMISSION_DENIED):
                adapter.verdict = verdict
                assert await runtime.release_authorized_tasks(sessions, "bilibili") == 0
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
