"""临时 Git、临时协调库和合成摘要，不读取实际任务、身份或凭据。"""

import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from coord_delivery import Blocked, git
from coord_p3 import (
    PROGRESS,
    binding,
    digest,
    endpoint,
    envelope,
    epoch,
    reference,
    windows,
)
from test_coord import SCRIPT, claim, cli, tasks
from test_coord import repo as repo_fixture
from test_coord_delivery import edit, validate

repo = repo_fixture
SHA = "a" * 64
WINDOW = (
    b'{"v":1,"task":"HS-03","stage":"validation","result":"passed",'
    b'"evidence_sha256":"' + b"a" * 64 + b'","observed_at":1798771200,"reason":"none"}'
)


def save(root: Path, policy: dict) -> None:
    path = root / ".finintel-coord/p3-trust.json"
    tmp = path.with_suffix(".new")
    tmp.touch(mode=0o600)
    tmp.write_text(json.dumps(policy))
    tmp.replace(path)


def roster(root: Path) -> dict:
    return json.loads((root / ".finintel-coord/p3-trust.json").read_text())


def relay(root: Path, actor: str, request: dict) -> tuple[str, list[str]]:
    if actor not in ("lead", "intake", "replacement", "ops", "intake2"):
        return actor, []
    policy = roster(root)
    key = digest(actor)
    remote = binding(policy, key, policy["members"][key]["role"])
    with sqlite3.connect(root / ".finintel-coord/state.sqlite3") as db:
        ref = reference(
            binding(policy, digest("bridge"), "app"), remote, envelope(policy, request, epoch(db))
        )
    policy["relay"][ref] = key
    save(root, policy)
    return "bridge", ["--relay", ref]


def switch(root: Path, op: str, code: int = 0) -> None:
    actor, flags = relay(root, "lead", {"op": op, "head": git(root, "rev-parse", "HEAD")})
    cli(root, actor, "p3", op, "--confirm", op, *flags, code=code)


def send(root: Path, actor: str, data: dict | bytes, code: int = 0) -> int:
    external = isinstance(data, bytes)
    request = data
    if isinstance(data, bytes):
        request = {"op": "windows", **json.loads(data)}
    assert isinstance(request, dict)
    actor, flags = relay(root, actor, request)
    result = subprocess.run(
        [sys.executable, "-B", SCRIPT, "p3", "windows" if external else "record", *flags],
        check=False,
        cwd=root,
        env={**os.environ, "CODEX_THREAD_ID": actor},
        input=data if isinstance(data, bytes) else json.dumps(data).encode(),
        capture_output=True,
        timeout=10,
    )
    assert result.returncode == code, result.stderr
    assert b"private-body" not in result.stderr + result.stdout
    return int(result.stdout.split()[-1]) if code == 0 else 0


def show(root: Path) -> dict:
    return json.loads(cli(root, "reader", "p3", "show"))


def enable(root: Path) -> None:
    if not (root / ".finintel-coord/p3-trust.json").exists():
        sites = {"home": endpoint(root), "mac": digest("mac"), "windows": digest("windows")}
        members = {}
        for role, names, site in (
            ("app", "bridge writer worker new APP-B PROGRESS-01 next", "home"),
            ("lead", "lead replacement", "mac"),
            ("intake", "intake intake2", "mac"),
            ("ops", "ops", "windows"),
        ):
            for name in names.split():
                members[digest(name)] = {
                    "role": role,
                    "endpoint": sites[site],
                    "confirmation": digest("ok" + name),
                }
        save(
            root,
            {
                "sites": sites,
                "members": members,
                "initial": {
                    "lead": digest("lead"),
                    "intake": digest("intake"),
                    "summary": digest("writer"),
                },
                "relay": {},
            },
        )
    switch(root, "upgrade")


def assign(root: Path, task: str = "APP-01", deps: str = "", actor: str = "worker") -> int:
    return send(
        root,
        "lead",
        {
            "op": "assign",
            "task": task,
            "project": "ops" if task.startswith("HS-") else "app",
            "scope": SHA,
            "owner": digest("ops" if task.startswith("HS-") else actor),
            "source": SHA,
            "depends": deps,
        },
    )


