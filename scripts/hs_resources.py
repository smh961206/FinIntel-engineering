"""HS-13。只接受固定字段，Windows 输入不包含命令或路径。"""

import fcntl
import json
import os
import stat
import sys
import tempfile
import time
from pathlib import Path

KINDS = ("heavy", "ai", "gpu")
LIMIT = 4096
MAX_AGE = 25
BUSY = ("protected", "pending", "backup", "disk_busy")
FREE = {"free_mib": 8192, "c_gib": 60, "d_gib": 160, "e_gib": 25}
GPU = ("gpu_free_mib", "gpu_busy")
FIELDS = {"ts", "cpu_pct", *FREE, *BUSY, *GPU}
MARKER = b"hs13-v1\n"


def unique(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError
    return result


def decode(raw: bytes) -> list[dict[str, int | None]]:
    if not raw or len(raw) > LIMIT:
        raise ValueError
    data = json.loads(raw.decode("ascii"), object_pairs_hook=unique)
    if type(data) is not dict or data.keys() != {"v", "samples"}:
        raise ValueError
    rows = data["samples"]
    if type(data["v"]) is not int or data["v"] != 1 or type(rows) is not list or len(rows) != 2:
        raise ValueError
    for item in rows:
        if type(item) is not dict or item.keys() != FIELDS:
            raise ValueError
        for key, value in item.items():
            if key in GPU and value is None:
                continue
            if type(value) is not int or not 0 <= value <= 2**53 - 1:
                raise ValueError
            if (key in BUSY or key == "gpu_busy") and value > 1:
                raise ValueError
        if item["cpu_pct"] > 100:
            raise ValueError
    if rows[0]["ts"] >= rows[1]["ts"]:
        raise ValueError
    return [rows[0], rows[1]]


def check(raw: bytes, kind: str, now: float) -> str:
    """空串表示本轮可继续核验本地资源。"""
    if kind not in KINDS:
        return "kind"
    try:
        rows = decode(raw)
    except (ValueError, RecursionError):
        return "invalid"
    for row in rows:
        stamp = row["ts"]
        if stamp is None or not 0 <= now - stamp < MAX_AGE:
            return "time"
        for key in BUSY:
            if row[key] != 0:
                return key
        if (row["cpu_pct"] or 0) >= 80:
            return "cpu"
        for key, floor in FREE.items():
            if (row[key] or 0) < floor:
                return key
        if kind == "gpu" and (row["gpu_busy"] != 0 or (row["gpu_free_mib"] or 0) < 6144):
            return "gpu"
    return ""


def private_root() -> Path:
    root = Path.home() / ".local/share/hs-ci"
    info = root.lstat()
    if (
        root.resolve() != root
        or not stat.S_ISDIR(info.st_mode)
        or info.st_uid != os.getuid()
        or stat.S_IMODE(info.st_mode) != 0o700
    ):
        raise ValueError
    return root


def read(path: Path) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW), "rb") as f:
        info = os.fstat(f.fileno())
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.getuid()
            or info.st_nlink != 1
            or stat.S_IMODE(info.st_mode) != 0o600
            or not os.path.samestat(info, path.lstat())
        ):
            raise ValueError
        return f.read(LIMIT + 1)


def receive(raw: bytes) -> str:
    """唯一写入者原子发布，异常输入清除先前的绿灯，不保存异常原文。"""
    root = private_root()
    path = root / "hs13.json"
    directory = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
        last = read(path) if os.path.lexists(path) else b""
        issue = ""
        try:
            samples = decode(raw)
            now = time.time()
            if any(not 0 <= now - int(row["ts"] or 0) < MAX_AGE for row in samples):
                issue = "time"
            if last and int(samples[1]["ts"] or 0) <= int(decode(last)[1]["ts"] or 0):
                issue = "replay"
            if not last and path.exists() and int(samples[0]["ts"] or 0) <= path.stat().st_mtime:
                issue = "stale"
        except (ValueError, RecursionError):
            issue = "invalid"
        fd, name = tempfile.mkstemp(dir=root)
        try:
            with os.fdopen(fd, "wb") as f:
                if not issue:
                    f.write(raw)
                f.flush()
                os.fsync(f.fileno())
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)
        return issue
    finally:
        os.close(directory)


def available_mib() -> int:
    with Path("/proc/meminfo").open(encoding="ascii") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                label, value, unit = line.split()
                if label == "MemAvailable:" and unit == "kB":
                    return int(value) // 1024
    raise ValueError


def reason(kind: str, *, optional: bool = False) -> str:
    try:
        marker = Path.home() / ".local/share/hs-ci/hs13.enabled"
        try:
            marker.lstat()
        except FileNotFoundError:
            return "" if optional and kind == "heavy" else "disabled"
        root = private_root()
        if read(marker) != MARKER:
            return "disabled"
        denied = check(read(root / "hs13.json"), kind, time.time())
        if denied:
            return denied
        if available_mib() < (8192 if kind in ("ai", "gpu") else 5120):
            return "wsl_memory"
        return ""
    except (OSError, ValueError, RuntimeError):
        return "unavailable"


def main(args: list[str]) -> int:
    try:
        if args == ["receive"]:
            issue = receive(sys.stdin.buffer.read(LIMIT + 1))
            if not issue:
                print("stored")
                return 0
        elif len(args) == 2 and args[0] == "check":
            issue = check(sys.stdin.buffer.read(LIMIT + 1), args[1], time.time())
        elif len(args) == 2 and args[0] == "current":
            issue = reason(args[1])
        else:
            issue = "usage"
    except (OSError, ValueError, RuntimeError):
        issue = "unavailable"
    print("hold:" + issue if issue else "allow")
    return 2 if issue else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
