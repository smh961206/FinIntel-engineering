"""只在 pytest 临时 Git 仓库中运行，不读取业务配置、不使用真实命令队列。"""

import json
import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

SCRIPT = str(Path(__file__).with_name("coord.py").resolve())


def git(root: Path, *args: str) -> None:
    subprocess.run(["git", *args], cwd=root, check=True, capture_output=True)


def start(root: Path, who: str, *args: str) -> subprocess.Popen[str]:
    return subprocess.Popen(
        [sys.executable, "-B", SCRIPT, *args],
        cwd=root,
        env={**os.environ, "CODEX_THREAD_ID": who},
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )


def finish(proc: subprocess.Popen[str], code: int = 0) -> str:
    out, err = proc.communicate(timeout=12)
    assert proc.returncode == code, (out, err)
    return out + err


def cli(root: Path, who: str, *args: str, code: int = 0) -> str:
    return finish(start(root, who, *args), code)


def tasks(root: Path) -> dict[str, dict[str, str]]:
    rows = [
        json.loads(line)
        for line in cli(root, "reader", "status").splitlines()
        if line.startswith("{")
    ]
    return {row["task"]: row for row in rows}


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    for k in os.environ:
        if k.startswith("GIT_") or k == "FININTEL_COORD_RUN":
            monkeypatch.delenv(k)
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    root = tmp_path / "main"
    root.mkdir()
    git(root, "init", "-b", "master")
    git(root, "config", "user.name", "fixture")
    git(root, "config", "user.email", "fake@example.invalid")
    (root / "feature").write_text("baseline")
    git(root, "add", "feature")
    git(root, "commit", "-m", "fixture")
    cli(root, "fixture", "init")
    return root


def claim(root: Path, name: str, path: str) -> Path:
    cli(root, name, "claim", name, "--goal", "修复" + name, "--write", path)
    return Path(tasks(root)[name]["tree"])


def run(root: Path, who: str, pool: str, program: str, wait: int = 5) -> subprocess.Popen[str]:
    return start(
        root,
        who,
        "run",
        "--resource",
        pool,
        "--wait",
        str(wait),
        "--",
        sys.executable,
        "-c",
        program,
    )


def test_atomic_claim(repo: Path) -> None:
    args = ("claim", "M1-A", "--goal", "独立任务", "--write", "feature")
    workers = [start(repo, who, *args) for who in ("one", "two")]
    output = [p.communicate(timeout=10) for p in workers]
    assert sorted(p.wait() for p in workers) == [0, 2], output
    assert "冲突" in str(output)
    row = tasks(repo)["M1-A"]
    tree = Path(row["tree"])
    assert tasks(tree) == tasks(repo)
    assert tree != repo
    assert (tree / "feature").read_text() == "baseline"
    cli(repo, row["owner"], "resume", "M1-A", code=2)


def test_collision_and_scope(repo: Path) -> None:
    cli(repo, "A", "claim", "A", "--goal", "音频，补偿", "--issue", "gap", "--write", "web/ui")
    a = Path(tasks(repo)["A"]["tree"])
    for goal, issue, path in [
        ("音频补偿", "", "elsewhere"),
        ("其他", "GAP", "elsewhere"),
        ("其他", "", "Web"),
        ("其他", "", "WEB/UI/file"),
        ("其他", "", "../escape"),
        ("其他", "", ".git/config"),
        ("其他", "", "/absolute"),
    ]:
        cli(repo, "B", "check", "B", "--goal", goal, "--issue", issue, "--write", path, code=2)
    b = claim(repo, "B", "web/ui2")
    cli(b, "B", "extend", "--write", "web", code=2)
    (b / "link").symlink_to(repo)
    cli(b, "B", "extend", "--write", "link/file", code=2)
    (b / "link").unlink()
    (b / "new").write_text("保留")
    cli(b, "B", "verify", code=2)
    cli(b, "B", "extend", "--write", "new")
    cli(b, "B", "verify")
    cli(b, "B", "release", code=2)
    git(b, "add", "new")
    git(b, "commit", "-m", "own")
    cli(b, "B", "release")
    assert (b / "new").read_text() == "保留"
    assert set(tasks(a)) == {"A"}


def test_verify_history_and_recovery(repo: Path) -> None:
    a = claim(repo, "A", "web")
    gen = tasks(a)["A"]["generation"]
    (a / "feature").write_text("local")
    git(a, "add", "feature")
    (a / "feature").write_text("baseline")
    cli(a, "A", "verify", code=2)
    git(a, "commit", "-m", "outside")
    git(a, "restore", "feature")
    cli(a, "A", "verify", code=2)
    cli(a, "A", "release", code=2)
    (a / "unfinished").write_text("draft")
    cli(repo, "B", "recover", "A", "--confirm-stopped", gen)
    cli(repo, "C", "recover", "A", "--confirm-stopped", gen, code=2)
    cli(a, "A", "extend", "--write", "feature", code=2)
    cli(a, "B", "extend", "--write", "feature", "unfinished")
    cli(a, "B", "verify")
    assert (a / "unfinished").read_text() == "draft"
    assert (repo / "feature").read_text() == "baseline"