def test_explicit_upgrade_and_non_destructive_rollback(repo: Path) -> None:
    file = repo / ".finintel-coord/state.sqlite3"
    before = file.read_bytes()
    assert show(repo) == {}
    cli(repo, "lead", "p3", "upgrade", code=2)
    assert file.read_bytes() == before
    tree = claim(repo, "A", "feature")
    cli(repo, "lead", "p3", "upgrade", "--confirm", "upgrade", code=2)
    cli(tree, "A", "release")
    enable(repo)
    assert json.loads(cli(repo, "worker", "p3", "identity"))["actor"] == digest("worker")
    assign(repo)
    state = show(repo)
    cli(repo, "other", "p3", "rollback", "--confirm", "rollback", code=2)
    args = relay(repo, "lead", {"op": "upgrade", "head": git(repo, "rev-parse", "HEAD")})[1]
    switch(repo, "rollback")
    cli(repo, "bridge", "p3", "upgrade", "--confirm", "upgrade", *args, code=2)
    assert not show(repo)
    assert not tasks(repo)
    cli(repo, "other", "p3", "upgrade", "--confirm", "upgrade", code=2)
    enable(repo)
    assert show(repo) == state
    with sqlite3.connect(file) as db:
        assert db.execute("PRAGMA user_version").fetchone()[0] == 1
        assert db.execute("SELECT count(*) FROM events WHERE action='release'").fetchone()[0] == 1


def test_windows_wire_and_board(repo: Path) -> None:
    assert len(WINDOW) == 187
    assert (
        hashlib.sha256(WINDOW).hexdigest()
        == "22cba7ed504e2653b3621b126af083182c3da85350f467f843748e744d5cb9b1"
    )
    enable(repo)
    send(repo, "lead", WINDOW, 2)
    assign(repo, "HS-03")
    before = show(repo)
    send(repo, "other", WINDOW, 2)
    first = send(repo, "lead", WINDOW)
    assert send(repo, "lead", WINDOW) == first
    state = show(repo)
    assert len(state["external"]) == 1
    assert state["orders"] == before["orders"]
    assert not state["notices"]
    assert not state["pending"]
    assert not cli(repo, "reader", "queue")
    page = Path(cli(repo, "reader", "board").strip()).read_text()
    assert "仅外部证据" in page
    assert "Windows 离线验证" in page
    assert SHA not in page
    assert digest("worker") not in page


@pytest.mark.parametrize(
    "bad",
    [
        b"\xef\xbb\xbf" + WINDOW,
        b"\xff",
        WINDOW + b" " * 838,
        WINDOW + WINDOW,
        WINDOW.replace(b'{"v":', b'{"v":1,"v":'),
        b"[]",
        b"null",
        *[
            json.dumps({**json.loads(WINDOW), **delta}).encode()
            for delta in (
                {"v": True},
                {"v": 1.0},
                {"v": 2},
                {"task": "HS-1"},
                {"task": "HS-01-abc"},
                {"task": "HS-12-X-Y-Z-W"},
                {"task": "HS-１２"},
                {"task": "HS-12\n"},
                {"stage": "ci"},
                {"result": "ok"},
                {"evidence_sha256": "A" * 64},
                {"observed_at": True},
                {"observed_at": 0},
                {"observed_at": 1798771201},
                {"reason": "protected"},
                {"reason": "private-body"},
                {"result": "failed"},
                {"body": "private-body"},
                {"reason": None},
            )
        ],
    ],
)
def test_reject_malformed(bad: bytes) -> None:
    with pytest.raises(Blocked):
        windows(bad, 1798771200)


def accept(repo: Path, task: str, revision: int, who: str = "worker") -> int:
    return send(repo, who, {"op": "accept", "task": task, "revision": revision, "source": SHA})


