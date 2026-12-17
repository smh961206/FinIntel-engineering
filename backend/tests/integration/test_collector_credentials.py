"""专用角色的真实 PG17 集成验证，仅由临时容器脚本启用。"""

import asyncio
import base64
import json
import os
import secrets
from pathlib import Path

import psycopg
import pytest

from finintel.app_runtime import RuntimeContext
from finintel.config.models import Role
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


def test_encrypted_cas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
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
