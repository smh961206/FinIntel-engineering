"""校验受限的核心备份流。只读取常规成员，不解包、不执行 SQL。"""

from __future__ import annotations

import hashlib
import json
import re
import tarfile
from collections.abc import Callable
from datetime import datetime
from typing import BinaryIO

LIMIT = 768 * 1024**2
BLOCK = 256 * 1024
PARTS = frozenset({"database.dump", "tables.txt", "stats.sql", "media.jsonl"})
FIELDS = {
    "format",
    "snapshot",
    "postgres",
    "compose_sha256",
    "tables",
    "media_included",
    "secrets_included",
    "sha256",
}


def check(ok: object) -> None:
    if not ok:
        raise ValueError("核心备份不符合收件条件")


def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    check(len(result) == len(pairs))
    return result


def verify_manifest(raw: bytes, snapshot: str, hashes: dict[str, str]) -> int:
    obj = json.loads(raw, object_pairs_hook=unique)
    check(isinstance(obj, dict) and set(obj) == FIELDS)
    check(type(obj["format"]) is int and obj["format"] == 1)
    check(obj["snapshot"] == snapshot)
    check(type(obj["tables"]) is int and obj["tables"] > 0)
    check(obj["media_included"] is False and obj["secrets_included"] is False)
    check(re.fullmatch(r"sha256:[0-9a-f]{64}", str(obj["postgres"])))
    check(re.fullmatch(r"[0-9a-f]{64}", str(obj["compose_sha256"])))
    check(set(hashes) == PARTS and obj["sha256"] == hashes)
    return int(obj["tables"])


def verify(source: BinaryIO, snapshot: str, dump_chunk: Callable[[bytes], None]) -> int:
    check(re.fullmatch(r"[0-9]{8}T[0-9]{6}Z", snapshot))
    datetime.strptime(snapshot, "%Y%m%dT%H%M%SZ")
    hashes: dict[str, str] = {}
    manifest = bytearray()
    total = 0
    with tarfile.open(fileobj=source, mode="r|", bufsize=BLOCK) as archive:
        for item in archive:
            name = item.name
            check(
                item.type in (tarfile.REGTYPE, tarfile.AREGTYPE)
                and not item.sparse
                and not item.linkname
            )
            check(set(item.pax_headers) <= {"mtime", "atime", "ctime"})
            check(name in PARTS | {"manifest.json"} and name not in hashes)
            check(0 <= item.size < LIMIT)
            total += item.size
            check(total < LIMIT)
            if name == "manifest.json":
                check(0 < item.size <= 65536)
            if name == "database.dump":
                check(item.size >= 5)
            member = archive.extractfile(item)
            if member is None:
                raise ValueError("缺少归档成员")
            digest = hashlib.sha256()
            size = 0
            with member:
                while data := member.read(BLOCK):
                    if name == "database.dump":
                        check(size > 0 or data.startswith(b"PGDMP"))
                        dump_chunk(data)
                    elif name == "manifest.json":
                        manifest.extend(data)
                    digest.update(data)
                    size += len(data)
            check(size == item.size)
            hashes[name] = digest.hexdigest()
        # 归档结束标志为两块零，迭代器已经消耗第一块。
        check(archive.fileobj.read(512) == bytes(512))
        while tail := archive.fileobj.read(BLOCK):
            check(not tail.strip(b"\0"))
    check("manifest.json" in hashes)
    hashes.pop("manifest.json")
    return verify_manifest(bytes(manifest), snapshot, hashes)