def test_dispatch_and_stale_owner(repo: Path) -> None:
    enable(repo)
    parent = accept(repo, "APP-01", assign(repo))
    child = assign(repo, "APP-02", "APP-01")
    report = {
        "op": "report",
        "task": "APP-02",
        "revision": child,
        "stage": "ci",
        "result": "passed",
        "reason": "none",
        "until": "none",
        "source": SHA,
    }
    send(repo, "lead", report, 2)
    send(repo, "worker", report, 2)
    report["revision"] = accept(repo, "APP-02", child)
    receipt = send(repo, "worker", report)
    review = {
        "op": "review",
        "task": "APP-02",
        "revision": receipt,
        "stage": "ci",
        "result": "passed",
        "source": SHA,
    }
    send(repo, "lead", review, 2)
    send(repo, "worker", {**report, "source": "b" * 64}, 2)
    receipt1 = send(repo, "worker", {**report, "task": "APP-01", "revision": parent})
    send(repo, "lead", {**review, "task": "APP-01", "revision": receipt1})
    send(repo, "worker", review, 2)
    approved = send(repo, "lead", review)
    assert list(show(repo)["orders"]["APP-02"]["stages"]) == ["ci"]
    new = send(
        repo,
        "lead",
        {
            "op": "rebind",
            "task": "APP-02",
            "revision": approved,
            "owner": digest("new"),
            "source": SHA,
        },
    )
    waiting = {
        **report,
        "revision": new,
        "stage": "real",
        "result": "pending",
        "reason": "missing_sample",
        "until": "sample",
    }
    send(repo, "worker", waiting, 2)
    send(repo, "new", waiting, 2)
    assert "accepted" not in show(repo)["orders"]["APP-02"]
    waiting["revision"] = accept(repo, "APP-02", new, "new")
    sample = send(repo, "new", waiting)
    send(repo, "lead", {**review, "stage": "real", "revision": sample}, 2)
    assert show(repo)["orders"]["APP-02"]["report"]["until"] == "sample"
    assert cli(repo, "reader", "queue") == ""


def test_authority_and_recoverable_notices(repo: Path) -> None:
    enable(repo)
    assign(repo)
    auth = {
        "op": "authority",
        "task": "APP-01",
        "scope": SHA,
        "stage": "production",
        "revision": "b" * 40,
        "status": "recorded",
        "expires": 4102444800,
        "source": SHA,
    }
    for delta in (
        {"scope": "b" * 64},
        {"expires": 1},
        {"stage": "all"},
        {"source": "private-body"},
    ):
        send(repo, "lead", {**auth, **delta}, 2)
    send(repo, "worker", auth, 2)
    grant = send(repo, "lead", auth)
    send(repo, "lead", {"op": "withdraw", "ref": grant, "status": "revoked", "source": SHA})
    assert show(repo)["authority"][str(grant)]["status"] == "revoked"
    assert not cli(repo, "reader", "history")
    risk = {"op": "risk", "task": "APP-01", "source": SHA}
    with ThreadPoolExecutor(max_workers=2) as pool:
        a, b = pool.map(lambda actor: send(repo, actor, risk), ["worker", "lead"])
    assert a == b
    send(repo, "worker", {**risk, "op": "decision"})
    assert len(show(repo)["notices"]) == 2
    action = {"op": "outcome", "ref": a, "revision": a, "state": "failed", "proof": SHA}
    send(repo, "worker", action, 2)
    failed = send(repo, "intake", action)
    assert send(repo, "intake", action) == failed
    assert show(repo)["notices"][str(a)]["state"] == "failed"
    send(repo, "intake", {**action, "state": "acknowledged"}, 2)
    send(repo, "intake", {**action, "state": "acknowledged", "revision": failed})
    assert show(repo)["notices"][str(a)]["state"] == "acknowledged"
    assert not cli(repo, "reader", "queue")


