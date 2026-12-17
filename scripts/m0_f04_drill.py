"""仅由 test_m0_f04.sh 在隔离的 PG17 合成环境调用。"""

import asyncio
import base64
import hashlib
import json
import os
import secrets
import shutil
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock
from uuid import uuid4

import psycopg
import pytest

from finintel.auth.platform_credentials import PlatformCredentialStore
from finintel.auth.platform_sessions import PlatformSessions, Verdict, installation_id
from finintel.db.maintenance import verify_database
from finintel.db.session import Database, DatabaseSettings
from finintel.secret_store.crypto import CredentialCipher, CredentialDecryptionError
from finintel.secret_store.files import SecretFileError
from finintel.secret_store.keys import KeyRing

SOURCE = "finintel"
TARGET = "f04_restore"


def role_env(role: str, database: str) -> dict[str, str]:
    return dict(
        os.environ,
        PGDATABASE=database,
        PGUSER=f"finintel_{role}",
        PGPASSWORD=os.environ["PGPASSWORD"].removesuffix("-owner") + "-" + role,
    )


def make_ring(path: Path) -> None:
    key = base64.urlsafe_b64encode(secrets.token_bytes(32)).decode()
    path.write_text(json.dumps({"active_key_id": "v1", "keys": [{"key_id": "v1", "key": key}]}))
    path.chmod(0o400)


def role_database(role: str, database: str) -> Database:
    env = role_env(role, database)
    return Database(
        DatabaseSettings(
            dsn=(
                f"postgresql+psycopg://finintel_{role}:{env['PGPASSWORD']}"
                f"@127.0.0.1:{env['PGPORT']}/{database}"
            )
        )
    )


async def credential(database: str, key: Path, marker: bytes) -> None:
    app = role_database("app", database)
    db = role_database("collector", database)
    try:
        store = PlatformCredentialStore(
            db, CredentialCipher(KeyRing.from_file(key)), await installation_id(app)
        )
        if database == SOURCE:
            assert await store.save_verified("douyin", marker, expected=None)
        record = await store.active("douyin")
        assert record is not None
        assert secrets.compare_digest(store.decrypt(record), marker)
        if database == TARGET:
            adapter = AsyncMock()
            adapter.verify.return_value = Verdict.VALID
            sessions = PlatformSessions(store, adapter)
            lease = await sessions.acquire("douyin")
            assert lease.credential_id == record.id
            assert await sessions.acquire("douyin") is lease
            adapter.verify.assert_awaited_once_with("douyin", marker)
            other = PlatformCredentialStore(
                db, CredentialCipher(KeyRing.from_file(key)), "another-installation"
            )
            with pytest.raises(CredentialDecryptionError):
                other.decrypt(record)
    finally:
        await db.dispose()
        await app.dispose()


def verify_isolation() -> None:
    for name, kind in ((SOURCE, "source"), (TARGET, "target")):
        with psycopg.connect(dbname=name) as db:
            label = db.execute("""SELECT shobj_description(oid, 'pg_database')
                                  FROM pg_database WHERE datname=current_database()""").fetchone()
            if label != (f"M0-F04 disposable {kind}",):
                raise RuntimeError("库未标记为本次演练环境，拒绝写入")


def seed() -> None:
    doc, first, second = uuid4(), uuid4(), uuid4()
    with psycopg.connect(dbname=SOURCE) as db:
        db.execute("INSERT INTO finintel.documents(id,kind) VALUES (%s,'note')", (doc,))
        for number, version, parent, origin, body in (
            (1, first, None, "source", "合成原稿"),
            (2, second, first, "human", "合成人工修订"),
        ):
            db.execute(
                """INSERT INTO finintel.document_versions
                (id,document_id,parent_version_id,revision,origin,body,schema_version,input_hash)
                VALUES (%s,%s,%s,%s,%s,%s,'1',%s)""",
                (
                    version,
                    doc,
                    parent,
                    number,
                    origin,
                    body,
                    hashlib.sha256(body.encode()).hexdigest(),
                ),
            )
        db.execute(
            "UPDATE finintel.documents SET current_version_id=%s WHERE id=%s",
            (second, doc),
        )
        db.execute("""WITH c AS (
            INSERT INTO finintel.creators(name) VALUES ('fixture') RETURNING id)
            INSERT INTO finintel.platform_accounts
            (creator_id,platform,external_uid,platform_user_id,web_rid,live_enabled,
             room_binding_state,room_binding_revision)
            SELECT id,'douyin','fixture-sec','123','456',true,'VERIFIED',3 FROM c""")
        db.execute("""INSERT INTO finintel.settings(key,value) VALUES ('f04','{"version":1}')""")


