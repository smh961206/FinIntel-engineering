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


def test_relay_keeps_parallel_fork(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    remote = repo.parent / "public.git"
    bare = repo.parent / "relay.git"
    for path in (bare, remote):
        git(repo, "init", "--bare", str(path))

    def local(*args: str) -> bytes:
        return subprocess.check_output(["git", *args], cwd=repo)

    def relay(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=bare, text=True).strip()

    git(repo, "checkout", "-b", "task/a")
    edit(repo, "a")
    git(repo, "checkout", "master")
    edit(repo, "b")
    base = local("rev-parse", "HEAD").decode().strip()
    git(repo, "push", remote.as_uri(), base + ":" + pub.REF)
    git(repo, "merge", "--no-ff", "-m", "merge", "task/a")
    head = local("rev-parse", "HEAD").decode().strip()
    pub.fetch_base(relay, remote.as_uri(), base)
    objects = local("rev-list", "--objects", "--no-object-names", base + ".." + head)
    pack = subprocess.check_output(["git", "pack-objects", "--stdout"], input=objects, cwd=repo)
    subprocess.run(["git", "index-pack", "--stdin"], input=pack, cwd=bare, check=True)
    pub.send(relay, remote.as_uri(), base, head, lambda: None)
    assert pub.read_master(relay, remote.as_uri()) == head
