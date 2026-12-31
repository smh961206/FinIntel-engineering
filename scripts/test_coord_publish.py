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
            pub.send(call, target, base, head, confirm, destination=target)
        assert pub.read_master(call, target) == other
    elif case == "drift":
        with pytest.raises(RuntimeError):
            pub.send(call, target, base, head, confirm, destination=target)
        assert pub.read_master(call, target) == base
    else:
        pub.send(call, target, base, head, confirm, destination=target)
        if case == "recheck":
            pub.send(call, target, base, head, confirm, destination=target)
        assert call("ls-remote", "--refs", target) == head + "\t" + pub.REF


def test_direct_parallel_fork(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    remote = repo.parent / "public.git"
    git(repo, "init", "--bare", str(remote))
    git(repo, "remote", "add", "origin", remote.as_uri())

    def local(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=repo, text=True).strip()

    git(repo, "checkout", "-b", "task/a")
    edit(repo, "a")
    git(repo, "checkout", "master")
    edit(repo, "b")
    base = local("rev-parse", "HEAD")
    git(repo, "push", remote.as_uri(), base + ":" + pub.REF)
    git(repo, "merge", "--no-ff", "-m", "merge", "task/a")
    head = local("rev-parse", "HEAD")
    pub.send(local, remote.as_uri(), base, head, lambda: None, destination="origin")
    pub.refresh_tracking(local, head)
    assert pub.read_master(local, remote.as_uri()) == head
    assert local("rev-parse", "origin/master") == head
    assert not (repo / ".git/FETCH_HEAD").exists()


def test_refresh_failure_only_warns(capsys):
    def offline(*args):
        raise pub.Temporary

    pub.refresh_tracking(offline, "head")
    assert "刷新未核实" in capsys.readouterr().err


def test_test_runs_locally(repo, monkeypatch):
    import sys

    (repo / ".git/info/exclude").write_text("/.finintel-coord/\n")
    monkeypatch.chdir(repo)
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], text=True).strip()
    calls = []
    original = subprocess.run

    def local(command, **kw):
        if command[0] == sys.executable:
            calls.append(command)
            return subprocess.CompletedProcess(command, 0)
        return original(command, **kw)

    monkeypatch.setattr(pub.sp, "run", local)
    pub.follow_test(head)
    assert calls == [[sys.executable, "-B", "scripts/coord_test.py", head]]
