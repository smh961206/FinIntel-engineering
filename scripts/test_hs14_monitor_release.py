"""只在 pytest 的临时 HOME 和独立 Git 仓库运行。无实际服务或用户数据。"""

import fcntl
import hashlib
import json
import os
import pty
import shutil
import subprocess
import sys
import time
from pathlib import Path

import hs14_monitor_window as win
import hs_resources
import pytest
from coord_delivery import Blocked
from test_coord import SCRIPT, cli, git, tasks
from test_coord import repo as repo_fixture
from test_coord_ci import home as home_fixture
from test_coord_ci import result
from test_coord_delivery import validate, view
from test_coord_p3 import SHA, digest, enable, send

repo = repo_fixture
home = home_fixture
BESZEL, DOZZLE = win.TARGETS


def plan(target=BESZEL, revision="f" * 40):
    key = "a" if target == BESZEL else "b"
    return {
        "target": target,
        "revision": revision,
        "baseline": "fixture-src" + key * 12 + "-next" + "c" * 12,
        "materials": {"src": key * 64, "next": "c" * 64},
        "deadline": int(time.time()) + 7200,
    }


def manifest(path, data):
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    path.chmod(0o600)
    return hashlib.sha256(raw).hexdigest()


def test_pinned_materials(tmp_path):
    tmp_path.chmod(0o700)
    path = tmp_path / "plan"
    first = manifest(path, plan())
    assert win.read_plan(path, first) == json.loads(path.read_bytes())
    manifest(path, plan(DOZZLE))
    with pytest.raises(Blocked):
        win.read_plan(path, first)
    link = tmp_path / "redirect"
    link.symlink_to(path)
    with pytest.raises(OSError):
        win.read_plan(link, first)
    path.chmod(0o644)
    with pytest.raises(Blocked):
        win.read_plan(path, first)


@pytest.mark.parametrize(
    "change",
    [
        {"target": "unrelated"},
        {"materials": {}},
        {"revision": "short"},
        {"materials": {"src": "b" * 64, "next": "c" * 64}},
        {"materials": {"src": "a" * 64}},
        {"deadline": True},
        {"extra": "no"},
        {"baseline": "two\nlines"},
        {"baseline": "fixture-src123-next123"},
    ],
)
def test_wrong_plan(tmp_path, change):
    tmp_path.chmod(0o700)
    path = tmp_path / "plan"
    pin = manifest(path, {**plan(), **change})
    with pytest.raises(Blocked):
        win.read_plan(path, pin)


def test_full_window_and_recovery(monkeypatch, capsys):
    now = [1000]
    monkeypatch.setattr(win.time, "time", lambda: now[0])
    monkeypatch.setattr(win.time, "monotonic", lambda: now[0])
    with pytest.raises(Blocked):
        win.window_time(2799)
    assert win.window_time(2800) == 2800
    sleeps = []

    def advance(_read, _write, _error, timeout):
        sleeps.append(timeout)
        now[0] += timeout
        return [], [], []

    monkeypatch.setattr(win.select, "select", advance)
    win.wait_for_close(2800, 9)
    assert sleeps == [1200, 600]
    assert "仅回退 9" in capsys.readouterr().out


def test_marker_keeps_previous_on_conflict(tmp_path):
    held = tmp_path / "held"
    held.write_text("earlier")
    with pytest.raises(Blocked), win.marker(tmp_path, plan(), 3000):
        pytest.fail("must refuse")
    assert held.read_text() == "earlier"
    held.unlink()
    active = plan()
    with pytest.raises(RuntimeError), win.marker(tmp_path, active, 3000):
        assert (
            held.read_text()
            == f"{active['revision']} {active['target']} {active['baseline']}\n"
        )
        assert (tmp_path / "pid").read_text() == f"{os.getpid()}\n"
        assert (tmp_path / "until").read_text() == "3000\n"
        raise RuntimeError
    assert not held.exists()


def samples(home, **fields):
    now = int(time.time())
    rows = [
        {
            **dict.fromkeys(hs_resources.BUSY, 0),
            **hs_resources.FREE,
            "cpu_pct": 1,
            "gpu_busy": None,
            "gpu_free_mib": None,
            "ts": now - i,
            **fields,
        }
        for i in (2, 1)
    ]
    for name, data in (
        ("hs13.enabled", hs_resources.MARKER),
        ("hs13.json", json.dumps({"v": 1, "samples": rows}).encode()),
    ):
        f = home / name
        f.write_bytes(data)
        f.chmod(0o600)


def create_locks(home):
    home.chmod(0o700)
    for name in win.TARGETS.values():
        folder = home.parent / ("hs-" + name)
        folder.mkdir(mode=0o700)
        (folder / "deploy.lock").touch(mode=0o600)


