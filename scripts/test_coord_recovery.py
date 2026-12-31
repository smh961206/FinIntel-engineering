"""只用临时 Git、独立调度库与本地管道，不连接 SSH 或 TEST。"""

import fcntl
import os
import sqlite3
import subprocess as sp
import sys
from pathlib import Path
from types import SimpleNamespace

import coord
import coord_delivery as delivery
import coord_publish as pub
import pytest
from test_coord import claim, cli, finish, git, start
from test_coord import repo as repo_fixture
from test_coord_ci import home as home_fixture
from test_coord_ci import result
from test_coord_delivery import edit, validate, view

repo = repo_fixture
home = home_fixture


@pytest.mark.parametrize("case", ["recover", "approval", "timeout"])
def test_one_start_each(repo, home, monkeypatch, case):
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    (repo / ".git/info/exclude").write_text("/.finintel-coord/\n")
    target = repo.parent / "target.git"
    git(repo, "init", "--bare", "-b", "master", str(target))
    git(repo, "remote", "add", "origin", str(target))
    git(repo, "push", str(target), "master")
    trees = {k: claim(repo, k, k) for k in ("A", "B")}
    for who, tree in trees.items():
        edit(tree, who)
    workers = [start(tree, who, "submit") for who, tree in trees.items()]
    for worker in workers:
        finish(worker)
    a, b = [row["task"] for row in view(repo, "queue")]
    validate(trees[a], a, "regress")
    monkeypatch.setenv("CODEX_THREAD_ID", a)
    monkeypatch.chdir(trees[a])
    original = delivery.event
    interrupted = []

    def event(db, row, actor, action, detail):
        if action == "push-pending" and not interrupted:
            interrupted.append(detail.split()[1])
            # 真实读锁阻止提交。失败后释放读锁，由外层事务回滚并自动复核。
            reader = sqlite3.connect(repo / ".finintel-coord/state.sqlite3")
            try:
                reader.execute("BEGIN")
                reader.execute("SELECT * FROM events").fetchall()
                db.execute("PRAGMA busy_timeout=0")
                original(db, row, actor, action, detail)
                db.commit()
                pytest.fail("未产生预期读锁冲突")
            finally:
                reader.close()
        original(db, row, actor, action, detail)

    monkeypatch.setattr(delivery, "event", event)
    assert coord.main(["integrate", "--confirm", "1"]) == 0
    first = view(repo, "queue")[0]
    base, head = first["base"], first["merged"]
    assert interrupted == [head]
    monkeypatch.chdir(repo)
    result(home, repo)
    validate(trees[b], b, "regress")
    cli(trees[a], a, "release")
    log = repo.parent / "received"
    hook = target / "hooks/pre-receive"
    hook.write_text(
        "#!/bin/sh\n"
        "if ! test -f ../received; then\n"
        "  cat > ../received\n  echo 'temporarily unavailable' >&2\n  exit 1\nfi\n"
        "cat >> ../received\n"
    )
    if case == "approval":
        hook.write_text(
            "#!/bin/sh\ncat >> ../received\n"
            "echo 'approval required; temporarily unavailable' >&2\nexit 1\n"
        )
    hook.chmod(0o700)
    monkeypatch.setattr(pub, "TARGET", str(target))
    source = "import sys,coord_publish as p;p.URL=sys.argv[1];p.source(1,sys.argv[2],sys.argv[3])"
    children = []

    def local(command, **kwargs):
        assert command[0] == "ssh"
        assert command[-1].endswith("--source 1 " + base + " " + head)
        kwargs["env"] = dict(os.environ, PYTHONPATH=str(Path(pub.__file__).parent))
        child = sp.Popen(
            [sys.executable, "-B", "-c", source, str(target), base, head], cwd=repo, **kwargs
        )
        children.append(child)
        return child

    follow = []

    def fake_test(command, **kwargs):
        assert command[0] == "ssh"
        assert command[-1].endswith("coord_test.py " + head)
        follow.append(head)
        return sp.CompletedProcess(command, 0)

    def local_run(command, **kwargs):
        assert command[0] == "git"
        assert not any("github.com" in x for x in command)
        kwargs["env"]["GIT_ALLOW_PROTOCOL"] = "file"
        return sp.run(command, **kwargs)

    monkeypatch.setattr(
        pub,
        "sp",
        SimpleNamespace(
            Popen=local,
            PIPE=sp.PIPE,
            run=lambda command, **kw: (
                fake_test(command, **kw) if command[0] == "ssh" else local_run(command, **kw)
            ),
            TimeoutExpired=sp.TimeoutExpired,
        ),
    )
    if case != "recover":
        approval = case == "approval"
        with pytest.raises(RuntimeError, match="Git 命令失败" if approval else "同步恢复超时"):
            pub.relay(1, base, head, resume_seconds=5 if approval else 1)
        assert len(children) == 1
        assert not follow
        assert len(log.read_text().splitlines()) == 1
        assert delivery.git(target, "rev-parse", "master") == base
        assert delivery.git(repo, "rev-parse", "master") == head
        assert view(repo, "queue")[1]["state"] == "queued"
        last = view(repo, "history")[-1]
        assert (last["task"], last["action"], last["detail"]) == (
            a,
            "push-deferred",
            base + " " + head,
        )
        return

    send = pub.send
    lost = []

    def drop_once(*args):
        send(*args)
        if not lost:
            lost.append(head)
            assert view(repo, "queue")[1]["state"] == "queued"
            raise BrokenPipeError

    monkeypatch.setattr(pub, "send", drop_once)
    later = start(trees[b], b, "integrate", "--confirm", "2", "--resume-seconds", "20")
    try:
        pub.relay(1, base, head)
        output = finish(later)
        assert "秒后复核" in output
    finally:
        if later.poll() is None:
            later.terminate()
            later.wait(timeout=5)
    assert lost == follow == [head]
    assert len(log.read_text().splitlines()) == 2
    assert all(p.poll() is not None for p in children)
    assert delivery.git(target, "rev-parse", "master") == head
    second = view(repo, "queue")[1]
    assert second["state"] == "merged"
    assert delivery.git(repo, "rev-list", "--first-parent", "master").splitlines() == [
        second["merged"],
        head,
        base,
    ]
    events = [(e["task"], e["action"]) for e in view(repo, "history")]
    assert events.count((a, "push-deferred")) == 2
    assert events.count((a, "cleanup")) == 1
    assert events.index((a, "push-confirmed")) < events.index((b, "merged"))
    print("顺序", a, b, base, head, second["merged"], events, output)


