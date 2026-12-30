"""临时主线与内存中的 TEST 实例。禁止调用 Docker、外部 Git 或真实服务。"""

import json
from dataclasses import replace
from pathlib import Path

import coord_test as target
import pytest
from test_coord import repo as repo_fixture
from test_coord_ci import home as ci_fixture

repo = repo_fixture
home = ci_fixture


@pytest.fixture
def rig(repo, home, monkeypatch):
    monkeypatch.chdir(repo)
    (repo / ".git/info/exclude").write_text("/.finintel-coord/\n")
    monkeypatch.setenv("CODEX_THREAD_ID", "owner")
    dbrepo = target.coord.Registry()
    head = target.delivery.clean(repo)
    root = home.parent / "finintel-test"
    root.mkdir()
    (root / "deploy.lock").touch(mode=0o600)
    monkeypatch.setattr(target, "ROOT", root)
    monkeypatch.setattr(target.fake, "docker", lambda *args: pytest.fail("禁止调用 Docker"))
    with dbrepo.transaction() as db:
        db.execute(
            "INSERT INTO deliveries(id,task,branch,state,merged,released_by,recycled) "
            "VALUES(1,'CI2','task/a','merged',?,'owner',1)",
            (head,),
        )
        row = db.execute("SELECT * FROM deliveries").fetchone()
        target.delivery.event(db, row, "owner", "push-confirmed", "0" * 40 + " " + head)
    old = root / target.LEGACY
    old.mkdir()
    images = dict(target.fake.IMAGES)
    instances = {
        s: target.Instance(
            s,
            s,
            str(old),
            "start",
            0,
            (),
            "exited:0:" if s in ("recover", "migrate") else "running:0:healthy",
        )
        for s in target.APPS + target.FIXED
    }
    monkeypatch.setattr(target.fake, "candidate", lambda *_: images)
    monkeypatch.setattr(target, "files", lambda rev, **kw: root / rev)
    monkeypatch.setattr(target, "baseline", lambda *_: target.LEGACY)
    monkeypatch.setattr(target, "guard", lambda *_: None)
    monkeypatch.setattr(target.workers, "running", lambda *_: "worker")
    monkeypatch.setattr(target, "business", lambda *_: None)
    monkeypatch.setattr(target, "inventory", lambda: instances.copy())
    actions = []

    def update(before, s, folder, image):
        assert instances == before
        assert s in target.APPS
        actions.append(s)
        instances[s] = replace(before[s], image=image, folder=str(folder))
        return instances.copy()

    monkeypatch.setattr(target, "switch", update)
    return dbrepo, head, instances, actions


def events(store):
    return [
        json.loads(x)["state"]
        for x in (store.directory / "test-events.jsonl").read_text().splitlines()
    ]


def test_pinned_then_follow_latest(rig, monkeypatch):
    store, head, instances, actions = rig
    marker = store.directory / "test-pin"
    target.fake.pin(marker, target.LEGACY, "user", "test-pin")
    target.follow(store, head)
    assert events(store) == ["pinned"]
    assert not actions
    monkeypatch.setattr(target, "run", lambda rev: target.follow(store, rev))
    with pytest.raises(target.Blocked):
        target.fake.stage(store, "other", "test-unpin", target.LEGACY)
    target.fake.stage(store, "user", "test-unpin", target.LEGACY)
    assert events(store) == ["pinned", "pending", "ready"]
    assert actions == list(target.APPS)
    assert all(instances[s].image == s for s in target.FIXED)
    assert not marker.exists()


@pytest.mark.parametrize("case", ["ci", "push", "busy", "stale", "pending", "dirty"])
def test_blocked_before_switch(rig, case, monkeypatch):
    store, head, _, actions = rig
    if case == "ci":
        monkeypatch.setattr(target.ci, "last_ci", lambda: (head, False))
    if case == "push":
        with store.transaction() as db:
            db.execute("UPDATE events SET action='push-deferred'")
    if case == "pending":
        with store.transaction() as db:
            db.execute("INSERT INTO deployments(delivery,state) VALUES(1,'pending')")
    if case == "dirty":
        (store.main / "feature").write_text("changed")
    if case == "stale":
        head = "a" * 40
    if case == "busy":
        with target.fake.exclusive(target.ROOT), pytest.raises(target.Blocked):
            target.follow(store, head)
    else:
        with pytest.raises(target.Blocked):
            target.follow(store, head)
    assert not actions


