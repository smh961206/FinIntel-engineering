"""仅构造内存中的合成样本，测试不会执行解包或调用数据库。"""

import hashlib
import io
import json
import tarfile

import hs_backup_verify as verify
import pytest

SNAP = "20261230T000000Z"


def sample(kind="good"):
    data = {
        "database.dump": b"PGDMP" + bytes(verify.BLOCK + 1),
        "media.jsonl": b"",
        "stats.sql": b"-- fixture",
        "tables.txt": b"x\n",
    }
    manifest = {
        "format": 1,
        "snapshot": SNAP,
        "postgres": "sha256:" + "a" * 64,
        "compose_sha256": "b" * 64,
        "tables": 1,
        "media_included": False,
        "secrets_included": False,
        "sha256": {k: hashlib.sha256(v).hexdigest() for k, v in data.items()},
    }
    changes = {
        "version": ("format", True),
        "tables": ("tables", True),
        "snapshot": ("snapshot", "wrong"),
        "images": ("media_included", True),
        "secret": ("secrets_included", True),
        "hash": ("compose_sha256", "truncated"),
        "extra": ("extra", True),
    }
    if kind in changes:
        k, v = changes[kind]
        manifest[k] = v
    raw = json.dumps(manifest).encode()
    if kind == "key":
        raw = raw.replace(b"{", b'{"format":1,', 1)
    data["manifest.json"] = raw
    if kind == "path":
        data["../hidden"] = b"no"
    if kind == "missing":
        del data["stats.sql"]
    if kind == "changed":
        data["tables.txt"] = b"changed"
    if kind == "dump":
        data["database.dump"] = b""
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, body in data.items():
            item = tarfile.TarInfo(name)
            item.size = len(body)
            if kind == "link" and name == "tables.txt":
                item.type = tarfile.SYMTYPE
                item.linkname = "other"
            tar.addfile(item, io.BytesIO(body))
            if kind == "repeat":
                tar.addfile(item, io.BytesIO(body))
    return buf.getvalue()


def test_complete():
    received = io.BytesIO()
    assert verify.verify(io.BytesIO(sample()), SNAP, received.write) == 1
    assert received.getvalue() == b"PGDMP" + bytes(verify.BLOCK + 1)


@pytest.mark.parametrize(
    "kind",
    [
        "version",
        "tables",
        "snapshot",
        "images",
        "secret",
        "hash",
        "extra",
        "key",
        "path",
        "missing",
        "changed",
        "dump",
        "link",
        "repeat",
        "truncated",
        "trailing",
    ],
)
def test_reject(kind):
    buf = sample(kind)
    if kind == "truncated":
        buf = buf[:1300]
    if kind == "trailing":
        buf += b"extra"
    with pytest.raises((ValueError, tarfile.TarError)):
        verify.verify(io.BytesIO(buf), SNAP, lambda _: None)