@pytest.fixture
def merged(repo, home):
    # 真实 CLI 与真实 OS 锁。除测试临时目录外无任何落点。
    assert home == repo.parent / ".local/share/hs-ci"
    create_locks(home)
    enable(repo)
    who = "writer"
    n = send(
        repo,
        "lead",
        {
            "op": "assign",
            "task": win.TASK,
            "owner": digest(who),
            "source": SHA,
            "scope": SHA,
            "project": "app",
            "depends": "",
        },
    )
    send(repo, who, {"op": "accept", "task": win.TASK, "revision": n, "source": SHA})
    cli(repo, who, "start", win.TASK, "--write", "scripts", "--goal", "verify windows")
    tree = Path(tasks(repo)[win.TASK]["tree"])
    src = Path(__file__).parent
    (tree / "scripts").mkdir()
    for f in [
        *src.glob("coord*.py"),
        src / "hs_resources.py",
        src / "hs14_monitor_window.py",
    ]:
        shutil.copyfile(f, tree / "scripts" / f.name)
    git(tree, "add", "scripts")
    git(tree, "commit", "-m", "fixture release")
    cli(tree, who, "submit")
    validate(tree, who, "regress")
    cli(tree, who, "integrate", "--confirm", "1")
    rev = view(repo, "queue")[0]["merged"]
    assert view(repo, "history")[-1]["action"] == "push-pending"
    result(home, repo)
    samples(home)
    return tree, rev


def invoke(repo, tree, args, attempt, *, ok=True):
    master, slave = pty.openpty()
    try:
        os.write(master, f"close {attempt}\n".encode())
        res = subprocess.run(
            [
                sys.executable,
                "-B",
                SCRIPT,
                "run",
                "--resource",
                "deploy",
                "--delivery",
                "1",
                "--target",
                args[0],
                "--baseline",
                args[1],
                "--",
                *args[2:],
                "--hold",
            ],
            cwd=tree,
            env={**os.environ, "CODEX_THREAD_ID": "writer"},
            stdin=slave,
            check=False,
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert (res.returncode == 0) == ok, (res.stdout, res.stderr)
        assert ("窗口已持锁" in res.stdout) == ok
        assert not (
            repo.parent / ".local/share/hs-ci" / (win.TARGETS[args[0]] + "14") / "held"
        ).exists()
        return res.stdout + res.stderr
    finally:
        os.close(slave)
        os.close(master)


def command(repo, target, rev):
    spec = plan(target, rev)
    path = repo.parent / (win.TARGETS[target] + ".json")
    pin = manifest(path, spec)
    return (
        target,
        spec["baseline"],
        sys.executable,
        "-I",
        "-B",
        str(repo / "scripts/hs14_monitor_window.py"),
        "--manifest",
        str(path),
        "--sha256",
        pin,
    )


def complete(repo, rev, attempt, stage="deployed"):
    cli(
        repo,
        "writer",
        "record",
        "1",
        "--stage",
        stage,
        "--attempt",
        str(attempt),
        "--revision",
        rev,
        "--proof",
        "fixture",
    )


def test_same_release_two_targets(repo, home, merged):
    tree, rev = merged
    a, b = (command(repo, target, rev) for target in (BESZEL, DOZZLE))
    preflight = [*a[2:], "--check"]
    env = {**os.environ, "CODEX_THREAD_ID": "writer"}
    result(home, repo, "FAIL")
    assert (
        subprocess.run(
            preflight, env=env, cwd=tree, capture_output=True, check=False
        ).returncode
        != 0
    )
    result(home, repo)
    subprocess.run(preflight, env=env, cwd=tree, check=True)
    assert not (home / "beszel14").exists()
    assert not view(repo, "queue")[0]["deployments"]
    invoke(repo, tree, a, 1)
    assert "未核对" in invoke(repo, tree, b, 2, ok=False)
    cli(tree, "writer", "release", code=2)
    complete(repo, rev, 1)
    assert "已登记" in invoke(repo, tree, a, 2, ok=False)
    samples(home)
    invoke(repo, tree, b, 2)
    complete(repo, rev, 2)
    assert [
        (x["target"], x["baseline"], x["state"])
        for x in view(repo, "queue")[0]["deployments"]
    ] == [(a[0], a[1], "deployed"), (b[0], b[1], "deployed")]
    cli(tree, "writer", "release")
    assert not any(x["action"] == "push-confirmed" for x in view(repo, "history"))


def test_refusal_preserves_pending(repo, home, merged):
    tree, rev = merged
    a, b = (command(repo, target, rev) for target in (BESZEL, DOZZLE))
    swapped = (*a[:2], *b[2:])
    assert "不匹配" in invoke(repo, tree, swapped, 1, ok=False)
    assert view(repo, "queue")[0]["deployments"][0]["state"] == "pending"
    complete(repo, rev, 1, "aborted")
    samples(home, protected=1)
    assert "protected" in invoke(repo, tree, a, 2, ok=False)
    complete(repo, rev, 2, "aborted")
    samples(home)
    with (home.parent / "hs-beszel/deploy.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        invoke(repo, tree, a, 3, ok=False)
    complete(repo, rev, 3, "aborted")
    with (home / "worker.lock").open() as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        invoke(repo, tree, a, 4, ok=False)
    assert all(not (home / n / "held").exists() for n in ("beszel14", "dozzle14"))