def test_summary_exclusive_and_receipts(repo: Path) -> None:
    (repo / PROGRESS).parent.mkdir(parents=True)
    edit(repo, PROGRESS, "version: 1")
    before = git(repo, "rev-parse", "HEAD:" + PROGRESS)
    enable(repo)
    bind = {
        "op": "bind",
        "role": "summary",
        "owner": digest("PROGRESS-01"),
        "revision": 0,
        "source": SHA,
    }
    send(repo, "other", bind, 2)
    send(repo, "lead", bind)
    send(repo, "lead", {**bind, "role": "lead"}, 2)
    cli(repo, "other", "start", "A", "--goal", "汇总", "--write", "docs", code=2)
    for name in ("APP-B", "PROGRESS-01"):
        accept(repo, name, assign(repo, name, actor=name), name)
    other = claim(repo, "APP-B", "feature")
    cli(other, "APP-B", "extend", "--write", PROGRESS, code=2)
    writer = claim(repo, "PROGRESS-01", PROGRESS)
    send(repo, "lead", {**bind, "revision": 1, "owner": digest("next")}, 2)
    cli(
        repo,
        "other",
        "recover",
        "PROGRESS-01",
        "--confirm-stopped",
        tasks(repo)["PROGRESS-01"]["generation"],
        code=2,
    )
    assert tasks(repo)["PROGRESS-01"]["owner"] == "PROGRESS-01"
    number = accept(repo, "APP-01", assign(repo))
    report = {
        "op": "report",
        "task": "APP-01",
        "revision": number,
        "stage": "merge",
        "result": "pending",
        "reason": "protected",
        "until": "idle",
        "source": SHA,
    }
    first = send(repo, "worker", report)
    batch = show(repo)["batch"]
    edit(writer, PROGRESS, "version: 2")

    def prepare() -> dict:
        return {
            "op": "freeze",
            "revision": 0,
            "task": "PROGRESS-01",
            "batch": batch,
            "head": git(writer, "rev-parse", "HEAD"),
            "before": before,
            "after": git(writer, "rev-parse", "HEAD:" + PROGRESS),
        }

    send(repo, "PROGRESS-01", prepare(), 2)
    cli(writer, "PROGRESS-01", "submit", code=2)
    edit(writer, PROGRESS, "version: 2\n# COORD-P3 " + batch + "\n")
    freeze = prepare()
    send(repo, "worker", freeze, 2)
    send(repo, "PROGRESS-01", {**freeze, "revision": 1}, 2)
    send(repo, "PROGRESS-01", {**freeze, "batch": "c" * 64}, 2)
    frozen = send(repo, "PROGRESS-01", freeze)
    later = send(repo, "worker", {**report, "revision": first, "source": "b" * 64})
    assert show(repo)["frozen"]["ids"] == [first]
    cli(writer, "PROGRESS-01", "submit")
    send(repo, "PROGRESS-01", {"op": "cancel", "ref": frozen, "source": SHA}, 2)
    validate(writer, "PROGRESS-01", "regress")
    cli(writer, "PROGRESS-01", "integrate", "--confirm", "1")
    summary = {
        "op": "summary",
        "ref": frozen,
        "delivery": 1,
        "merged": git(repo, "rev-parse", "HEAD"),
    }
    send(repo, "worker", summary, 2)
    for change in ({"ref": later}, {"delivery": 2}, {"merged": "c" * 40}, {"through": later}):
        send(repo, "PROGRESS-01", {**summary, **change}, 2)
    receipt = send(repo, "PROGRESS-01", summary)
    send(repo, "PROGRESS-01", summary, 2)
    assert list(show(repo)["pending"]) == [str(later)]
    assert show(repo)["summary"]["id"] == receipt
    assert show(repo)["summary"]["ids"] == [first]
    send(repo, "PROGRESS-01", {**freeze, "revision": receipt, "batch": show(repo)["batch"]}, 2)


def test_rebinding_and_failure_atomicity(repo: Path) -> None:
    enable(repo)
    bind = {
        "op": "bind",
        "role": "lead",
        "owner": digest("replacement"),
        "source": SHA,
        "revision": 0,
    }
    file = repo / ".finintel-coord/state.sqlite3"
    with sqlite3.connect(file) as db:
        db.execute(
            "CREATE TRIGGER deny_log BEFORE INSERT ON p3_log BEGIN "
            "SELECT RAISE(ABORT,'fixture'); END"
        )
    send(repo, "lead", bind, 2)
    assert show(repo)["roles"]["lead"] == digest("lead")
    with sqlite3.connect(file) as db:
        db.execute("DROP TRIGGER deny_log")
    send(repo, "lead", bind)
    send(repo, "lead", {**bind, "revision": 1, "role": "intake"}, 2)
    send(repo, "replacement", {**bind, "revision": 1, "role": "intake", "owner": digest("intake2")})
    assert show(repo)["roles"]["revision"] == 2


def test_invalid_payload_never_enters_log(repo: Path) -> None:
    enable(repo)
    assign(repo, "HS-03")
    bad = json.loads(WINDOW)
    bad["body"] = "private-body"
    send(repo, "lead", json.dumps(bad).encode(), 2)
    send(repo, "lead", {"op": "windows", **json.loads(WINDOW)}, 2)
    send(repo, "lead", {"op": "risk", "task": "HS-03", "source": "private-body"}, 2)
    assert b"private-body" not in (repo / ".finintel-coord/state.sqlite3").read_bytes()
    assert not show(repo)["external"]


