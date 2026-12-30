"""仅在临时仓库与临时 HOME 验证跨进程互斥和收尾。"""

import fcntl
import json
import subprocess
import sys
from pathlib import Path

import coord_ci
import pytest
from test_coord import claim, cli, tasks
from test_coord import repo as repo_fixture
from test_coord_delivery import submit, validate, view

repo = repo_fixture


@pytest.fixture
def home(repo: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("HOME", str(repo.parent))
    (repo / ".finintel-coord/primary-home-dev").touch()
    ci = Path.home() / ".local/share/hs-ci"
    ci.mkdir(parents=True)
    (ci / "worker.lock").touch(mode=0o600)
    result(ci, repo)
    return ci


def result(ci: Path, repo: Path, state: str = "PASS") -> None:
    sha = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    data = {"state": state, "commit": sha, "steps": dict.fromkeys(coord_ci.STEPS, 0)}
    path = ci / "last.json"
    path.write_text(json.dumps(data))
    path.chmod(0o600)


def test_registered_same_sha(repo: Path, home: Path) -> None:
    tree = claim(repo, "A", "A")
    branch = tasks(repo)["A"]["branch"]
    assert branch.startswith("task/a-")
    assert (
        subprocess.run(["git", "worktree", "remove", str(tree)], cwd=repo, check=False).returncode
        != 0
    )
    cli(repo, "A", "finish", "1", code=2)
    assert tree.exists()
    cli(repo, "B", "claim", "B", "--goal", "另一个", "--write", "A", code=2)


def test_heavy(repo: Path, home: Path) -> None:
    tree = claim(repo, "A", "A")
    lock = home / "worker.lock"
    args = ("run", "--resource", "heavy", "--wait", "0", "--", sys.executable, "-c")
    with lock.open() as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert "超时" in cli(tree, "A", *args, "raise SystemExit(3)", code=2)
        assert "ok" in cli(
            tree,
            "A",
            "run",
            "--resource",
            "unit",
            "--",
            sys.executable,
            "-c",
            "print('ok')",
        )
    probe = f"import os; assert {str(lock)!r} in [os.readlink('/proc/self/fd/'+i) for i in os.listdir('/proc/self/fd') if os.path.exists('/proc/self/fd/'+i)]; "
    cli(tree, "A", *args, probe)
    validate(tree, "A", program=probe)
    lock.rename(home / "original")
    cli(tree, "A", *args, "pass", code=2)
    assert not lock.exists()
    lock.symlink_to(home / "original")
    cli(tree, "A", *args, "pass", code=2)


def test_ci_and_finish(repo: Path, home: Path) -> None:
    tree = submit(repo)
    validate(tree, "A", "regress")
    result(home, repo, "FAIL")
    assert "暂停" in cli(tree, "A", "integrate", "--confirm", "1", code=2)
    result(home, repo)
    cli(tree, "A", "integrate", "--confirm", "1")
    cli(repo, "A", "finish", "1", code=2)
    cli(tree, "A", "release")
    cli(repo, "B", "finish", "1", code=2)
    with (tree / "feature").open():
        assert "占用" in cli(repo, "A", "finish", "1", code=2)
    (tree / "extra").write_text("fixture")
    cli(repo, "A", "finish", "1", code=2)
    assert tree.exists()
    (tree / "extra").rename(repo / "saved")
    cli(repo, "A", "finish", "1")
    assert not tree.exists()
    assert (
        subprocess.check_output(
            ["git", "branch", "--format=%(refname:short)"], cwd=repo, text=True
        ).strip()
        == "master"
    )
    assert view(repo, "queue")[0]["recycled"]