def snapshot(database: str) -> dict[str, list[tuple[object, ...]]]:
    queries = {
        "revision": "SELECT version_num FROM finintel.alembic_version",
        "extensions": "SELECT extname,extversion FROM pg_extension ORDER BY extname",
        "versions": """SELECT d.id,d.current_version_id,v.id,v.parent_version_id,v.revision,
                  v.origin,v.body,v.input_hash,v.schema_version FROM finintel.documents d
           JOIN finintel.document_versions v ON v.document_id=d.id ORDER BY v.revision""",
        "settings": "SELECT key,value FROM finintel.settings WHERE key='f04'",
        "installation": "SELECT value FROM finintel.settings WHERE key='installation.id'",
        "binding": """SELECT a.id,c.id,c.name,platform,external_uid,platform_user_id,web_rid,
            live_enabled,room_binding_state,room_binding_revision FROM finintel.platform_accounts a
            JOIN finintel.creators c ON c.id=a.creator_id ORDER BY a.id""",
        "credentials": "SELECT id,key_id,ciphertext,state FROM finintel.platform_credentials",
        "indexes": """SELECT schemaname,indexname,indexdef FROM pg_indexes
           WHERE schemaname IN ('finintel','procrastinate') ORDER BY schemaname,indexname""",
    }
    with psycopg.connect(dbname=database) as db:
        return {name: db.execute(query).fetchall() for name, query in queries.items()}


def restore(data: bytes, digest: str) -> None:
    if hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("备份校验失败")
    with psycopg.connect(dbname=TARGET) as db:
        if db.execute(
            "SELECT 1 FROM pg_namespace WHERE nspname IN ('finintel','procrastinate')"
        ).fetchone():
            raise ValueError("拒绝覆盖已有业务库")
    subprocess.run(
        [
            "pg_restore",
            "--exit-on-error",
            "--single-transaction",
            "--no-owner",
            "--dbname",
            TARGET,
        ],
        input=data,
        check=True,
    )


def exercise(work: Path, vault: Path) -> None:
    verify_isolation()
    marker = secrets.token_hex(32).encode()
    backup_key = vault / "offline_copy"
    seed()
    with TemporaryDirectory() as source_keys:
        key = Path(source_keys) / "platform_key"
        make_ring(key)
        asyncio.run(credential(SOURCE, key, marker))
        shutil.copy2(key, backup_key)
    expected = snapshot(SOURCE)
    original, revision = expected["versions"]
    assert original[2] == revision[3]
    assert revision[1] == revision[2]
    assert expected["settings"] == [("f04", {"version": 1})]
    assert expected["indexes"]
    assert len(expected["binding"]) == len(expected["installation"]) == 1
    archive = work / "database.dump"
    subprocess.run(
        [
            "pg_dump",
            "-Fc",
            "-Z0",
            "-n",
            "finintel",
            "-n",
            "procrastinate",
            "-f",
            str(archive),
        ],
        env=role_env("backup", SOURCE),
        check=True,
    )
    data = archive.read_bytes()
    assert marker not in data
    assert json.loads(backup_key.read_text())["keys"][0]["key"].encode() not in data
    digest = hashlib.sha256(data).hexdigest()
    with pytest.raises(ValueError, match="校验失败"):
        restore(data[:-1], digest)
    with psycopg.connect(dbname=SOURCE) as db:
        db.execute("""UPDATE finintel.settings SET value='{"version":2}' WHERE key='f04'""")
    restore(archive.read_bytes(), digest)
    with pytest.raises(ValueError, match="拒绝覆盖"):
        restore(data, digest)
    verify_database(dsn=os.environ["FININTEL_MAINTENANCE_DSN"].removesuffix(SOURCE) + TARGET)
    restored = snapshot(TARGET)
    for section, rows in expected.items():
        if restored[section] != rows:
            raise RuntimeError(f"恢复后数据不一致：{section}")
    assert snapshot(SOURCE)["settings"] == [("f04", {"version": 2})]
    print(
        "通过：独立恢复、损坏拒绝、非空库拒绝、版本链、配置、"
        f"{len(expected['indexes'])} 个索引定义、权限"
    )
    with pytest.raises(SecretFileError):
        asyncio.run(credential(TARGET, key, marker))
    wrong = vault / "wrong"
    make_ring(wrong)
    with pytest.raises(CredentialDecryptionError):
        asyncio.run(credential(TARGET, wrong, marker))
    asyncio.run(credential(TARGET, backup_key, marker))
    print("通过：缺钥、错钥、错误安装标识均拒绝，独立密钥解密合成凭证成功")


if __name__ == "__main__":
    if (
        not __debug__
        or os.environ.get("PGHOST") != "127.0.0.1"
        or os.environ.get("PGDATABASE") != SOURCE
    ):
        raise SystemExit("仅允许本地隔离演练")
    with TemporaryDirectory() as work_dir, TemporaryDirectory() as key_dir:
        exercise(Path(work_dir), Path(key_dir))