def test_merge_timeout(repo, home):
    tree = claim(repo, "A", "A")
    edit(tree, "A")
    cli(tree, "A", "submit")
    validate(tree, "A", "regress")
    fd = os.open(repo / ".finintel-coord", os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        assert "超时" in cli(
            tree, "A", "integrate", "--confirm", "1", "--resume-seconds", "1", code=2
        )
    finally:
        os.close(fd)
    assert view(repo, "queue")[0]["state"] == "queued"


def test_stop(monkeypatch):
    for msg in (
        b"permission denied",
        b"approval required",
        b"protected branch",
        b"non-fast-forward",
        b"unknown rejection",
        b"authentication failed",
    ):
        assert not pub.transient(msg)
        assert not pub.transient(msg, receipt=True)
    assert not pub.transient(b"permission denied: connection reset", receipt=True)
    assert pub.transient(b"", receipt=True)
    assert not pub.transient(b"")
    attempts = []

    def busy(*args):
        attempts.append(args)
        raise pub.Temporary

    monkeypatch.setattr(pub, "sync_once", busy)
    with pytest.raises(RuntimeError, match="超时"):
        pub.relay(1, "old", "new", 1)
    assert len(attempts) == 1

    def permanent(*args):
        attempts.append(args)
        raise RuntimeError("版本漂移")

    monkeypatch.setattr(pub, "sync_once", permanent)
    with pytest.raises(RuntimeError, match="版本漂移"):
        pub.relay(1, "old", "new")
    assert len(attempts) == 2

    def confirmed(*args):
        attempts.append(args)
        return {}, "A"

    monkeypatch.setattr(pub, "sync_once", confirmed)
    monkeypatch.setattr(pub, "follow_test", busy)
    with pytest.raises(pub.Temporary):
        pub.relay(1, "old", "new")
    assert len(attempts) == 4
