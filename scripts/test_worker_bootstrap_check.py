"""M1-14 旧版首升离线预检。仅使用合成私有文件，禁止执行容器或子命令。"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any
from unittest.mock import Mock

import pytest
import worker_bootstrap_check as check
import worker_rollout
from runtime_baseline import SERVICES

NOW = 1_800_000_000_000_000
SECRET = "private-marker-never-print"
IDS = {name: f"{i:012x}" + "a" * 52 for i, name in enumerate(sorted(SERVICES), 1)}
WORKER = "worker-" + "b" * 32
OWNER = "c" * 32
ARGS = ["--service", "worker", "--target", IDS["worker"]]
START = "2026-01-01T00:00:00.000000001Z"


@pytest.fixture(autouse=True)
def offline(monkeypatch: pytest.MonkeyPatch) -> None:
    deny = Mock(side_effect=AssertionError("不应启动任何子命令"))
    monkeypatch.setattr(subprocess, "Popen", deny)
    monkeypatch.setattr(os, "system", deny)
    monkeypatch.setattr(time, "time_ns", lambda: NOW * 1000)


def inventory(
    state: str = "running/healthy",
    shared: str | None = None,
    volume: bool = False,
) -> str:
    lines = []
    for name, cid in IDS.items():
        health = state if name == "worker" else "running/healthy"
        mounts = []
        if name == "worker" or (name == "collector" and shared):
            src = f"/{SECRET}/src" if name == "worker" else shared
            mounts.append({"Source": src, "Destination": "/app/src", "Type": "bind", "RW": False})
        if volume and name in {"worker", "batch-worker-2"}:
            mounts.append(
                {
                    "Source": "/" + name,
                    "Name": SECRET,
                    "Destination": "/vol",
                    "Type": "volume",
                    "RW": True,
                }
            )
        lines.append(
            f"{cid} {name} {START} 0 {health} sha256:{'a' * 64} {'b' * 64} db={'c' * 64}, "
            f"{json.dumps(mounts)}"
        )
    return "\n".join(lines) + "\n"


def snapshot(*, at: int = NOW, orphan: int = 0, db: str = IDS["db"][:12], **task: Any) -> str:
    row = {
        "id": "a85fe499-c744-4233-96e9-bdd74ab9217b",
        "created_us": at - 10,
        "updated_us": at - 5,
        "state": "QUEUED",
        "stage": "live_segment.asr",
        "sequence_no": 1,
        "start_ms": 0,
        "control": "none",
        "dispatch_generation": 1,
        "reserved": 0,
        "unknown": 0,
        "submitted": 0,
        "hold": False,
        "lease_error": False,
        **task,
    }
    data = {
        "version": 1,
        "at_us": at,
        "total": 1,
        "tasks": [row],
        "orphan_fees": orphan,
        "target": hashlib.sha256(f"finintel-demo/{db}".encode()).hexdigest(),
    }
    raw = json.dumps(data, sort_keys=True, separators=(",", ":"))
    data["sha256"] = hashlib.sha256(raw.encode()).hexdigest()
    return json.dumps(data, sort_keys=True, separators=(",", ":"))


def control(worker: str = WORKER, owner: str = OWNER, state: str = "drained") -> str:
    return json.dumps({"worker_id": worker, "owner": owner, "state": state})


def arguments(tmp: Path, **files: str) -> list[str]:
    args = ARGS.copy()
    for key, raw in files.items():
        path = tmp / f"{key}-{SECRET}"
        path.write_text(raw)
        path.chmod(0o600)
        args.extend(["--" + key, str(path)])
    return args


def blocked(capsys: pytest.CaptureFixture[str], args: list[str]) -> set[str]:
    assert check.main(args) == 3
    output = capsys.readouterr()
    assert not output.err
    for value in (SECRET, IDS["worker"], OWNER, WORKER, "a85fe499"):
        assert value not in output.out
    result = json.loads(output.out)
    assert result["status"] == "blocked"
    assert result["exit_code"] == 3
    assert {
        "restart_unfenced",
        "exit_unverified",
        "deadline_unverified",
        "handoff_unbound",
        "isolation_unverified",
        "source_unbound",
        "rollback_unverified",
    } <= result["missing_sources"].keys()
    return set(result["blockers"])


def test_even_consistent_records_cannot_authorize_bootstrap(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    args = arguments(
        tmp_path,
        before=inventory(),
        after=inventory("exited/unhealthy"),
        baseline=snapshot(),
        counts="0|0|0\n",
        control=control(),
        recheck=control(),
    )
    saved = {path: path.read_bytes() for path in tmp_path.iterdir()}
    assert blocked(capsys, args) == {"controlled_worker"}
    assert saved == {path: path.read_bytes() for path in tmp_path.iterdir()}


def test_legacy_revival_after_empty_observation_cannot_authorize_handoff(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    records = dict(
        before=inventory(), after=inventory("exited/unhealthy"), baseline=snapshot(), counts="0|0|0"
    )
    assert {"control_missing", "recheck_missing"} <= blocked(capsys, arguments(tmp_path, **records))
    # 新一轮仅拿到新的实例清单与费用计数。旧进程复活，前一轮基线正好过期。
    monkeypatch.setattr(time, "time_ns", lambda: (NOW + check.MAX_AGE_US) * 1000)
    records["after"] = inventory().replace(f"worker {START} 0", f"worker {START} 1")
    records["counts"] = "0|0|1"
    assert {"target_changed", "not_exited", "stale_baseline", "unsettled"} <= blocked(
        capsys, arguments(tmp_path, **records)
    )


def test_missing_evidence_and_untrusted_flags(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert blocked(capsys, ARGS) == {
        k + "_missing" for k in ("before", "after", "baseline", "counts", "control", "recheck")
    }
    flags = json.dumps({"ok": True, "drained": True, "can_restart": False, "approved": True})
    assert {"before_invalid", "counts_invalid", "control_invalid", "baseline_invalid"} <= blocked(
        capsys, arguments(tmp_path, before=flags, counts=flags, control=flags, baseline=flags)
    )
    for args in (
        [],
        [*ARGS, "--execute"],
        [*ARGS, "--service", "worker"],
        [*ARGS, SECRET],
        ["--service", "collector", "--target", IDS["collector"]],
        [*ARGS[:-1], "f" * 12],
    ):
        assert blocked(capsys, args) == {"invalid_arguments"}


@pytest.mark.parametrize(
    ("old", "new", "issue"),
    [
        (IDS["worker"], "f" * 64, "wrong_instance"),
        ("worker " + START, "worker " + START.replace("001Z", "002Z"), "target_changed"),
        ("worker " + START + " 0", "worker " + START + " 1", "target_changed"),
        ("collector " + START + " 0", "collector " + START + " 1", "peer_changed"),
        ("worker " + START, "batch-worker-1 " + START, "after_invalid"),
        ("running/healthy", "restarting/unhealthy", "not_exited"),
        ("running/healthy", "paused/healthy", "not_exited"),
        ("db=" + "c" * 64, "db=" + "f" * 64, "peer_changed"),
    ],
)
def test_changed_instances(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, old: str, new: str, issue: str
) -> None:
    assert issue in blocked(
        capsys, arguments(tmp_path, before=inventory(), after=inventory().replace(old, new))
    )


@pytest.mark.parametrize("src", [f"/{SECRET}", f"/{SECRET}/src", f"/{SECRET}/src/sub"])
def test_shared_read_only_sources(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, src: str
) -> None:
    assert "shared_mount" in blocked(capsys, arguments(tmp_path, before=inventory(shared=src)))


def test_named_volume_and_distinct_paths(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    assert "shared_mount" in blocked(capsys, arguments(tmp_path, before=inventory(volume=True)))
    assert "shared_mount" not in blocked(
        capsys, arguments(tmp_path, before=inventory(shared=f"/{SECRET}/src2"))
    )


@pytest.mark.parametrize(
    ("row", "issue"),
    [
        ({"state": "CANCELLED", "unknown": 1}, "unknown_fees"),
        ({"state": "SUCCESS", "submitted": 1}, "unknown_fees"),
        ({"hold": True}, "unknown_fees"),
        ({"reserved": 1}, "reservation"),
        ({"orphan": 2}, "orphan_fees"),
        ({"state": "RUNNING"}, "task_unresolved"),
        ({"lease_error": True}, "task_unresolved"),
        ({"db": "f" * 12}, "database_mismatch"),
        ({"at": NOW - 300_000_000}, "stale_baseline"),
        ({"at": NOW + 1}, "stale_baseline"),
        ({"unknown": False}, "baseline_invalid"),
        ({"state": "DRAINED"}, "baseline_invalid"),
        ({"approved": True}, "baseline_invalid"),
        ({"submitted": -1}, "baseline_invalid"),
    ],
)
def test_baseline_risks(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, row: dict[str, Any], issue: str
) -> None:
    assert issue in blocked(
        capsys, arguments(tmp_path, before=inventory(), baseline=snapshot(**row), counts="0|0|0")
    )


@pytest.mark.parametrize(
    ("row", "issue"),
    [
        ("1|0|0", "inflight"),
        ("0|1|0", "inflight"),
        ("0|0|1", "unsettled"),
        ("0|0|0\n0|0|0", "counts_invalid"),
        ("0|0|-1", "counts_invalid"),
        ("00|0|0", "counts_invalid"),
    ],
)
def test_independent_counts(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, row: str, issue: str
) -> None:
    assert issue in blocked(capsys, arguments(tmp_path, counts=row))


@pytest.mark.parametrize(
    ("response", "issue"),
    [
        (control(worker="worker-" + "d" * 32), "control_changed"),
        (control(owner="e" * 32), "control_changed"),
        (control(state="draining"), "not_drained"),
        (control(worker="worker"), "recheck_invalid"),
        ('{"worker_id":null,"state":null,"owner":null}', "recheck_invalid"),
        (control().replace("{", '{"state":"running",'), "recheck_invalid"),
    ],
)
def test_unbound_control_or_timeout(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, response: str, issue: str
) -> None:
    assert issue in blocked(capsys, arguments(tmp_path, control=control(), recheck=response))


def test_invalid_file_cannot_hide_other_blockers(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    args = arguments(tmp_path, counts="0|0|1", baseline=snapshot().replace("QUEUED", "RUNNING"))
    assert {"baseline_invalid", "unsettled"} <= blocked(capsys, args)
    file = Path(args[-1])
    file.write_text(snapshot())
    file.chmod(0o644)
    assert "baseline_invalid" in blocked(capsys, args)
    file.chmod(0o600)
    assert "baseline_invalid" not in blocked(capsys, args)
    link = tmp_path / "link"
    link.symlink_to(file)
    assert "baseline_invalid" in blocked(capsys, [*args[:-1], str(link)])


@pytest.mark.parametrize("service", ["batch-worker-1", "batch-worker-2"])
def test_batch_workers_cannot_substitute_for_each_other(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, service: str
) -> None:
    args = arguments(tmp_path, before=inventory(), after=inventory())
    args[1] = service
    args[3] = IDS[service]
    assert "wrong_instance" not in blocked(capsys, args)
    args[3] = IDS["batch-worker-1" if service.endswith("2") else "batch-worker-2"]
    assert "wrong_instance" in blocked(capsys, args)


def test_reused_paths_are_not_two_observations(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    args = arguments(tmp_path, before=inventory(), control=control())
    args.extend(["--after", args[-3], "--recheck", args[-1]])
    assert {"inventory_reused", "receipt_reused", "not_exited"} <= blocked(capsys, args)


def test_same_file_through_parent_alias_is_not_a_recheck(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    args = arguments(tmp_path, before=inventory(), control=control())
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    args.extend(
        ["--after", str(alias / Path(args[-3]).name), "--recheck", str(alias / Path(args[-1]).name)]
    )
    assert {"inventory_reused", "receipt_reused", "not_exited"} <= blocked(capsys, args)


def test_uncontrolled_source_is_ineligible_for_rollout_or_rollback(tmp_path: Path) -> None:
    src = tmp_path / "finintel/entrypoints"
    src.mkdir(parents=True)
    (src / "worker.py").write_text("# 旧入口")
    for cid in (None, IDS["worker"]):
        with pytest.raises(worker_rollout.Refused, match="旧版无控制能力"):
            worker_rollout.source_digest(tmp_path.resolve(), cid)


def _job(job: int = 1, owner: int = 1) -> dict[str, Any]:
    return {
        "id": job,
        "task": f"a85fe499-c744-4233-96e9-{job:012d}",
        "gen": 1,
        "state": "doing",
        "owner": owner,
        "worker": "worker",
        "attempt": 1,
        "fence": 1,
    }


def _samples(*rows: list[dict[str, Any]]) -> str:
    return json.dumps(
        {"version": 1, "samples": [{"at_us": NOW + i, "jobs": r} for i, r in enumerate(rows)]}
    )


def test_shared_business_name_and_last_fetch(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    waiting = dict(_job(3), state="todo", owner=None, worker=None, attempt=None, fence=None)
    jobs = _samples([_job(), _job(2, 2), waiting], [_job(2, 2), _job(3)])
    issues = blocked(capsys, arguments(tmp_path, jobs=jobs))
    assert {"shared_worker_name", "late_attempt", "job_disappeared"} <= issues


def test_unclaimed_fetch_and_replaced_dispatch(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    fetching = dict(_job(), worker=None, attempt=None, fence=None)
    changed = dict(_job(), gen=2)
    jobs = _samples([fetching], [changed])
    assert {"fetch_pending", "dispatch_changed"} <= blocked(capsys, arguments(tmp_path, jobs=jobs))


@pytest.mark.parametrize(
    "jobs",
    [
        _samples([_job()]),
        _samples([], [dict(_job(), id=True)]),
        _samples([_job(), _job()], []),
        _samples([], [dict(_job(), worker=SECRET)]),
        _samples([], [dict(_job(), attempt=None)]),
        _samples([], [dict(_job(), state="todo")]),
        _samples([], [dict(_job(), gen=0)]),
        _samples([], [dict(_job(), unexpected=SECRET)]),
        _samples([], []).replace(str(NOW + 1), str(NOW)),
        _samples([], []).replace('"version": 1', '"version": 1, "version": 1'),
    ],
)
def test_dispatch_sample_invalid(
    capsys: pytest.CaptureFixture[str], tmp_path: Path, jobs: str
) -> None:
    assert "jobs_invalid" in blocked(capsys, arguments(tmp_path, jobs=jobs))


def test_already_unowned_and_reassigned_job(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    jobs = _samples([_job()], [dict(_job(), owner=None)], [_job(owner=2)])
    assert {"queue_owner_missing", "assignment_changed"} <= blocked(
        capsys, arguments(tmp_path, jobs=jobs)
    )


def test_later_registration_is_not_a_new_attempt(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    jobs = _samples([dict(_job(), owner=None)], [_job()])
    issues = blocked(capsys, arguments(tmp_path, jobs=jobs))
    assert "queue_owner_missing" in issues
    assert "late_attempt" not in issues


@pytest.mark.parametrize("value", [NOW, NOW + 3600_000_000, -1, 0, True, "later"])
def test_optional_availability_is_checked_without_ignoring_fee_risk(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], value: object
) -> None:
    result = blocked(capsys, arguments(tmp_path, baseline=snapshot(available_us=value, unknown=1)))
    if type(value) is int and value > 0:
        assert "baseline_invalid" not in result
        assert "unknown_fees" in result
    else:
        assert "baseline_invalid" in result