def test_board_and_distinct_acceptance(repo: Path) -> None:
    enable(repo)
    order = assign(repo)
    page = Path(cli(repo, "reader", "board").strip())
    assert "待接单" in page.read_text()
    accepted = accept(repo, "APP-01", order)
    report = {
        "op": "report",
        "task": "APP-01",
        "revision": accepted,
        "stage": "real",
        "result": "pending",
        "reason": "missing_sample",
        "until": "sample",
        "source": SHA,
    }
    receipt = send(repo, "worker", report)
    assert send(repo, "worker", report) == receipt
    item = {
        "op": "review",
        "task": "APP-01",
        "revision": receipt,
        "stage": "real",
        "result": "pending",
        "source": SHA,
    }
    verdict = send(repo, "lead", item)
    assert send(repo, "lead", item) == verdict
    assert len(show(repo)["notices"]) == 1
    cli(repo, "reader", "board")
    html = page.read_text()
    for label in ("已接单", "真实验收 待验", "待自然样本", "阶段交付", "待发送", "待汇总 2 条"):
        assert label in html
    assert "已合入" not in html


def test_remote_binding_and_offline(repo: Path) -> None:
    enable(repo)
    hold = {
        "op": "hold",
        "project": "ops",
        "task": "HS-03",
        "scope": SHA,
        "source": SHA,
        "depends": "",
    }
    waiting = send(repo, "lead", hold)
    send(repo, "lead", hold, 2)
    assert "待送达" in Path(cli(repo, "reader", "board").strip()).read_text()
    change = {
        "op": "rebind",
        "task": "HS-03",
        "revision": waiting,
        "source": SHA,
        "owner": digest("ops"),
    }
    for actor in ("lead", "worker", "legacy", "intake"):
        send(repo, "lead", {**change, "owner": digest(actor)}, 2)
    order = send(repo, "lead", change)
    req = {"op": "accept", "task": "HS-03", "revision": order, "source": SHA}
    _, flags = relay(repo, "ops", req)
    for who, arguments, data in (
        ("ops", [], req),
        ("bridge", [], req),
        ("worker", flags, req),
        ("bridge", flags, {**req, "source": "b" * 64}),
    ):
        result = subprocess.run(
            [sys.executable, "-B", SCRIPT, "p3", "record", *arguments],
            check=False,
            input=json.dumps(data).encode(),
            cwd=repo,
            env={**os.environ, "CODEX_THREAD_ID": who},
            capture_output=True,
        )
        assert result.returncode == 2
    send(repo, "ops", req)
    send(repo, "ops", req, 2)
    assert len(show(repo)["history"]) == 4
    cli(repo, "ops", "start", "HS-03", "--goal", "拒绝", "--write", "feature", code=2)


def test_native_start_guard(repo: Path) -> None:
    enable(repo)
    order = assign(repo)
    args = ("start", "APP-01", "--goal", "原生应用", "--write", "feature")
    cli(repo, "worker", *args, code=2)
    accept(repo, "APP-01", order)
    original = roster(repo)
    for key in ("confirmation", "endpoint", "role"):
        policy = roster(repo)
        policy["members"][digest("worker")][key] = digest("different")
        save(repo, policy)
        cli(repo, "worker", *args, code=2)
        save(repo, original)
    changed = roster(repo)
    changed["sites"]["home"] = digest("wrong-project")
    save(repo, changed)
    cli(repo, "worker", *args, code=2)
    save(repo, original)
    path = repo / ".finintel-coord/p3-trust.json"
    path.chmod(0o644)
    cli(repo, "worker", *args, code=2)
    path.chmod(0o600)
    for who in ("lead", "ops", "new", "legacy"):
        cli(repo, who, *args, code=2)
    cli(repo, "worker", *args)
    assert "沿用" in cli(repo, "worker", *args)
    assert list(tasks(repo)) == ["APP-01"]
    switch(repo, "rollback", 2)
    tree = Path(tasks(repo)["APP-01"]["tree"])
    cli(tree, "worker", "release")
    cli(repo, "worker", *args, code=2)


