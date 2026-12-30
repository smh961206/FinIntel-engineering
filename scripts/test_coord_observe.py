"""对话开工、旧工作树提示与本机看板的 Git 隔离验证。"""

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from test_coord import cli, git, tasks
from test_coord import repo as repo_fixture

repo = repo_fixture
ROOT = Path(__file__).resolve().parents[1]


def test_start_idempotent(repo: Path) -> None:
    args = ("start", "--goal", "检验表单", "--write", "feature")
    cli(repo, "a", *args)
    before = tasks(repo)
    assert next(iter(before)).startswith("LOCAL-")
    assert "沿用" in cli(repo, "a", *args)
    assert "冲突" in cli(repo, "b", *args, code=2)
    assert tasks(repo) == before
    assert "冲突" in cli(
        repo, "a", "start", "OTHER", "--goal", "其他", "--write", "feature", code=2
    )


def test_legacy_and_board(repo: Path) -> None:
    old = repo.parent / "old tree"
    git(repo, "worktree", "add", "-b", "legacy", str(old))
    (old / "feature").write_text("in progress")
    git(old, "add", "feature")
    (old / "feature").write_text("local")
    (old / "secret-file").write_text("never display my contents")
    args = ("start", "A", "--goal", "目标 <script> 未完", "--write", "feature")
    out = cli(repo, "a", *args)
    assert "范围交叉 1 处" in out
    assert "legacy" in out
    tree = Path(tasks(repo)["A"]["tree"])
    cli(tree, "a", "handoff", "--done", "工作", "--next", "继续")
    cli(repo, "reader", "board")
    f = repo / ".finintel-coord/board.html"
    page = f.read_text()
    assert "待接管" in page
    assert "legacy" in page
    assert "范围交叉 · A" in page
    assert "目标 &lt;script&gt;" in page
    assert "<script>" not in page
    assert "secret-file" not in page
    assert "never display" not in page
    assert not f.stat().st_mode & 0o077
    assert (old / "feature").read_text() == "local"
    assert subprocess.check_output(["git", "show", ":feature"], cwd=old) == b"in progress"


@pytest.mark.parametrize("source", ["startup", "fork", "resume"])
def test_session_contract(repo: Path, source: str) -> None:
    config = json.loads((ROOT / ".codex/hooks.json").read_text())
    hook = config["hooks"]["SessionStart"][0]
    assert hook["matcher"] == "startup|resume|fork"
    assert source in hook["matcher"].split("|")
    script = repo / "scripts"
    script.mkdir()
    shutil.copy(ROOT / "scripts/coord_observe.py", script)
    py = repo / "backend/.venv/bin/python"
    py.parent.mkdir(parents=True)
    py.symlink_to(sys.executable)
    cli(repo, "a", "start", "A", "--goal", "不应回传", "--write", "one")
    tree = Path(tasks(repo)["A"]["tree"])
    result = subprocess.run(
        ["/bin/sh", "-c", hook["hooks"][0]["command"]],
        input=json.dumps({"source": source}),
        capture_output=True,
        text=True,
        cwd=tree,
        check=True,
        env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
    )
    payload = json.loads(result.stdout)["hookSpecificOutput"]
    assert payload["hookEventName"] == "SessionStart"
    assert "已登记 1 项" in payload["additionalContext"]
    assert "不应回传" not in result.stdout
    assert len(tasks(repo)) == 1


def test_no_db_recreation(repo: Path) -> None:
    file = repo / ".finintel-coord/state.sqlite3"
    file.rename(file.with_name("saved"))
    cli(repo, "reader", "board", code=2)
    assert not file.exists()
    assert not (file.parent / "board.html").exists()


def test_retired_main_and_old_tree_refuse_local_commands(repo: Path) -> None:
    legacy = repo.parent / "legacy"
    git(repo, "worktree", "add", "-b", "legacy", str(legacy))
    folder = repo / ".finintel-coord"
    (folder / "home-dev-only").touch()
    before = (folder / "state.sqlite3").read_bytes()
    for root in (repo, legacy):
        for args in (
            ("init",),
            ("status",),
            ("start", "A", "--goal", "样本", "--write", "a"),
        ):
            assert "home-dev" in cli(root, "a", *args, code=2)
    assert (folder / "state.sqlite3").read_bytes() == before
    script = repo / "scripts"
    script.mkdir()
    shutil.copy(ROOT / "scripts/coord_observe.py", script)
    output = subprocess.check_output(
        [sys.executable, "-IB", script / "coord_observe.py", "session"],
        cwd=legacy,
        text=True,
    )
    assert "home-dev" in json.loads(output)["hookSpecificOutput"]["additionalContext"]


def test_persistent_home_tasks(repo: Path) -> None:
    folder = repo / ".finintel-coord"
    (folder / "primary-home-dev").touch()
    cli(repo, "a", "start", "A", "--goal", "样本", "--write", "feature")
    tree = Path(tasks(repo)["A"]["tree"])
    assert tree.parent.parent == folder / "worktrees"
    assert "冲突" in cli(repo, "b", "start", "B", "--goal", "另一个", "--write", "feature", code=2)
    cli(tree, "a", "verify")
    cli(tree, "a", "release")
    assert not tasks(repo)
    assert tree.is_dir()
