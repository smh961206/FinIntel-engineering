"""仅在临时仓库与临时 HOME 验证跨进程互斥和收尾。"""

import fcntl
import json
import subprocess
import sys
from pathlib import Path

import coord
import coord_ci
import coord_publish
import pytest
from test_coord import claim, cli, git, tasks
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


def test_previous_delivery_blocks_until_exact_receipt(
    repo: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    store = coord.Registry()
    a, b = submit(repo), submit(repo, "B")
    validate(a, "A", "regress")
    cli(a, "A", "integrate", "--confirm", "1")
    first = view(repo, "queue")[0]
    pair = first["base"] + " " + first["merged"]
    pending = view(repo, "history")[-1]
    assert (pending["action"], pending["detail"]) == ("push-pending", pair)
    result(home, repo)
    validate(b, "B", "regress")
    merge = ("integrate", "--confirm", "2", "--resume-seconds", "0")
    assert "尚未收尾" in cli(b, "B", *merge, code=2)
    cli(a, "A", "release")
    assert "尚未收尾" in cli(b, "B", *merge, code=2)
    cli(repo, "A", "finish", "1")
    assert any(
        e["action"] == "push-deferred" and e["detail"] == pair for e in view(repo, "history")
    )
    assert "公开确认" in cli(b, "B", *merge, code=2)

    # home-dev 直推前回读中断，仍须保留前项阻塞。
    (repo / ".git/info/exclude").write_text("/.finintel-coord/\n")
    git(repo, "remote", "add", "origin", coord_publish.URL)

    def unavailable(*args: object) -> str:
        raise RuntimeError("离线夹具")

    monkeypatch.setenv("CODEX_THREAD_ID", "A")
    monkeypatch.setattr(coord_publish, "read_master", unavailable)
    with pytest.raises(RuntimeError, match="离线夹具"):
        coord_publish.relay(1, first["base"], first["merged"])
    assert "公开确认" in cli(b, "B", *merge, code=2)

    def receipt(who: str, action: str, detail: str = pair) -> None:
        with store.transaction() as db:
            item = db.execute("SELECT * FROM deliveries WHERE id=1").fetchone()
            coord_ci.delivery.event(db, item, who, action, detail)

    for actor, action, detail in (
        ("A", "push-confirmed", first["merged"] + " " + first["merged"]),
        ("A", "push-confirmed", pair[::-1]),
        ("B", "push-confirmed", pair),
        ("A", "push-pending", pair),
        ("A", "push-deferred", pair),
    ):
        receipt("A", "push-confirmed")
        receipt(actor, action, detail)
        assert "公开确认" in cli(b, "B", *merge, code=2)
    assert coord_ci.delivery.git(repo, "rev-parse", "HEAD") == first["merged"]
    assert view(repo, "queue")[1]["state"] == "queued"
    receipt("A", "push-confirmed")
    with store.transaction() as db:
        db.execute("INSERT INTO deployments(delivery,state) VALUES(1,'pending')")
    assert "发布尚未核销" in cli(b, "B", *merge, code=2)
    with store.transaction() as db:
        db.execute("UPDATE deployments SET state='aborted' WHERE delivery=1")
        db.execute("UPDATE events SET action='missing' WHERE action='cleanup'")
    assert "公开确认" in cli(b, "B", *merge, code=2)
    with store.transaction() as db:
        db.execute("UPDATE events SET action='cleanup' WHERE action='missing'")
    with pytest.raises(coord_ci.Blocked, match="主线与最近合入"):
        coord_ci.require_published(store, first["base"])
    cli(b, "B", *merge)
    second = view(repo, "queue")[1]
    assert second["state"] == "merged"
    cli(b, "B", "release")
    cli(repo, "B", "finish", "2")
    with store.transaction() as db:
        item = db.execute("SELECT * FROM deliveries WHERE id=2").fetchone()
        coord_ci.delivery.event(
            db, item, "B", "push-confirmed", second["base"] + " " + second["merged"]
        )
        db.execute("INSERT INTO deployments(delivery,state) VALUES(1,'pending')")
    with pytest.raises(coord_ci.Blocked, match="交付 1 发布尚未核销"):
        coord_ci.require_published(store, second["merged"])


def test_pending_failure_recovers_same_merge(
    repo: Path, home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(repo)
    store = coord.Registry()
    tree = submit(repo)
    validate(tree, "A", "regress")
    with store.transaction() as db:
        db.execute(
            "CREATE TRIGGER fail_pending BEFORE INSERT ON events "
            "WHEN NEW.action='push-pending' BEGIN SELECT RAISE(ABORT,'fixture'); END"
        )
    merge = ("integrate", "--confirm", "1")
    assert "fixture" in cli(tree, "A", *merge, code=2)
    head = coord_ci.delivery.git(repo, "rev-parse", "HEAD")
    assert view(repo, "queue")[0]["state"] == "queued"
    assert not any(e["action"] == "merged" for e in view(repo, "history"))
    with store.transaction() as db:
        db.execute("DROP TRIGGER fail_pending")
    cli(tree, "A", *merge)
    assert view(repo, "queue")[0]["merged"] == head
    assert [e["action"] for e in view(repo, "history")][-2:] == [
        "merged",
        "push-pending",
    ]