def test_unsettled_delivery(repo: Path) -> None:
    enable(repo)
    switch(repo, "rollback")
    sha = git(repo, "rev-parse", "HEAD")
    with sqlite3.connect(repo / ".finintel-coord/state.sqlite3") as db:
        db.execute(
            "INSERT INTO deliveries(task,branch,state,head,base,merged,released_by,recycled) "
            "VALUES('APP-01','fixture','queued',?,?,?,'user',1)",
            (sha, sha, sha),
        )
        db.commit()
        switch(repo, "upgrade", 2)
        db.execute("UPDATE deliveries SET state='merged'")
        for step in ("cleanup", "push-pending", "push-deferred", "push-confirmed"):
            db.execute(
                "INSERT INTO events(branch,actor,action,detail) VALUES('fixture','user',?,?)",
                (step, sha + " " + sha),
            )
            db.commit()
            switch(repo, "upgrade", 0 if step == "push-confirmed" else 2)
    assert show(repo)["roles"]["lead"] == digest("lead")


def test_windows_first_receipt_survives_rebind_and_reload(repo: Path) -> None:
    enable(repo)
    assign(repo, "HS-03")
    first = send(repo, "lead", WINDOW)
    original = show(repo)["external"]
    send(
        repo,
        "lead",
        {
            "op": "bind",
            "role": "lead",
            "owner": digest("replacement"),
            "revision": 0,
            "source": SHA,
        },
    )
    send(repo, "lead", WINDOW, 2)
    send(repo, "worker", WINDOW, 2)
    reordered = json.dumps(dict(reversed(json.loads(WINDOW).items())), indent=2).encode()
    assert send(repo, "replacement", reordered) == first
    for op in ("rollback", "upgrade"):
        actor, flags = relay(
            repo, "replacement", {"op": op, "head": git(repo, "rev-parse", "HEAD")}
        )
        cli(repo, actor, "p3", op, "--confirm", op, *flags)
    assert send(repo, "replacement", WINDOW) == first
    state = show(repo)
    assert state["external"] == original
    assert original[0]["sender"]["actor"] == digest("lead")
    assert state["roles"]["lead"] == digest("replacement")
    assert not state["orders"]["HS-03"]["stages"]
    assert not state["pending"]
    assert not state["notices"]