def wait_file(marker: Path) -> None:
    end = time.monotonic() + 5
    while not marker.exists() and time.monotonic() < end:
        time.sleep(0.05)
    assert marker.exists()


def hold_program(repo: Path) -> str:
    return f"""import pathlib,time
root = pathlib.Path({str(repo)!r})
(root / 'running').touch()
end=time.monotonic()+8
while not (root / 'stop').exists() and time.monotonic()<end:
    time.sleep(0.03)
(root / 'done').touch()
"""


def test_fifo_and_limits(repo: Path) -> None:
    a, b, c = [claim(repo, who, who) for who in "ABC"]
    first = run(a, "A", "docker", hold_program(repo))
    wait_file(repo / "running")
    gen = tasks(a)["A"]["generation"]
    try:
        cli(repo, "D", "recover", "A", "--confirm-stopped", gen, code=2)
        cli(a, "A", "release", code=2)
        assert "超时" in finish(run(b, "B", "media", "raise SystemExit(99)", 0), 2)
        finish(run(c, "C", "unit", "raise SystemExit(7)"), 7)
        order = repo / "order"
        cmd = f"open({str(order)!r},'a').write"
        second = run(b, "B", "backend-test", cmd + "('B')")
        assert second.stderr is not None
        assert "申请" in second.stderr.readline()
        third = run(c, "C", "web-test", cmd + "('C')")
        assert third.stderr is not None
        assert "申请" in third.stderr.readline()
        assert not order.exists()
    finally:
        (repo / "stop").touch()
    for p in first, second, third:
        finish(p)
    assert order.read_text() == "BC"
    assert all(row["ticket"] is None for row in tasks(repo).values())


def test_orphan_child_keeps_lock(repo: Path) -> None:
    a = claim(repo, "A", "a")
    b = claim(repo, "B", "b")
    parent = run(a, "A", "build", hold_program(repo))
    wait_file(repo / "running")
    try:
        parent.kill()
        parent.wait(timeout=4)
        assert "超时" in finish(run(b, "B", "postgres", "pass", 0), 2)
    finally:
        (repo / "stop").touch()
        parent.communicate(timeout=6)
    wait_file(repo / "done")
    finish(run(b, "B", "postgres", "pass"))
    cli(a, "A", "release")


def test_missing_state_fails_closed(repo: Path) -> None:
    a = claim(repo, "A", "a")
    cli(repo, "A", "init", code=2)
    db = repo / ".finintel-coord" / "state.sqlite3"
    db.rename(db.with_suffix(".saved"))
    marker = repo / "bad"
    finish(run(a, "A", "merge", f"open({str(marker)!r}, 'w')"), 2)
    assert not marker.exists()
    assert not db.exists()
    cli(repo, "A", "init", code=2)


def test_unit_limit_and_cancelled_waiter(repo: Path) -> None:
    a, b, c = [claim(repo, who, who) for who in "ABC"]
    running = run(a, "A", "unit", hold_program(repo))
    wait_file(repo / "running")
    other = run(b, "B", "unit", hold_program(repo).replace("running", "other"))
    try:
        wait_file(repo / "other")
        assert "超时" in finish(run(c, "C", "unit", "raise SystemExit(99)", 0), 2)
        queued = run(c, "C", "unit", "raise SystemExit(99)")
        assert queued.stderr is not None
        assert "申请" in queued.stderr.readline()
        queued.kill()
        queued.communicate(timeout=5)
        cli(c, "C", "release")
    finally:
        (repo / "stop").touch()
    finish(running)
    finish(other)


def test_resume_after_creation_failure(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    # 在一次性仓库构造同名分支前缀冲突。用改名保留原引用。
    git(repo, "branch", "codex")
    cli(repo, "A", "claim", "A", "--goal", "工作树", "--write", "web", code=2)
    tree = Path(tasks(repo)["A"]["tree"])
    assert not tree.exists()
    git(repo, "branch", "-m", "codex", "old")
    cli(repo, "B", "resume", "A", code=2)
    cli(repo, "A", "resume", "A")
    cli(tree, "A", "verify")
    monkeypatch.setenv("FININTEL_COORD_RUN", "1")
    assert "禁止嵌套" in finish(run(tree, "A", "unit", "pass"), 2)