@pytest.mark.parametrize("case", ["failed", "changed", "smoke", "recovery"])
def test_rollback_evidence(rig, case, monkeypatch):
    store, head, instances, actions = rig
    original = instances.copy()
    update = target.switch

    def fault(before, s, folder, image):
        if folder.name == head and s == "scheduler" and case != "smoke":
            if case == "changed":
                instances["db"] = replace(before["db"], cid="outside")
            raise target.Blocked("模拟更新失败")
        if folder.name != head and case == "recovery":
            raise target.Blocked("模拟恢复失败")
        return update(before, s, folder, image)

    def smoke(*_):
        if case == "smoke" and Path(instances["web"].folder).name == head:
            raise target.Blocked("模拟业务失败")

    monkeypatch.setattr(target, "business", smoke)
    monkeypatch.setattr(target, "switch", fault)
    with pytest.raises(target.Blocked):
        target.follow(store, head)
    with store.connect("ro") as db:
        status = db.execute("SELECT state FROM deployments").fetchone()[0]
    if case in ("changed", "recovery"):
        assert events(store) == ["pending", "unknown"]
        assert status == "pending"
    else:
        assert instances == original
        assert events(store) == ["pending", "restored"]
        assert status == "aborted"
        assert actions[-1] == "api"


def test_equivalent_images_keep_workers(rig):
    store, head, instances, actions = rig
    for service in target.APPS:
        instances[service] = replace(
            instances[service], image=target.fake.IMAGES[target.kind(service)]
        )
    target.follow(store, head)
    assert actions == ["web"]


def test_compose_scope(tmp_path, monkeypatch):
    image = target.fake.IMAGES["web"]
    monkeypatch.setattr(target.fake, "docker", lambda *args: image)
    monkeypatch.setattr(target.subprocess, "run", lambda *args, **kw: None)
    monkeypatch.setenv("COMPOSE_REMOVE_ORPHANS", "true")
    env, cmd = target.compose(tmp_path, "web", image)
    assert "COMPOSE_REMOVE_ORPHANS" not in env
    assert cmd[cmd.index("-p") + 1] == "finintel-test"
    assert cmd[-1] == "web"
    assert "--no-deps" in cmd
    assert "--no-build" in cmd
    assert cmd[cmd.index("--pull") + 1] == "never"


@pytest.mark.parametrize("fault", ["none", "volume", "network", "pin"])
def test_inventory_read_only(tmp_path, monkeypatch, fault):
    monkeypatch.setattr(target, "ROOT", tmp_path)
    instances = target.APPS + target.FIXED

    def docker(*args):
        if args[0] == "ps":
            return " ".join(instances)
        if args[0] == "port":
            return "127.0.0.1:18080"
        if args[0] == "network":
            return "false" if fault == "network" else "true"
        assert args[0] == "inspect"
        assert 'if eq .State.Status "running"' in args[2]
        rows = []
        for name in instances:
            health = "exited:0:" if name in ("recover", "migrate") else "running:0:healthy"
            mounts = []
            if name in ("api", "collector", "db"):
                vol = "finintel-test_" + ("pgdata" if name == "db" else "auth_socket")
                mounts = [
                    dict(
                        Type="volume",
                        Name=vol if fault != "volume" else "other",
                        Source="/v/" + vol + "/_data",
                        RW=name != "api",
                        Destination="/run/finintel-auth"
                        if name != "db"
                        else "/var/lib/postgresql/data",
                    )
                ]
            if fault == "pin" and name == "api":
                health = "running:0:unhealthy"
            rows.append(
                f"{name} sha256:{'b' * 64} {name} /tmp start 0 {health} {json.dumps(mounts)}"
            )
        return "\n".join(rows)

    monkeypatch.setattr(target.fake, "docker", docker)
    if fault == "none":
        target.healthy(target.inventory())
    else:
        with pytest.raises(target.Blocked):
            target.healthy(target.inventory())
