"""M1-14 首升与可控版本交接。合成私有记录，所有子命令均为替身。"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
import worker_rollout as roll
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
