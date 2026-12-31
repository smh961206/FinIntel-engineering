"""合成 Windows 快照、临时 HOME 和隔离 Git 验证，无宿主及来宾访问。"""

import fcntl
import json
import os
import subprocess
import sys
import time
from pathlib import Path

import hs_resources as hs
import pytest
from test_coord import claim, cli, finish, start
from test_coord import repo as repo_fixture
from test_coord_ci import home as ci_fixture

repo = repo_fixture
home = ci_fixture


def sample(stamp: int) -> dict[str, int | None]:
    return {
        "ts": stamp,
        "free_mib": 8192,
        "cpu_pct": 79,
        "c_gib": 60,
        "d_gib": 160,
        "e_gib": 25,
        "disk_busy": 0,
        "protected": 0,
        "pending": 0,
        "backup": 0,
        "gpu_free_mib": 6144,
        "gpu_busy": 0,
    }


def pair(when: int, **changes: int | None) -> bytes:
    a = sample(when - 2)
    a.update(changes)
    return json.dumps({"v": 1, "samples": [a, sample(when)]}).encode()


@pytest.mark.parametrize("kind", hs.KINDS)
def test_windows_contract(kind: str) -> None:
    b = sample(1700000009)
    b.update(cpu_pct=30, free_mib=16384, c_gib=200, d_gib=400, e_gib=80, gpu_free_mib=7000)
    data = json.dumps({"v": 1, "samples": [sample(1700000000), b]}).encode()
    assert not hs.check(data, kind, 1700000010)
    assert hs.check(data, kind, 1700000025) == "time"
    assert hs.check(data, kind, 1700000008) == "time"
    raw = pair(200, gpu_free_mib=None, gpu_busy=None)
    assert hs.check(raw, kind, 200) == ("gpu" if kind == "gpu" else "")


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        ("protected", 1, "protected"),
        ("pending", 1, "pending"),
        ("backup", 1, "backup"),
        ("disk_busy", 1, "disk_busy"),
        ("cpu_pct", 80, "cpu"),
        ("free_mib", 8191, "free_mib"),
        ("c_gib", 59, "c_gib"),
        ("d_gib", 159, "d_gib"),
        ("e_gib", 24, "e_gib"),
        ("gpu_busy", 1, "gpu"),
        ("gpu_free_mib", 6143, "gpu"),
        ("pending", 2, "invalid"),
        ("backup", None, "invalid"),
        ("cpu_pct", False, "invalid"),
        ("ts", 200, "invalid"),
        ("ts", 201, "invalid"),
        ("protected", None, "invalid"),
        ("d_gib", -1, "invalid"),
        ("cmd", 0, "invalid"),
        ("cpu_pct", 101, "invalid"),
    ],
)
def test_two_checks(field: str, value: int | None, reason: str) -> None:
    assert hs.check(pair(200, **{field: value}), "gpu", 200) == reason
    if field != "ts":
        b = sample(200)
        b[field] = value
        raw = json.dumps({"v": 1, "samples": [sample(198), b]}).encode()
        assert hs.check(raw, "gpu", 200) == reason


@pytest.mark.parametrize(
    "raw",
    [
        b"",
        b" " * 4097,
        b"[]",
        b"\xff",
        b'{"v":1,"samples":[null,null]}',
        pair(200).replace(b'"v": 1', b'"v": true'),
        pair(200).replace(b'"v": 1', b'"v": 1,"v": 1'),
        pair(200).replace(b'"backup": 0,', b""),
        pair(200).replace(b"79", b"79.0"),
    ],
)
def test_fail_closed(raw: bytes) -> None:
    assert hs.check(raw, "heavy", 200) == "invalid"


def enable(home: Path, raw: bytes) -> Path:
    marker = home / "hs13.enabled"
    marker.write_bytes(hs.MARKER)
    marker.chmod(0o600)
    home.chmod(0o700)
    assert hs.receive(raw) == ""
    return home / "hs13.json"


