"""只用临时 Git 仓库验证旧工作树接入和对话状态。"""

import subprocess
import sys
from pathlib import Path

from test_coord import cli, git, tasks
from test_coord import repo as repo_fixture

repo = repo_fixture


def rev(tree: Path, name: str = "HEAD") -> str:
    return subprocess.check_output(["git", "rev-parse", name], cwd=tree, text=True).strip()


def old(repo: Path, name: str = "old") -> Path:
    path = repo.parent / name
    git(repo, "worktree", "add", "-b", name, str(path))
    return path


def args(tree: Path, name: str = "OLD", path: str = "feature") -> tuple[str, ...]:
    return (
        "attach",
        name,
        "--goal",
        name,
        "--branch",
        tree.name,
        "--confirm-head",
        rev(tree),
        "--write",
        path,
    )


def board(root: Path) -> str:
    cli(root, "reader", "board")
    return (root / ".finintel-coord/board.html").read_text()


def test_legacy_preserved_and_idempotent(repo: Path) -> None:
    tree = old(repo)
    (tree / "feature").write_text("staged")
    git(tree, "add", "feature")
    (tree / "feature").write_text("unstaged")
    (tree / "draft").write_text("local")
    index = Path(rev(tree, "--absolute-git-dir")) / "index"
    before = index.read_bytes()
    base = rev(tree)
    cmd = (*args(tree), "draft")
    cli(tree, "alice", *cmd)
    assert "已登记" in cli(tree, "alice", *cmd)
    cli(tree, "bob", *cmd, code=2)
    cli(tree, "alice", "verify")
    cli(tree, "alice", "run", "--resource", "unit", "--", sys.executable, "-c", "pass")
    assert index.read_bytes() == before
    assert (tree / "feature").read_text() == "unstaged"
    assert (tree / "draft").read_text() == "local"
    assert rev(tree) == base
    assert tasks(repo)["OLD"]["tree"] == str(tree)
    assert "已接入" in board(repo)
    cli(tree, "alice", "release", code=2)


def test_reject_overlap_and_stale(repo: Path) -> None:
    tree = old(repo)
    cmd = args(tree)
    cli(repo, "a", *cmd, code=2)
    git(repo, "worktree", "lock", str(tree))
    cli(tree, "a", *cmd, code=2)
    git(repo, "worktree", "unlock", str(tree))
    (tree / "other").write_text("other")
    cli(tree, "a", *cmd, code=2)
    git(tree, "add", "other")
    git(tree, "commit", "-m", "other")
    cli(tree, "a", *cmd, code=2)
    cli(tree, "a", *args(tree), code=2)
    assert tasks(repo) == {}
    cli(repo, "b", "start", "B", "--goal", "B", "--write", "other")
    cli(tree, "a", *args(tree, "OLD", "other"), code=2)
    assert set(tasks(repo)) == {"B"}
    assert (tree / "other").read_text() == "other"


def test_no_detached_or_release_tree(repo: Path) -> None:
    tree = repo.parent / "detached"
    git(repo, "worktree", "add", "--detach", str(tree))
    cli(tree, "a", *args(tree), code=2)
    path = repo / "data/releases/release"
    git(repo, "worktree", "add", "-b", "release", str(path))
    cli(path, "a", *args(path), code=2)
    assert tasks(repo) == {}


def test_receipt_and_status(repo: Path) -> None:
    for state, expected in (
        ("notified", "待接入"),
        ("readonly", "已确认只读"),
        ("conflict", "存在冲突"),
        ("ended", "任务已结束"),
    ):
        cli(repo, "sender", "contact", "alice", "--state", state, "--receipt", "turn-1234")
        assert expected in board(repo)
        assert not tasks(repo)
    cli(repo, "sender", "contact", "alice", "--state", "joined", "--receipt", "fake", code=2)
    tree = old(repo)
    cli(tree, "alice", *args(tree))
    cli(repo, "sender", "contact", "alice", "--state", "ended", "--receipt", "wrong", code=2)
    assert "已接入" in board(repo)
    cli(tree, "alice", "handoff", "--done", "已接入", "--next", "继续")
    assert "已交接" in board(repo)
    gen = tasks(repo)["OLD"]["generation"]
    cli(repo, "bob", "recover", "OLD", "--confirm-stopped", gen)
    cli(tree, "alice", *args(tree), code=2)
    cli(tree, "bob", "release")
    assert "任务已结束" in board(repo)
    assert tree.exists()


def test_never_rebuild_missing_legacy(repo: Path) -> None:
    tree = old(repo)
    cli(tree, "alice", *args(tree))
    tree.rename(repo.parent / "preserved")
    cli(repo, "alice", "resume", "OLD", code=2)
    assert not tree.exists()
    assert set(tasks(repo)) == {"OLD"}
