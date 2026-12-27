"""M1-14 首升与可控版本交接。合成私有记录，所有子命令均为替身。"""

from __future__ import annotations

import json
import subprocess
from contextlib import redirect_stdout
from dataclasses import replace
from io import StringIO
from pathlib import Path

import pytest
import worker_backlog as backlog
import worker_rollout as roll
from test_worker_backlog import M, T, snap, task
from test_worker_rollout import Simulation


@pytest.fixture
def sim(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Simulation:
    host = Simulation(tmp_path.resolve())
    monkeypatch.setattr(roll, "LOCK", host.root / "deploy.lock")
    monkeypatch.setattr(subprocess, "run", host.call)
    monkeypatch.delenv("DOCKER_HOST", raising=False)
    return host


@pytest.mark.parametrize(
    "fault", ["no_plan", "no_decision", "prior_round", "old_process", "old_candidate"]
)
def test_second_process_must_verify_same_drain(
    sim: Simulation, capsys: pytest.CaptureFixture[str], fault: str
) -> None:
    sim.verify_code = 2
    assert roll.main(sim.preflight(capsys)) == 2
    plan = sim.pending / "plan.json"
    if fault == "no_plan":
        plan.unlink()
    elif fault == "no_decision":
        (sim.pending / "decision.json").unlink()
    elif fault == "prior_round":
        record = json.loads(plan.read_bytes())
        record["owner_hash"] = "a" * 64
        plan.write_text(json.dumps(record))
    else:
        path = sim.pending / "switched.json"
        receipt = json.loads(path.read_bytes())
        if fault == "old_process":
            sim.worker = receipt["worker"] = receipt["old_worker"]
        else:
            (sim.new / "finintel/entrypoints/worker.py").write_text("# 意外换包")
            receipt["candidate"] = roll.source_digest(sim.new)
        path.write_text(json.dumps(receipt))
    # 复验在新的 CLI 调用中进行，不能只取当前状态与孤立的 switched.json 比对。
    sim.verify_code = 0
    assert roll.main(["--service", sim.service, "--verify"]) == 3
    assert sim.pending.exists()
    assert sim.actions == ["snapshot", "drain", "up", "verify"]


@pytest.mark.parametrize("fault", ["alerts", "wrong_total", "unsettled", "empty", "code"])
def test_zero_exit_without_complete_receipt_never_releases_next_instance(
    sim: Simulation, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    original = sim.respond

    def receipt(cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        code, raw = original(cmd, stdin)
        if "verify" in cmd:
            data = json.loads(raw)
            if fault == "alerts":
                data["alerts"] = ["reconciliation_required"]
            elif fault == "wrong_total":
                data["old"].update(total=2, success=2)
            elif fault == "unsettled":
                data["new"] = {"reconciliation_required": 1}
            elif fault == "empty":
                data = {"checked": True}
            else:
                data["exit_code"] = 2
            return 0, json.dumps(data)
        return code, raw

    monkeypatch.setattr(sim, "respond", receipt)
    args = sim.preflight(capsys)
    assert roll.main(args) == 3
    assert sim.pending.exists()
    assert roll.main(["--service", "worker", *args[2:]]) == 3
    assert sim.actions == ["snapshot", "drain", "up", "verify"]


@pytest.mark.parametrize("fault", ["legacy_name", "ambiguous", "unexpected_consumer"])
def test_cannot_start_drain_without_unique_process(
    sim: Simulation, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    original = sim.respond

    def substitute(cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        code, raw = original(cmd, stdin)
        if "status" in cmd and fault == "ambiguous":
            raw = '{"state":"drained",' + raw[1:]
        if "--no-trunc" in cmd and fault == "unexpected_consumer":
            raw += "\n" + "c" * 64 + " worker-legacy"
        return code, raw

    if fault == "legacy_name":
        sim.worker = "worker"
    monkeypatch.setattr(sim, "respond", substitute)
    assert roll.main(sim.args) == 3
    assert not sim.actions


@pytest.mark.parametrize("service", roll.WORKERS)
def test_handoff_and_rollback_with_new_work_and_late_settlement(
    sim: Simulation,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    service: str,
) -> None:
    # 只替换外部观测，实际调用积压 CLI 的快照落盘、读回、按任务身份与费用分组。
    sim.service = service
    incoming = task(2, "SUCCESS", 1)
    samples = iter(
        [
            snap(task(1)),
            snap(task(1, "RUNNING", updated_us=T + M), incoming, minute=2),
            snap(task(1, "SUCCESS", updated_us=T + 3 * M, unknown=1), incoming, minute=4),
            snap(task(1, "SUCCESS", updated_us=T + 3 * M), incoming, minute=5),
            snap(task(3, minute=6), minute=7, total=3),
            snap(
                task(3, "SUCCESS", 6, updated_us=T + 8 * M),
                task(4, "SUCCESS", 8),
                minute=9,
                total=4,
            ),
        ]
    )
    reports: list[backlog.Json] = []
    original = sim.respond

    def observe(cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        if cmd[2:3] != (str(sim.root / "scripts/worker_backlog.py"),):
            return original(cmd, stdin)
        with redirect_stdout(StringIO()) as stream:
            code = backlog.main(list(cmd[3:]))
        reports.append(json.loads(stream.getvalue()))
        return code, stream.getvalue()

    monkeypatch.setattr(
        backlog, "observe", lambda base: replace(next(samples), target=sim.db_target)
    )
    monkeypatch.setattr(sim, "respond", observe)
    forward = sim.preflight(capsys)
    verify = ["--service", service, "--verify"]
    assert roll.main(forward) == 2
    assert reports[1]["old"]["unfinished"] == reports[1]["new"]["success"] == 1
    first = json.loads((sim.pending / "plan.json").read_bytes())
    assert roll.main(verify) == 3
    assert reports[2]["old"]["reconciliation_required"] == 1
    assert roll.main(forward) == 3
    assert roll.main(verify) == 0
    assert reports[3]["old"]["success"] == reports[3]["new"]["success"] == 1
    assert roll.main(verify) == 3
    assert sim.actions == ["snapshot", "drain", "up", "verify", "verify", "verify"]
    assert not sim.pending.exists()

    # 回退也要对在用进程重新预检、排空和重新取基线。第一次的许可不能复用。
    sim.old, sim.new = sim.new, sim.old
    sim.old_config, sim.new_config = sim.new_config, sim.old_config
    sim.old_worker, sim.new_worker = sim.worker, "worker-" + "3" * 32
    sim.new_id = "8" * 64
    sim.before = sim.ids.copy()
    sim.changed = False
    sim.commands.clear()
    sim.checked = 0
    capsys.readouterr()
    rollback = sim.preflight(capsys)
    assert roll.main([*rollback[:-1], forward[-1]]) == 3
    assert not sim.actions
    assert roll.main(rollback) == 0
    assert sim.actions == ["snapshot", "drain", "up", "verify"]
    assert reports[-1]["old"]["success"] == reports[-1]["new"]["success"] == 1
    plans = [
        json.loads(path.read_bytes()) for path in sim.pending.parent.glob("passed-*/plan.json")
    ]
    assert len(plans) == 2
    plans.remove(first)
    second = plans[0]
    assert second["candidate_sha256"] == first["rollback_sha256"]
    assert second["rollback_sha256"] == first["candidate_sha256"]
    assert second["peers"] == first["peers"]
    for key in ("owner_hash", "target", "worker", "baseline"):
        assert second[key] != first[key]
    assert not sim.pending.exists()


@pytest.mark.parametrize("fault", ["late_charge", "late_attempt", "candidate", "rollback", "lock"])
def test_evidence_changes_during_last_gate_must_stop_before_compose(
    sim: Simulation, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    original = sim.respond
    first_clear = changed = False

    def race(cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        nonlocal first_clear, changed
        result = original(cmd, stdin)
        if stdin == roll.CHECK:
            first_clear = True
            if changed and fault in {"late_charge", "late_attempt"}:
                return 0, "0|0|1" if fault == "late_charge" else "1|0|0"
        if first_clear and not changed and str(sim.root / "scripts/check_live_recovery.py") in cmd:
            changed = True
            if fault in {"candidate", "rollback"}:
                src = sim.new if fault == "candidate" else sim.old
                (src / "finintel/entrypoints/worker.py").write_text("# 换包")
            if fault == "lock":
                roll.LOCK.unlink()
                roll.LOCK.touch()
        return result

    monkeypatch.setattr(sim, "respond", race)
    assert roll.main(sim.preflight(capsys)) == 3
    assert changed
    assert "up" not in sim.actions
    if fault in {"lock", "rollback"}:
        assert sim.pending.exists()
        assert "resume" not in sim.actions
    else:
        assert sim.actions == ["snapshot", "drain", "resume"]


@pytest.mark.parametrize("aborted", [False, True])
def test_lock_replaced_during_recheck_cannot_archive(
    sim: Simulation,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    aborted: bool,
) -> None:
    original = sim.respond

    def replace_lock(cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        result = original(cmd, stdin)
        if "verify" in cmd:
            roll.LOCK.unlink()
            roll.LOCK.touch()
        return result

    monkeypatch.setattr(sim, "respond", replace_lock)
    args = sim.preflight(capsys)
    if aborted:
        sim.fault = "drain_incomplete"
        assert roll.main(args) == 3
        sim.state, sim.owner = "running", None
        args = ["--service", sim.service, "--verify-aborted"]
    assert roll.main(args) == 3
    assert sim.pending.exists()
    assert sim.actions[-1] == "verify"


@pytest.mark.parametrize(
    "fault", ["other_database", "altered_baseline", "prior_receipt", "orphan_fee"]
)
def test_snapshot_must_match_this_database_and_saved_cohort_before_drain(
    sim: Simulation, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    original = sim.respond

    def substitute(cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        if "snapshot" not in cmd:
            return original(cmd, stdin)
        path = Path(cmd[-1])
        sample = replace(snap(), target="b" * 64 if fault == "other_database" else sim.db_target)
        if fault == "orphan_fee":
            sample = replace(sample, orphan_fees=1)
        backlog.save(path, sample)
        if fault == "altered_baseline":
            path.write_bytes(path.read_bytes().replace(b'"total":0', b'"total":1'))
        if fault == "prior_receipt":
            sample = replace(sample, tasks=[task(1)], total=1)
        return 0, json.dumps(backlog.report(sample))

    monkeypatch.setattr(sim, "respond", substitute)
    assert roll.main(sim.preflight(capsys)) == 3
    assert sim.actions == ["snapshot"]