def test_windows_retry_requires_current_relay_and_assigned_task(repo: Path) -> None:
    enable(repo)
    assign(repo, "HS-03")
    first = send(repo, "lead", WINDOW)
    actor, flags = relay(repo, "lead", {"op": "windows", **json.loads(WINDOW)})
    policy = roster(repo)
    del policy["relay"][flags[-1]]
    save(repo, policy)
    result = subprocess.run(
        [sys.executable, "-B", SCRIPT, "p3", "windows", *flags],
        cwd=repo,
        env={**os.environ, "CODEX_THREAD_ID": actor},
        input=WINDOW,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2
    hold = {
        "op": "hold",
        "task": "HS-04",
        "project": "ops",
        "scope": SHA,
        "source": SHA,
        "depends": "",
    }
    send(repo, "lead", hold)
    send(repo, "lead", WINDOW.replace(b"HS-03", b"HS-04"), 2)
    send(repo, "lead", WINDOW.replace(b'"v":1', b'"v":true'), 2)
    assert [r["id"] for r in show(repo)["external"]] == [first]


def test_windows_full_receipt_identity_and_withdrawal(repo: Path) -> None:
    enable(repo)
    for task in ("HS-03", "HS-04"):
        assign(repo, task)
    original = send(repo, "lead", WINDOW)
    grant = send(
        repo,
        "lead",
        {
            "op": "authority",
            "task": "HS-03",
            "scope": SHA,
            "stage": "validation",
            "revision": "b" * 40,
            "status": "recorded",
            "expires": 4102444800,
            "source": SHA,
        },
    )
    send(repo, "lead", {"op": "withdraw", "ref": grant, "status": "revoked", "source": SHA})
    assert send(repo, "lead", WINDOW) == original
    variants = [
        {"task": "HS-04"},
        {"stage": "real"},
        {"evidence_sha256": "b" * 64},
        {"observed_at": 1798771199},
        {"result": "pending", "reason": "protected"},
        {"result": "blocked", "reason": "protected"},
        {"result": "blocked", "reason": "unavailable"},
    ]
    ids = [original]
    for delta in variants:
        raw = json.dumps({**json.loads(WINDOW), **delta}).encode()
        ids.append(send(repo, "lead", raw))
    state = show(repo)
    assert len(set(ids)) == len(ids)
    assert [item["id"] for item in state["external"]] == ids
    assert state["authority"][str(grant)]["status"] == "revoked"
    assert all(not order["stages"] for order in state["orders"].values())


def windows_pending(repo: Path, payload: bytes, actor: str = "lead") -> None:
    who, flags = relay(repo, actor, {"op": "windows", **json.loads(payload)})
    result = subprocess.run(
        [sys.executable, "-B", SCRIPT, "p3", "windows", *flags],
        cwd=repo,
        env={**os.environ, "CODEX_THREAD_ID": who},
        input=payload,
        capture_output=True,
        check=False,
        timeout=10,
    )
    assert result.returncode == 2
    assert "待核" in result.stderr.decode()


def test_windows_ambiguous_ops_generations(repo: Path) -> None:
    enable(repo)
    policy = roster(repo)
    policy["members"][digest("opsB")] = {
        **policy["members"][digest("ops")],
        "confirmation": digest("okB"),
    }
    save(repo, policy)
    rev = assign(repo, "HS-03")
    assign(repo, "HS-04")
    send(repo, "lead", WINDOW)
    before = show(repo)["external"]
    late = WINDOW.replace(b"1798771200", b"1798771199")
    for owner in ("opsB", "ops"):
        rev = send(
            repo,
            "lead",
            {
                "op": "rebind",
                "task": "HS-03",
                "owner": digest(owner),
                "revision": rev,
                "source": SHA,
            },
        )
        state = show(repo)
        windows_pending(repo, WINDOW)
        windows_pending(repo, late)
        assert show(repo) == state
    switch(repo, "rollback")
    switch(repo, "upgrade")
    windows_pending(repo, WINDOW)
    send(
        repo,
        "lead",
        {
            "op": "bind",
            "role": "lead",
            "owner": digest("replacement"),
            "revision": 0,
            "source": SHA,
        },
    )
    windows_pending(repo, WINDOW, "replacement")
    windows_pending(repo, late, "replacement")
    assert show(repo)["external"] == before
    other = WINDOW.replace(b"HS-03", b"HS-04")
    send(repo, "replacement", other)
    assert len(show(repo)["external"]) == 2


def test_windows_single_generation_and_changed_confirmation(repo: Path) -> None:
    enable(repo)
    hold = send(
        repo,
        "lead",
        {
            "op": "hold",
            "project": "ops",
            "task": "HS-03",
            "scope": SHA,
            "source": SHA,
            "depends": "",
        },
    )
    rev = send(
        repo,
        "lead",
        {
            "op": "rebind",
            "task": "HS-03",
            "revision": hold,
            "owner": digest("ops"),
            "source": SHA,
        },
    )
    first = send(repo, "lead", WINDOW)
    accept(repo, "HS-03", rev, "ops")
    send(
        repo,
        "lead",
        {
            "op": "bind",
            "role": "lead",
            "owner": digest("replacement"),
            "revision": 0,
            "source": SHA,
        },
    )
    assert send(repo, "replacement", WINDOW) == first
    extra = json.dumps({**json.loads(WINDOW), "owner": digest("ops"), "revision": rev}).encode()
    send(repo, "replacement", extra, 2)
    policy = roster(repo)
    policy["members"][digest("ops")]["confirmation"] = digest("changed")
    save(repo, policy)
    windows_pending(repo, WINDOW, "replacement")
    assert [r["id"] for r in show(repo)["external"]] == [first]


def test_windows_legacy_receipt_before_first_assignment(repo: Path) -> None:
    enable(repo)
    hold = send(
        repo,
        "lead",
        {
            "op": "hold",
            "project": "ops",
            "task": "HS-03",
            "scope": SHA,
            "source": SHA,
            "depends": "",
        },
    )
    policy = roster(repo)
    body = {
        "op": "windows",
        **json.loads(WINDOW),
        "sender": binding(policy, digest("lead"), "lead"),
    }
    with sqlite3.connect(repo / ".finintel-coord/state.sqlite3") as db:
        db.execute(
            "INSERT INTO p3_log(actor,body,created) VALUES(?,?,?)",
            (digest("lead"), json.dumps(body, sort_keys=True, separators=(",", ":")), 1798771200),
        )
    send(
        repo,
        "lead",
        {
            "op": "rebind",
            "task": "HS-03",
            "revision": hold,
            "owner": digest("ops"),
            "source": SHA,
        },
    )
    state = show(repo)
    windows_pending(repo, WINDOW)
    assert show(repo) == state
