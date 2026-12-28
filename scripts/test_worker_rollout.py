"""M1-14 只用临时快照、模拟子进程、内存 SQL，不访问真实服务。"""

from __future__ import annotations

import hashlib
import json
import re
import sqlite3
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import worker_backlog
import worker_rollout as roll
from check_live_recovery import PROJECT
from runtime_baseline import SERVICES

IMAGE = "sha256:" + "e" * 64
OLD = "d" * 64
NEW = "f" * 64
SERVICE = "batch-worker-1"


class Simulation:
    def __init__(self, root: Path) -> None:
        self.root = root
        self.old = root / "old"
        self.new = root / "new"
        for src in (self.old, self.new):
            folder = src / "finintel/entrypoints"
            folder.mkdir(parents=True)
            (folder / "worker_control.py").write_text("# 模拟控制入口")
            (folder / "worker.py").write_text(f"# {src.name}")
        self.pending = root / "data/worker-rollout/pending"
        self.service = SERVICE
        self.fault = ""
        self.commands: list[tuple[str, ...]] = []
        self.checked = 0
        self.changed = False
        self.state = "running"
        self.owner: str | None = None
        self.old_worker = "worker-" + "1" * 32
        self.new_worker = "worker-" + "2" * 32
        self.worker = self.old_worker
        self.old_config, self.new_config = OLD, NEW
        self.new_id = "9" * 64
        self.verify_code = 0
        self.counts = "0|0|0"
        self.ids = {name: f"{i:064x}" for i, name in enumerate(sorted(SERVICES), 1)}
        self.before = self.ids.copy()
        self.db_target = hashlib.sha256(f"{PROJECT}/{self.ids['db'][:12]}".encode()).hexdigest()

    @property
    def args(self) -> list[str]:
        return [
            "--service",
            self.service,
            "--compose-file",
            "stack.yaml",
            "--env-file",
            "persist.env",
            "--candidate-src",
            str(self.new),
            "--timeout",
            "12",
        ]

    def preflight(self, capsys: pytest.CaptureFixture[str]) -> list[str]:
        assert roll.main(self.args) == 0
        plan = json.loads(capsys.readouterr().out)
        assert plan["target"] == self.before[self.service]
        assert plan["collector"] == self.before["collector"]
        assert plan["rollback_sha256"] != plan["candidate_sha256"]
        assert not self.pending.exists()
        assert not self.actions
        return [*self.args, "--execute", "--expect-plan", plan["plan"]]

    @property
    def actions(self) -> list[str]:
        return [
            word
            for command in self.commands
            for word in command
            if word in {"up", "drain", "resume", "snapshot", "verify"}
        ]

    def call(self, args: tuple[str, ...], **kw: Any) -> subprocess.CompletedProcess[str]:
        args = tuple(args)
        self.commands.append(args)
        if "env" in kw:
            assert kw["env"]["COMPOSE_REMOVE_ORPHANS"] == "false"
        code, out = self.respond(args, kw.get("input", ""))
        return subprocess.CompletedProcess(args, code, out, "不应泄露的子进程错误")

    def respond(self, cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        if cmd[0] == "git":
            if "--git-common-dir" in cmd:
                return 0, str(self.root / ".git")
            if "branch" in cmd:
                return 0, "master"
            return 0, "dirty" if self.fault == "dirty" and "hash-object" in cmd else OLD
        if cmd[0] == sys.executable:
            assert cmd[1] == "-B"
            if cmd[2] == str(self.root / "scripts/check_live_recovery.py"):
                assert cmd[3:] == ("--service", self.service)
                self.checked += 1
                return (3 if self.fault == "gate" and self.owner else 0), "保护全部账号"
            assert cmd[2] == str(self.root / "scripts/worker_backlog.py")
            assert cmd[5] == str(self.pending / "baseline.json")
            if cmd[3:5] == ("snapshot", "--output"):
                sample = worker_backlog.Snapshot(self.db_target, 1_800_000_000_000_000, 0, 0, [])
                if self.fault != "missing_baseline":
                    worker_backlog.save(Path(cmd[5]), sample)
                return 0, json.dumps(worker_backlog.report(sample))
            assert cmd[3:5] == ("verify", "--baseline")
            if not self.changed:
                assert self.state == "running"
                if self.fault == "charge_during_verify":
                    self.counts = "0|0|1"
                if self.fault == "worker_during_verify":
                    self.worker = "worker-restarted"
            if self.fault == "bad_verify":
                return self.verify_code, "bad"
            return self.verify_code, json.dumps(
                dict(
                    version=1,
                    status="catching_up" if self.verify_code == 2 else "complete",
                    exit_code=self.verify_code,
                    scope="created_tasks_only",
                    alerts=["missing_tasks"] if self.fault == "alerts" else [],
                    old=dict(
                        total=1 if self.fault == "wrong_total" else 0,
                        success=0,
                        missing=0,
                        unfinished=0,
                        reconciliation_required=0,
                    ),
                    new=dict(reconciliation_required=1 if self.fault == "unsettled" else 0),
                    baseline_unattributed_reservations=0,
                    unattributed_reservations=0,
                )
            )

        assert cmd[0] == "docker"
        if cmd[1] == "context":
            return 0, "unix:///fake"
        if cmd[1] == "ps":
            if "--no-trunc" in cmd:
                rows = [f"{cid} {name}" for name, cid in self.ids.items()]
                if self.fault == "duplicate":
                    rows.append(rows[-1])
                return 0, "\n".join(rows)
            return 0, "\n".join(f"{cid[:12]} {name}" for name, cid in self.ids.items())
        if cmd[1] == "inspect":
            requested = cmd[cmd.index(roll.FORMAT) + 1 :]
            if any(cid not in self.ids.values() for cid in requested):
                return 1, "旧实例已消失"
            return 0, "\n".join(
                self.inspect(name) for name, cid in self.ids.items() if cid in requested
            )
        if cmd[1] == "image":
            return 0, IMAGE if self.fault != "image" else OLD
        if cmd[1] == "compose":
            return self.compose(cmd, stdin)
        assert cmd[1] == "exec"
        if cmd[2] == "-i":
            assert cmd[3] == self.ids["db"]
            assert cmd[4] == "psql"
            assert f"worker={self.old_worker}" in cmd
            assert stdin == roll.CHECK
            assert "BEGIN READ ONLY" in stdin
            if self.changed or (self.pending / "decision.json").is_file():
                assert self.state == "running"
                if self.fault == "late_charge":
                    return 0, "0|0|1"
            else:
                assert self.state == "drained"
            return 0, self.counts
        assert cmd[2] == self.ids[self.service]
        if cmd[3] == "sha256sum":
            if self.changed and self.fault == "container_source":
                return 0, "wrong"
            rows = []
            for path in cmd[4:]:
                src = self.new if self.changed else self.old
                digest = hashlib.sha256(
                    (src / Path(path).relative_to("/app/src")).read_bytes()
                ).hexdigest()
                rows.append(f"{digest}  {path}")
            return 0, "\n".join(rows)
        assert cmd[3:6] == ("python", "-m", "finintel.entrypoints.worker_control")
        return self.control(cmd)

    def inspect(self, name: str) -> str:
        config = OLD
        restarts = 0
        health = "running/healthy"
        started = "start1"
        mounts = []
        if name == self.service:
            config = self.new_config if self.changed else self.old_config
            path = self.new if self.changed else self.old
            mounts = [
                {
                    "Source": str(path),
                    "Destination": "/app/src",
                    "RW": self.fault == "rw",
                    "Type": "bind",
                }
            ]
            if self.fault == "restart" and self.owner:
                started = "start2"
            if self.changed and self.fault == "unhealthy":
                health = "running/unhealthy"
            if self.changed and self.fault == "old_config":
                config = OLD
            mounts.append(
                {
                    "Source": "/refs/db",
                    "Destination": "/run/secrets/db_app",
                    "RW": False,
                    "Type": "bind",
                }
            )
        if name == "collector":
            if self.fault == "collector_before" and self.owner:
                restarts = 1
            if self.fault == "collector_after" and self.changed:
                mounts = [{"Destination": "/new"}]
        link = (
            NEW if self.changed and self.fault == "network_after" and name == self.service else OLD
        )
        return (
            f"{self.ids[name]} {name} {started} {restarts} {health} "
            f"{IMAGE} {config} live-db={link}, {json.dumps(mounts)}"
        )

    def control(self, cmd: tuple[str, ...]) -> tuple[int, str]:
        action = cmd[6]
        if action == "status":
            if self.fault == "legacy":
                return 1, "旧版缺失"
            if self.fault == "invalid":
                return 0, '{"state":"running","worker_id":"test"}'
        elif action == "drain":
            assert self.state == "running"
            assert cmd[7] == "--owner"
            assert re.fullmatch("[0-9a-f]{32}", cmd[8])
            assert cmd[9:] == ("--timeout", "12")
            self.owner = cmd[8]
            self.state = "drained"
            if self.fault == "other_owner":
                self.owner = "0" * 32
            if self.fault == "other_worker":
                self.worker = "other"
            if self.fault == "drain_timeout":
                self.state = "draining"
                raise subprocess.TimeoutExpired(cmd, 12)
            if self.fault == "drain_incomplete":
                self.state = "draining"
                return 1, json.dumps(
                    dict(worker_id=self.worker, state=self.state, owner=self.owner)
                )
            if self.fault == "broken_drain":
                return 0, "{"
            if self.fault == "interrupt":
                raise KeyboardInterrupt
            if self.fault == "changed_files":
                (self.new / "finintel/entrypoints/worker.py").write_text("# 变化")
            if self.fault == "baseline_change":
                (self.pending / "baseline.json").write_text('{"frozen":false}')
        else:
            assert action == "resume"
            assert not self.changed
            assert self.worker == self.old_worker
            assert cmd[7:] == ("--owner", self.owner)
            if self.fault == "resume_error":
                return 1, "failed"
            self.state = "running"
            self.owner = None
            if self.fault == "lost_resume":
                return 1, "丢失回执"
        return 0, json.dumps(dict(worker_id=self.worker, state=self.state, owner=self.owner))

    def compose(self, cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        assert cmd[2:4] == ("-p", "finintel-demo")
        if "--format" in cmd:
            service = dict(
                image="image",
                networks={"db": None},
                secrets=[{"source": "database", "target": "db_app"}],
                command=["python", "-m", "finintel.entrypoints.worker"],
                volumes=[
                    dict(type="bind", source=str(self.old), target="/app/src", read_only=True)
                ],
                scale=2 if self.fault == "scale" else 1,
            )
            return 0, json.dumps(
                dict(
                    name=PROJECT,
                    services={self.service: service},
                    networks={
                        "db": {"name": "other" if self.fault == "wrong_network" else "live-db"}
                    },
                    secrets={
                        "database": {"file": "/other" if self.fault == "wrong_ref" else "/refs/db"}
                    },
                )
            )
        assert cmd[4:6] == ("-f", "-")
        assert cmd[-1] == self.service
        config = json.loads(stdin)
        assert config["networks"]["db"] == {"external": True, "name": "live-db"}
        path = config["services"][self.service]["volumes"][0]["source"]
        if "--hash" in cmd:
            return 0, self.service + " " + (
                self.old_config if path == str(self.old) else self.new_config
            )
        assert cmd[6:] == (
            "up",
            "-d",
            "--no-deps",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "95",
            self.service,
        )
        assert path == str(self.new)
        assert self.state == "drained"
        assert self.checked >= 4
        assert self.counts == "0|0|0"
        if self.fault == "up_error":
            return 1, "failed"
        self.changed = True
        self.worker = self.new_worker
        self.state = "running"
        self.owner = None
        self.ids[self.service] = self.new_id
        return (1 if self.fault == "lost_reply" else 0), ""


@pytest.fixture
def sim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Simulation:
    simulation = Simulation(tmp_path.resolve())
    monkeypatch.setattr(roll, "LOCK", tmp_path / "deploy.lock")
    monkeypatch.setattr(subprocess, "run", simulation.call)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    monkeypatch.setenv("COMPOSE_REMOVE_ORPHANS", "true")
    return simulation


@pytest.mark.parametrize("name", roll.WORKERS)
def test_single_target(sim: Simulation, capsys: pytest.CaptureFixture[str], name: str) -> None:
    sim.service = name
    args = sim.preflight(capsys)
    assert not roll.LOCK.exists()
    assert roll.main(args) == 0
    assert sim.actions == ["snapshot", "drain", "up", "verify"]
    assert not sim.pending.exists()
    assert sim.ids == {**sim.before, name: "9" * 64}
    assert json.loads(capsys.readouterr().out)["state"] == "verified"


@pytest.mark.parametrize(
    "extra",
    [
        ["--service", "collector"],
        ["--service", "worker", "--service", "worker"],
        ["--service", "api"],
        ["--service", "worker", "--exec"],
    ],
)
def test_invalid_scope(sim: Simulation, extra: list[str]) -> None:
    with pytest.raises(SystemExit):
        roll.main([*extra, *sim.args[2:]])
    assert not sim.commands


@pytest.mark.parametrize(
    "fault", ["dirty", "legacy", "invalid", "duplicate", "image", "scale", "rw"]
)
def test_deny_preflight(sim: Simulation, fault: str, capsys: pytest.CaptureFixture[str]) -> None:
    sim.fault = fault
    assert roll.main(sim.args) == 3
    assert not sim.actions
    err = capsys.readouterr().err
    assert "不应泄露" not in err
    if fault == "legacy":
        assert "旧版无控制能力" in err


def test_lock_and_stale_plan(sim: Simulation, capsys: pytest.CaptureFixture[str]) -> None:
    args = sim.preflight(capsys)
    with roll.locked():
        assert roll.main(args) == 3
    sim.ids["collector"] = "7" * 64
    assert roll.main(args) == 3
    assert not sim.actions


@pytest.mark.parametrize(
    "fault",
    [
        "gate",
        "drain_timeout",
        "broken_drain",
        "interrupt",
        "up_error",
        "collector_before",
        "changed_files",
        "baseline_change",
    ],
)
def test_failure_restores_owner(
    sim: Simulation, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    args = sim.preflight(capsys)
    sim.fault = fault
    assert roll.main(args) == 3
    assert sim.actions[-1] == "resume"
    assert ("up" in sim.actions) == (fault == "up_error")
    assert sim.state == "running"
    assert sim.pending.exists() == (fault == "up_error")


@pytest.mark.parametrize(
    "fault",
    [
        "restart",
        "other_worker",
        "other_owner",
        "unhealthy",
        "old_config",
        "network_after",
        "late_charge",
        "collector_after",
        "container_source",
        "lost_reply",
    ],
)
def test_never_resume_replacement(
    sim: Simulation, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    args = sim.preflight(capsys)
    sim.fault = fault
    assert roll.main(args) == 3
    assert "resume" not in sim.actions
    assert "verify" not in sim.actions
    assert ("up" in sim.actions) == sim.changed
    assert sim.pending.exists()
    assert roll.main(args) == 3
    assert sim.actions.count("drain") == 1


@pytest.mark.parametrize("counts", ["1|0|0", "0|1|0", "0|0|1", "0|0", ""])
def test_refuse_unfinished(
    sim: Simulation, capsys: pytest.CaptureFixture[str], counts: str
) -> None:
    args = sim.preflight(capsys)
    sim.counts = counts
    assert roll.main(args) == 3
    assert sim.actions == ["snapshot", "drain", "resume"]


@pytest.mark.parametrize("code", [2, 3])
def test_backlog_blocks_next_until_verified(
    sim: Simulation, capsys: pytest.CaptureFixture[str], code: int
) -> None:
    args = sim.preflight(capsys)
    sim.verify_code = code
    assert roll.main(args) == code
    assert sim.pending.exists()
    assert roll.main(["--service", "worker", *args[2:]]) == 3
    assert roll.main(["--service", "worker", "--verify"]) == 3
    sim.verify_code = 0
    assert roll.main(["--service", sim.service, "--verify"]) == 0
    assert sim.actions == ["snapshot", "drain", "up", "verify", "verify"]
    assert not sim.pending.exists()


def test_process_scoped_sql() -> None:
    db = sqlite3.connect(":memory:")
    try:
        db.executescript("""
        ATTACH ':memory:' AS finintel;
        CREATE TABLE finintel.tasks(id,state);
        CREATE TABLE finintel.task_attempts(id,task_id,worker_id,state);
        CREATE TABLE finintel.agent_runs(id,task_attempt_id);
        CREATE TABLE finintel.tool_calls(id,agent_run_id);
        CREATE TABLE finintel.usage_reservations(agent_run_id,tool_call_id,state);
        INSERT INTO finintel.tasks VALUES(1,'SUCCESS'),(2,'RUNNING');
        INSERT INTO finintel.task_attempts VALUES(1,1,'a','SUCCEEDED'),(2,2,'b','RUNNING');
        INSERT INTO finintel.agent_runs VALUES(1,1),(2,2);
        INSERT INTO finintel.tool_calls VALUES(10,1);
        INSERT INTO finintel.usage_reservations VALUES
          (1,NULL,'reserved'),(NULL,10,'submitted'),(1,NULL,'unknown'),
          (1,NULL,'settled'),(1,NULL,'released'),(2,NULL,'reserved');
        """)
        sql = roll.COUNTS.replace(":'worker'", ":worker")
        assert db.execute(sql, {"worker": "a"}).fetchone() == (0, 0, 3)
        assert db.execute(sql, {"worker": "b"}).fetchone() == (1, 0, 1)
        assert db.execute(sql, {"worker": "c"}).fetchone() == (0, 0, 0)
        db.executescript("""
        INSERT INTO finintel.tasks VALUES(3,'RUNNING');
        INSERT INTO finintel.usage_reservations VALUES(NULL,NULL,'unknown');
        """)
        assert db.execute(sql, {"worker": "c"}).fetchone() == (0, 1, 1)
    finally:
        db.close()


@pytest.mark.parametrize("fault", ["wrong_ref", "wrong_network", "missing_baseline"])
def test_reject_drift_before_drain(
    sim: Simulation, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    args = sim.preflight(capsys)
    sim.fault = fault
    assert roll.main(args) == 3
    assert "drain" not in sim.actions
    assert not sim.pending.exists()


@pytest.mark.parametrize("fault", ["resume_error", "lost_resume"])
def test_ambiguous_resume(sim: Simulation, capsys: pytest.CaptureFixture[str], fault: str) -> None:
    args = sim.preflight(capsys)
    sim.counts = "0|0|1"
    sim.fault = fault
    assert roll.main(args) == 3
    assert sim.actions == ["snapshot", "drain", "resume"]
    assert sim.pending.exists() == (fault == "resume_error")
    assert (sim.state == "running") == (fault == "lost_resume")


@pytest.mark.parametrize("change", ["baseline", "identity", "process", "bad_verify"])
def test_verify_requires_original_evidence(
    sim: Simulation, capsys: pytest.CaptureFixture[str], change: str
) -> None:
    args = sim.preflight(capsys)
    sim.verify_code = 2
    assert roll.main(args) == 2
    sim.verify_code = 0
    if change == "baseline":
        (sim.pending / "baseline.json").write_text("{}")
    elif change == "identity":
        sim.ids["collector"] = "6" * 64
    elif change == "process":
        sim.worker = "worker-restarted"
    else:
        sim.fault = change
    assert roll.main(["--service", sim.service, "--verify"]) == 3
    assert sim.pending.exists()
    assert sim.actions.count("up") == 1
    assert "resume" not in sim.actions


def test_reject_source_links(sim: Simulation) -> None:
    (sim.new / "finintel/shadow.py").symlink_to(sim.old / "finintel/entrypoints/worker.py")
    assert roll.main(sim.args) == 3
    assert not sim.actions


def test_confirm_aborted_drain_only_after_original_worker_resumes(
    sim: Simulation, capsys: pytest.CaptureFixture[str]
) -> None:
    args = sim.preflight(capsys)
    sim.fault = "drain_incomplete"
    verify = ["--service", sim.service, "--verify-aborted"]
    assert roll.main(args) == 3
    assert roll.main(verify) == 3
    sim.state, sim.owner = "running", None
    assert roll.main(["--service", sim.service, "--verify"]) == 3
    assert roll.main(args) == 3
    sim.verify_code = 2
    assert roll.main(verify) == 2
    assert sim.pending.exists()
    capsys.readouterr()
    sim.verify_code = 0
    assert roll.main(verify) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "aborted_verified"
    assert sim.actions == ["snapshot", "drain", "verify", "verify"]
    assert not sim.pending.exists()
    (archived,) = sim.pending.parent.glob("aborted-verified-*")
    assert (archived / "baseline.json").is_file()
    review = json.loads((archived / "verification.json").read_text())
    assert review["state"] == "aborted_verified"
    assert review["target"] == sim.before[sim.service]
    assert review["unsettled_reservations"] == 0
    assert not list(sim.pending.parent.glob("passed-*"))


@pytest.mark.parametrize(
    "fault",
    [
        "locked",
        "other_service",
        "other_owner",
        "worker_replaced",
        "container_replaced",
        "collector_replaced",
        "old_source_changed",
        "running",
        "charge",
        "charge_during_verify",
        "worker_during_verify",
        "wrong_total",
        "alerts",
        "unsettled",
        "indeterminate",
        "owner_hash",
        "plan",
        "baseline",
        "switch_requested",
        "switched",
        "legacy",
    ],
)
def test_aborted_drain_requires_intact_proof(
    sim: Simulation,
    capsys: pytest.CaptureFixture[str],
    fault: str,
) -> None:
    args = sim.preflight(capsys)
    sim.fault = "drain_incomplete"
    assert roll.main(args) == 3
    verify = ["--service", sim.service, "--verify-aborted"]
    sim.state, sim.owner = "running", None
    sim.fault = fault
    decision_path = sim.pending / "decision.json"
    if fault == "locked":
        with roll.locked():
            assert roll.main(verify) == 3
        assert sim.pending.exists()
        return
    if fault == "other_service":
        verify[1] = "worker"
    elif fault == "other_owner":
        sim.owner = "a" * 32
    elif fault == "worker_replaced":
        sim.worker = "replacement"
    elif fault == "container_replaced":
        sim.ids[sim.service] = "a" * 64
    elif fault == "collector_replaced":
        sim.ids["collector"] = "a" * 64
    elif fault == "old_source_changed":
        (sim.old / "finintel/entrypoints/worker.py").write_text("# 不同版本")
    elif fault in ("running", "charge"):
        sim.counts = "1|0|0" if fault == "running" else "0|0|1"
    elif fault == "indeterminate":
        sim.verify_code = 3
    elif fault in ("owner_hash", "plan", "switch_requested"):
        data = json.loads(decision_path.read_text())
        if fault == "switch_requested":
            data["phase"] = fault
        else:
            data[fault] = "0" * 64
        decision_path.write_text(json.dumps(data))
    elif fault == "baseline":
        (sim.pending / "baseline.json").write_text('{"tasks":[{}]}')
    elif fault == "switched":
        (sim.pending / "switched.json").write_text("{}")
    elif fault == "legacy":
        decision_path.rename(sim.pending / "unrecognized.json")
    assert roll.main(verify) == 3
    assert sim.pending.exists()
    assert roll.main(args) == 3
    assert not set(sim.actions) & {"resume", "up"}
    assert sim.actions.count("drain") == 1


def test_compose_failure_with_same_old_instance_cannot_use_aborted_path(
    sim: Simulation,
    capsys: pytest.CaptureFixture[str],
) -> None:
    args = sim.preflight(capsys)
    sim.fault = "up_error"
    assert roll.main(args) == 3
    assert sim.state == "running"
    assert sim.ids == sim.before
    assert roll.main(["--service", sim.service, "--verify-aborted"]) == 3
    assert sim.pending.exists()
    assert sim.actions == ["snapshot", "drain", "up", "resume"]


@pytest.mark.parametrize("aborted", [False, True])
@pytest.mark.parametrize(
    "fault", ["parent", "directory", "receipt", "decision", "hardlink", "baseline", "replaced"]
)
def test_verify_rejects_aliased_or_replaced_evidence(
    sim: Simulation,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    aborted: bool,
    fault: str,
) -> None:
    args = sim.preflight(capsys)
    if aborted:
        sim.fault = "drain_incomplete"
        assert roll.main(args) == 3
        sim.state, sim.owner, sim.fault = "running", None, ""
    else:
        sim.verify_code = 2
        assert roll.main(args) == 2
        sim.verify_code = 0

    receipt = sim.pending / ("plan.json" if aborted else "switched.json")
    alternate = sim.root / "other"
    if fault == "replaced":
        original = roll.backlog

        def replace_after_observation(path: Path, *, verify: bool) -> tuple[int, roll.Json]:
            result = original(path, verify=verify)
            alternate.write_bytes(receipt.read_bytes())
            alternate.replace(receipt)
            return result

        monkeypatch.setattr(roll, "backlog", replace_after_observation)
    elif fault in {"hardlink", "baseline"}:
        alternate.hardlink_to(receipt if fault == "hardlink" else sim.pending / "baseline.json")
    else:
        path = {
            "parent": sim.pending.parent,
            "directory": sim.pending,
            "receipt": receipt,
            "decision": sim.pending / "decision.json",
        }[fault]
        path.rename(alternate)
        path.symlink_to(alternate, target_is_directory=alternate.is_dir())

    previous = sim.actions
    assert roll.main(["--service", sim.service, "--verify-aborted" if aborted else "--verify"]) == 3
    assert sim.pending.exists()
    assert sim.actions == previous + (["verify"] if fault == "replaced" else [])
    assert not (sim.pending / "verification.json").exists()


def test_execute_rejects_aliased_evidence_root(
    sim: Simulation, capsys: pytest.CaptureFixture[str]
) -> None:
    args = sim.preflight(capsys)
    alternate = sim.root / "other"
    alternate.mkdir()
    (sim.root / "data").symlink_to(alternate, target_is_directory=True)
    assert roll.main(args) == 3
    assert not sim.actions
    assert not list(alternate.iterdir())


@pytest.mark.parametrize("when", ["drain", "up"])
def test_never_follow_injected_switch_receipt(
    sim: Simulation,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    when: str,
) -> None:
    args = sim.preflight(capsys)
    original = sim.respond
    saved = sim.root / "prior"
    saved.write_text("原有记录")

    def inject(cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        response = original(cmd, stdin)
        if when in cmd:
            (sim.pending / "switched.json").symlink_to(saved)
        return response

    monkeypatch.setattr(sim, "respond", inject)
    assert roll.main(args) == 3
    assert saved.read_text() == "原有记录"
    if when == "drain":
        assert sim.actions == ["snapshot", "drain", "resume"]
    else:
        assert sim.actions == ["snapshot", "drain", "up"]
        assert sim.pending.exists()


@pytest.mark.parametrize("name", roll.WORKERS)
@pytest.mark.parametrize("when", ["before", "during"])
def test_rollback_must_survive_backlog_verification(
    sim: Simulation,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    when: str,
) -> None:
    sim.service = name
    args = sim.preflight(capsys)
    sim.verify_code = 2
    assert roll.main(args) == 2
    sim.verify_code = 0
    entry = sim.old / "finintel/entrypoints/worker.py"
    content = entry.read_bytes()
    original = roll.backlog

    def change_after_sample(path: Path, *, verify: bool) -> tuple[int, roll.Json]:
        result = original(path, verify=verify)
        entry.write_text("# 回退包发生变化")
        return result

    if when == "before":
        entry.unlink()
    else:
        monkeypatch.setattr(roll, "backlog", change_after_sample)
    verify_args = ["--service", name, "--verify"]
    assert roll.main(verify_args) == 3
    assert sim.pending.exists()
    assert roll.main(args) == 3
    monkeypatch.setattr(roll, "backlog", original)
    entry.write_bytes(content)
    assert roll.main(verify_args) == 0
    assert not sim.pending.exists()
    assert sim.actions.count("drain") == sim.actions.count("up") == 1


@pytest.mark.parametrize("name", roll.WORKERS)
def test_rollback_is_another_single_instance_handoff(
    sim: Simulation, capsys: pytest.CaptureFixture[str], name: str
) -> None:
    sim.service = name
    initial = roll.source_digest(sim.old)
    assert roll.main(sim.preflight(capsys)) == 0
    capsys.readouterr()
    # 第二轮从刚部署的实例出发，旧包成为候选，回退也要重新排空和验收。
    sim.before = sim.ids.copy()
    sim.changed = False
    sim.old, sim.new = sim.new, sim.old
    sim.old_config, sim.new_config = sim.new_config, sim.old_config
    sim.old_worker, sim.new_worker = sim.worker, "worker-" + "3" * 32
    sim.new_id = "8" * 64
    sim.checked = 0
    first = sim.actions
    sim.commands.clear()
    assert roll.main(sim.preflight(capsys)) == 0
    assert sim.ids == {**sim.before, name: sim.new_id}
    assert first == sim.actions == ["snapshot", "drain", "up", "verify"]
    assert roll.source_digest(sim.new) == initial
    assert len(list(sim.pending.parent.glob("passed-*"))) == 2
