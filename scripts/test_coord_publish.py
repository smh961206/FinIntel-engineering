"""只用临时裸库，不访问真实身份、已配置远端或 GitHub。"""

import subprocess
from pathlib import Path

import coord_publish as pub
import pytest
from test_coord import git
from test_coord import repo as repo_fixture
from test_coord_delivery import edit

repo = repo_fixture


@pytest.mark.parametrize("case", ["normal", "diverged", "drift", "recheck"])
def test_only_master(repo: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    target = str(repo.parent / "fixture.git")

    def call(*args: str) -> str:
        return subprocess.check_output(
            ["git", *args], cwd=repo, text=True, stderr=subprocess.PIPE
        ).strip()

    git(repo, "init", "--bare", target)
    base = call("rev-parse", "HEAD")
    git(repo, "push", target, base + ":" + pub.REF)
    git(repo, "config", "push.followTags", "true")
    git(repo, "branch", "retained")
    edit(repo, "work.txt")
    git(repo, "tag", "-a", "test-tag", "-m", "not published")
    head = call("rev-parse", "HEAD")

    def confirm():
        if case == "drift":
            raise RuntimeError("主线漂移")

    if case == "diverged":
        other = call("commit-tree", base + "^{tree}", "-p", base, "-m", "peer")
        git(repo, "push", target, other + ":" + pub.REF)
        with pytest.raises(RuntimeError):
            pub.send(call, target, base, head, confirm)
        assert pub.read_master(call, target) == other
    elif case == "drift":
        with pytest.raises(RuntimeError):
            pub.send(call, target, base, head, confirm)
        assert pub.read_master(call, target) == base
    else:
        pub.send(call, target, base, head, confirm)
        if case == "recheck":
            pub.send(call, target, base, head, confirm)
        assert call("ls-remote", "--refs", target) == head + "\t" + pub.REF