def test_ingest_and_denial(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    now = int(time.time())
    monkeypatch.setattr(hs, "available_mib", lambda: 8192)
    assert hs.reason("gpu", optional=True) == "disabled"
    assert not hs.reason("heavy", optional=True)
    path = enable(home, pair(now - 2))
    assert not hs.reason("gpu")
    assert hs.receive(pair(now, protected=1)) == ""
    assert hs.reason("heavy") == "protected"
    assert hs.receive(pair(now - 2)) == "replay"
    assert not path.read_bytes()
    assert hs.receive(pair(now - 1)) == "stale"
    assert hs.receive(b"unknown") == "invalid"
    assert hs.reason("heavy") == "invalid"
    assert not path.read_bytes()


def test_paths_and_memory(home: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = enable(home, pair(int(time.time())))
    monkeypatch.setattr(hs, "available_mib", lambda: 5120)
    assert not hs.reason("heavy")
    assert hs.reason("ai") == "wsl_memory"
    monkeypatch.setattr(hs, "available_mib", lambda: 5119)
    assert hs.reason("heavy") == "wsl_memory"
    path.chmod(0o644)
    assert hs.reason("heavy") == "unavailable"
    moved = home / "old"
    path.rename(moved)
    path.symlink_to(moved)
    assert hs.reason("gpu") == "unavailable"
    with pytest.raises(OSError, match="Errno 40"):
        hs.receive(pair(int(time.time())))
    assert moved.exists()


def test_protection_blocks_heavy_not_units(repo: Path, home: Path) -> None:
    tree = claim(repo, "A", "A")
    enable(home, pair(int(time.time()), protected=1))
    for kind in ["ai", "gpu", "build", "media", "heavy"]:
        assert "protected" in cli(
            tree,
            "A",
            "run",
            "--resource",
            kind,
            "--wait",
            "0",
            "--",
            sys.executable,
            "-c",
            "raise SystemExit(8)",
            code=2,
        )
    assert "ok" in cli(
        tree, "A", "run", "--resource", "unit", "--", sys.executable, "-c", "print('ok')"
    )
    assert not (home / "active.json").exists()


def test_wait_frees_lock_and_recovers(repo: Path, home: Path) -> None:
    tree = claim(repo, "A", "A")
    now = int(time.time())
    enable(home, pair(now - 4, backup=1))
    # 子进程中的宿主内存只用固定夹具，命令仍经过真实队列和文件锁。
    source = Path(hs.__file__).parent
    probe = (
        "import sys;sys.path.insert(0,sys.argv.pop(1));"
        "import coord,hs_resources;hs_resources.available_mib=lambda:10000;"
        "sys.exit(coord.main())"
    )
    p = subprocess.Popen(
        [
            sys.executable,
            "-IB",
            "-c",
            probe,
            str(source),
            "run",
            "--resource",
            "gpu",
            "--wait",
            "5",
            "--",
            sys.executable,
            "-c",
            "print('resumed')",
        ],
        cwd=tree,
        env={**os.environ, "CODEX_THREAD_ID": "A"},
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert p.stderr is not None
        assert "gpu" in p.stderr.readline()
        time.sleep(0.35)
        assert p.poll() is None
        with (home / "worker.lock").open() as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            assert hs.receive(pair(int(time.time()))) == ""
            time.sleep(0.35)
            assert p.poll() is None
        assert "resumed" in finish(p)
    finally:
        if p.poll() is None:
            p.terminate()
            p.wait(timeout=5)


def test_recording_starts_while_waiting_for_worker(repo: Path, home: Path) -> None:
    tree = claim(repo, "A", "A")
    enable(home, pair(int(time.time()) - 4))
    ran = home / "started"
    with (home / "worker.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        proc = start(
            tree,
            "A",
            "run",
            "--resource",
            "build",
            "--wait",
            "2",
            "--",
            sys.executable,
            "-c",
            "from pathlib import Path;import sys;Path(sys.argv[1]).touch()",
            str(ran),
        )
        assert proc.stderr is not None
        assert "build" in proc.stderr.readline()
        assert hs.receive(pair(int(time.time()), protected=1)) == ""
    assert "protected" in finish(proc, code=2)
    assert not ran.exists()
