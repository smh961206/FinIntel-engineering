"""M1-14 仅合成任务与内存样本。禁止连接实际数据库、容器、模型或平台。"""

import hashlib
import json
import os
import sqlite3
import stat
import subprocess
from contextlib import closing
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from uuid import UUID

import check_live_recovery as gate
import pytest
import worker_backlog as wb

T = 1_800_000_000_000_000
M = wb.MINUTE
ASR = "live_segment.asr"
SUMMARY = "live.summary"
SECRET = "sensitive-user-data"


@pytest.fixture(autouse=True)
def docker(monkeypatch: pytest.MonkeyPatch) -> Mock:
    monkeypatch.setattr(gate, "target", Mock(return_value="a" * 12))
    fake = Mock(side_effect=AssertionError("没有设置离线场景"))
    monkeypatch.setattr(gate, "docker", fake)
    return fake


def task(num: int, state: str = "QUEUED", minute: int = -1, **changes: Any) -> wb.Task:
    when = T + minute * M
    return replace(
        wb.Task(
            str(UUID(int=num)),
            ASR,
            state,
            "none",
            when,
            when,
            num,
            num * 1000,
            0,
            0,
            0,
            False,
            False,
        ),
        **changes,
    )


def snap(*tasks: wb.Task, minute: int = 0, total: int | None = None) -> wb.Snapshot:
    return wb.Snapshot(
        "a" * 64, T + minute * M, len(tasks) if total is None else total, 0, list(tasks)
    )


def raw(s: wb.Snapshot) -> str:
    obj = asdict(s)
    del obj["target"]
    return json.dumps(obj)


def run(capsys: pytest.CaptureFixture[str], *args: str, code: int) -> wb.Json:
    assert wb.main(list(args)) == code
    captured = capsys.readouterr()
    assert captured.err == ""
    assert SECRET not in captured.out
    data: wb.Json = json.loads(captured.out)
    assert data["exit_code"] == code
    return data


def test_cli_freezes_ids_tracks_new_and_keeps_baseline_private(
    docker: Mock, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    first, second = task(7, minute=-6), task(6, minute=-2)
    path = tmp_path / "private.json"
    arrived = task(99, "SUCCESS", 1)
    docker.side_effect = [
        raw(snap(first, second, total=12)),
        raw(
            snap(
                first,
                replace(second, state="SUCCESS", updated_us=T + M),
                arrived,
                minute=2,
                total=13,
            )
        ),
        raw(
            snap(
                replace(first, state="SUCCESS", updated_us=T + 2 * M),
                replace(second, state="SUCCESS", updated_us=T + M),
                arrived,
                task(101, minute=3),
                minute=4,
                total=14,
            )
        ),
    ]
    baseline = run(capsys, "snapshot", "--output", str(path), code=0)
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert baseline["status"] == "snapshot"
    assert baseline["old"]["total"] == 2
    assert {t.id for t in wb.load(path).tasks} == {first.id, second.id}
    original = path.read_bytes()
    verify = ["verify", "--baseline", str(path)]
    report = run(capsys, *verify, code=2)
    assert report["status"] == "catching_up"
    oldest = report["old"]["oldest_unfinished"]
    assert (oldest["age_s"], oldest["sequence_no"], oldest["start_ms"]) == (480, 7, 7000)
    assert report["old"]["success"] == 1
    assert report["new"]["success"] == 1
    assert report["stages"][ASR]["throughput_per_min"] == 1.0
    assert first.id not in json.dumps(report)
    done = run(capsys, *verify, code=0)
    assert done["status"] == "complete"
    assert done["old"]["success"] == 2
    assert done["new"]["unfinished"] == 1
    assert done["scope"] == "created_tasks_only"
    assert not done["media_coverage_verified"]
    assert path.read_bytes() == original
    for i, call in enumerate(docker.call_args_list):
        assert call.args[:5] == ("exec", "-i", "a" * 12, "psql", "-XwAtq")
        query = call.kwargs["query"]
        assert "REPEATABLE READ READ ONLY" in query
        assert "SET LOCAL ROLE finintel_app" in query
        assert "lock_timeout" in query
        assert "statement_timeout" in query
        assert f"LIMIT {wb.LIMIT + 1}" in query
        assert "max_parallel_workers_per_gather = 0" in query
        assert "FOR UPDATE" not in query
        assert "pgmq" not in query
        assert (first.id in query and second.id in query) == (i > 0)
        assert arrived.id not in query
        assert first.id not in " ".join(call.args)


def test_completed_new_work_does_not_hide_starvation_even_with_heartbeats() -> None:
    first = task(1, "RUNNING")
    base = snap(first)
    newer = [task(i, "SUCCESS", i) for i in range(2, 8)]
    report = wb.report(snap(replace(first, updated_us=T + 10 * M), *newer, minute=10), base)
    assert report["exit_code"] == 3
    assert report["old"]["unfinished"] == 1
    assert report["new"]["success"] == 6
    assert "old_batch_not_draining" in report["alerts"]
    assert not report["stages"][ASR]["stalled"]


def test_missing_old_task_cannot_be_replaced_with_success_or_hidden_by_shrinking_queue() -> None:
    base = snap(task(1), task(2))
    result = wb.report(
        snap(task(2, "SUCCESS", updated_us=T + M), task(3, "SUCCESS", 1), minute=2), base
    )
    assert result["exit_code"] == 3
    assert result["old"]["missing"] == 1
    assert result["stages"][ASR]["old"]["missing"] == 1
    assert {"cohort_mismatch", "missing_tasks"} == set(result["alerts"])
    assert result["old"]["missing_with_unverified_fees"] == 0


def test_per_stage_sustained_growth_even_when_global_backlog_decreases() -> None:
    history = [task(i, stage=SUMMARY) for i in range(1, 9)]
    base = snap(*history)
    finished = [replace(t, state="SUCCESS", updated_us=T + i * M) for i, t in enumerate(history, 1)]
    arrivals = [task(30 + i, "QUEUED" if i % 3 else "SUCCESS", i) for i in range(1, 10)]
    result = wb.report(snap(*finished, *arrivals, minute=10), base)
    stage = result["stages"][ASR]
    assert result["old"]["success"] == 8
    assert result["new"]["unfinished"] == 6
    assert (stage["arrivals_per_min"], stage["throughput_per_min"], stage["growth_per_min"]) == (
        0.9,
        0.3,
        0.6,
    )
    assert result["alerts"] == ["sustained_backlog_growth"]
    assert result["exit_code"] == 3
    assert stage["sustained_growth"]
    assert not result["stages"][SUMMARY]["sustained_growth"]


def test_burst_does_not_imply_sustained_growth_or_completed_new_work() -> None:
    result = wb.report(snap(task(1, minute=9), task(2, minute=9), minute=10), snap())
    assert result["exit_code"] == 2
    assert not result["alerts"]
    assert result["new"]["unfinished"] == 2


@pytest.mark.parametrize(
    ("change", "alert"),
    [
        ({"state": "CANCELLED"}, "cancelled"),
        ({"state": "FAILED"}, "failed"),
        ({"state": "PARTIAL_SUCCESS"}, "partial"),
        ({"state": "WAITING_AUTH"}, "blocked"),
        ({"state": "WAITING_BUDGET"}, "blocked"),
        ({"control": "paused"}, "blocked"),
        ({"control": "pause_requested"}, "blocked"),
        ({"control": "cancel_requested"}, "blocked"),
        ({"hold": True}, "reconciliation_required"),
        ({"state": "RUNNING", "unknown": 1}, "reconciliation_required"),
        ({"state": "SUCCESS", "submitted": 1}, "reconciliation_required"),
        ({"state": "SUCCESS", "reserved": 1}, "reconciliation_required"),
        ({"state": "RUNNING", "lease_error": True}, "lease_errors"),
    ],
)
@pytest.mark.parametrize("is_new", [True, False])
def test_anomalies_in_either_batch(change: wb.Json, alert: str, is_new: bool) -> None:
    base = snap() if is_new else snap(task(1))
    current = task(1, minute=1 if is_new else -1, updated_us=T + M, **change)
    result = wb.report(snap(current, minute=2), base)
    assert result["exit_code"] == 3
    assert alert in result["alerts"]
    assert result["new" if is_new else "old"][alert] == 1


def test_inflight_fees_wait_for_completion_and_settlement() -> None:
    first = task(1, "RUNNING", submitted=1)
    base = snap(first)
    waiting = wb.report(snap(first, minute=1), base)
    assert waiting["exit_code"] == 2
    assert waiting["old"]["reservations"]["submitted"] == 1
    settled = replace(first, submitted=0, state="SUCCESS", updated_us=T + 2 * M)
    assert wb.report(snap(settled, minute=3), base)["exit_code"] == 0
    unresolved = replace(snap(settled, minute=3), orphan_fees=1)
    assert wb.report(unresolved, base)["alerts"] == ["unattributed_reservations"]


def test_sql_fee_scope_covers_both_paths_all_attempts_and_prior_terminal_tasks() -> None:
    # 直接执行生产选取 CTE 的 SQL 子集，兼容 SQLite 的聚合与 schema 名。
    start = wb.SQL.index("WITH fees")
    end = wb.SQL.index(", inputs AS")
    sql = wb.SQL[start:end].replace("finintel.", "").replace("bool_or(", "max(")
    sql = sql.replace("/* limit */", "100").replace("/* cohort */", "false")
    with closing(sqlite3.connect(":memory:")) as db:
        db.executescript("""
        CREATE TABLE tasks(id int,state text,control_reason text);
        CREATE TABLE task_attempts(id int,task_id int,state text);
        CREATE TABLE agent_runs(id int,task_attempt_id int);
        CREATE TABLE tool_calls(id int,agent_run_id int);
        CREATE TABLE usage_reservations(state text,agent_run_id int,tool_call_id int);
        INSERT INTO tasks VALUES (1,'SUCCESS',NULL),(2,'RUNNING',NULL),(3,'FAILED',NULL),
            (4,'SUCCESS',NULL),(5,'RETRY_WAITING','unknown_external_side_effect');
        INSERT INTO task_attempts VALUES(11,1,'SUCCEEDED'),(21,2,'LOST'),(22,2,'RUNNING'),
            (31,3,'FAILED'),(41,4,'SUCCEEDED');
        INSERT INTO agent_runs SELECT id*10,id FROM task_attempts;
        INSERT INTO tool_calls VALUES (9,210);
        INSERT INTO usage_reservations VALUES ('unknown',110,NULL),('submitted',NULL,9),
            ('reserved',220,NULL),('released',310,NULL),('settled',410,NULL),('unknown',NULL,NULL);
        """)
        selected = db.execute(sql + " SELECT id FROM selected ORDER BY id").fetchall()
        assert selected == [(1,), (2,), (5,)]
        rows = db.execute(sql + " SELECT * FROM fees ORDER BY task_id").fetchall()
        assert rows == [(None, 0, 0, 1, 1), (1, 0, 0, 1, 1), (2, 1, 1, 0, 1)]


@pytest.mark.parametrize("fault", ["tamper", "symlink", "hardlink", "permissions", "empty", "fifo"])
def test_invalid_baseline_never_reaches_docker(
    docker: Mock, capsys: pytest.CaptureFixture[str], tmp_path: Path, fault: str
) -> None:
    path = tmp_path / SECRET
    wb.save(path, snap(task(1)))
    if fault == "tamper":
        path.write_bytes(path.read_bytes().replace(b"QUEUED", b"SUCCESS"))
    elif fault == "symlink":
        link = tmp_path / "link"
        link.symlink_to(path)
        path = link
    elif fault == "hardlink":
        (tmp_path / "another").hardlink_to(path)
    elif fault == "permissions":
        path.chmod(0o644)
    elif fault == "fifo":
        path = tmp_path / "pipe"
        os.mkfifo(path)
    else:
        path.write_bytes(b"")
    result = run(capsys, "verify", "--baseline", str(path), code=3)
    assert result["status"] == "indeterminate"
    docker.assert_not_called()


@pytest.mark.parametrize("link", [True, False])
def test_never_overwrites_existing_baseline(
    docker: Mock, capsys: pytest.CaptureFixture[str], tmp_path: Path, link: bool
) -> None:
    original = tmp_path / SECRET
    original.write_text(SECRET)
    output = original
    if link:
        output = tmp_path / "new"
        output.symlink_to(original)
    docker.side_effect = [raw(snap())]
    run(capsys, "snapshot", "--output", str(output), code=3)
    assert original.read_text() == SECRET


@pytest.mark.parametrize(
    "fault", ["timeout", "bad_data", "bad_id", "extra", "repeated", "overflow", "target"]
)
def test_indeterminate_no_leak_no_file(
    docker: Mock,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    fault: str,
) -> None:
    valid = raw(snap(task(1)))
    payload: str | Exception = valid
    if fault == "timeout":
        payload = subprocess.TimeoutExpired([SECRET], 10, stderr=SECRET)
    elif fault == "bad_data":
        payload = SECRET
    elif fault == "bad_id":
        payload = valid.replace(task(1).id, "invalid');" + SECRET)
    elif fault == "extra":
        payload = valid.replace('"stage":', f'"secret":"{SECRET}","stage":')
    elif fault == "repeated":
        d = json.loads(valid)
        d["tasks"] *= 2
        d["total"] = 2
        payload = json.dumps(d)
    elif fault == "overflow":
        monkeypatch.setattr(wb, "LIMIT", 0)
    else:
        monkeypatch.setattr(gate, "target", Mock(side_effect=["a" * 12, "b" * 12]))
    docker.side_effect = [payload]
    path = tmp_path / SECRET
    result = run(capsys, "snapshot", "--output", str(path), code=3)
    assert result["status"] == "indeterminate"
    assert not path.exists()


def test_snapshot_from_different_target_cannot_be_used(
    docker: Mock, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = tmp_path / "before"
    wb.save(path, snap(task(1)))
    result = run(capsys, "verify", "--baseline", str(path), code=3)
    assert result["alerts"] == ["target_changed"]
    docker.assert_not_called()


def test_empty_baseline_observes_arrivals_and_time_still_must_move(
    docker: Mock, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = tmp_path / "before"
    docker.side_effect = [raw(snap()), raw(snap()), raw(snap(task(1, "SUCCESS", 1), minute=2))]
    run(capsys, "snapshot", "--output", str(path), code=0)
    report = run(capsys, "verify", "--baseline", str(path), code=3)
    assert report["alerts"] == ["inconsistent_clock"]
    done = run(capsys, "verify", "--baseline", str(path), code=0)
    assert done["new"]["success"] == 1
    assert "ARRAY[]::uuid[]" in docker.call_args.kwargs["query"]


def test_errors_not_reinterpreted_as_progress() -> None:
    base = snap(task(1))
    late = wb.report(snap(task(1), task(2, "SUCCESS", minute=-2), minute=2), base)
    assert "cohort_mismatch" in late["alerts"]
    silent = wb.report(snap(task(1), total=2, minute=2), base)
    assert "cohort_mismatch" in silent["alerts"]
    moved = wb.report(snap(task(1, "SUCCESS", stage=SUMMARY, updated_us=T + M), minute=2), base)
    assert "identity_mismatch" in moved["alerts"]
    assert moved["exit_code"] == 3


def test_no_longer_open_does_not_double_count_prior_settled_work() -> None:
    done = task(1, "SUCCESS")
    base = snap(replace(done, unknown=1))
    result = wb.report(snap(done, minute=5), base)
    assert result["exit_code"] == 0
    assert result["stages"][ASR]["throughput_per_min"] == 0


def test_no_heartbeat_or_placeholder_for_unknown_position() -> None:
    waiting = task(1, "WAITING_DEPENDENCY", stage=SUMMARY, sequence_no=None, start_ms=None)
    result = wb.report(snap(waiting, minute=11), snap(waiting))
    assert result["exit_code"] == 3
    assert "stalled_tasks" in result["alerts"]
    assert result["old"]["oldest_unfinished"]["sequence_no"] is None
    assert result["old"]["oldest_unfinished"]["start_ms"] is None


def test_bad_arguments_are_json_and_do_not_echo_secrets(
    docker: Mock, capsys: pytest.CaptureFixture[str]
) -> None:
    run(capsys, "verify", "--bas", SECRET, code=3)
    docker.assert_not_called()


def test_earliest_media_position_and_longest_wait_are_independent() -> None:
    late = task(3, minute=-5)
    early = task(1, minute=-1)
    base = snap(late, early)
    result = wb.report(snap(late, early, minute=1), base)
    old = result["stages"][ASR]["old"]
    assert old["oldest_unfinished"]["sequence_no"] == 3
    assert old["oldest_unfinished"]["age_s"] == 360
    assert old["earliest_position"]["sequence_no"] == 1
    assert old["earliest_position"]["start_ms"] == 1000
    assert old["earliest_position"]["age_s"] == 120


def test_redispatch_is_not_new_work_or_success() -> None:
    old = task(1, "RUNNING", dispatch_generation=1)
    resumed = replace(old, state="RETRY_WAITING", dispatch_generation=2, updated_us=T + M)
    base = snap(old)
    result = wb.report(snap(resumed, minute=1), base)
    assert result["exit_code"] == 2
    assert result["old"]["unfinished"] == 1
    stage = result["stages"][ASR]
    assert stage["new"]["total"] == 0
    assert stage["redispatched_old"] == 1
    assert stage["completed"] == 0
    completed = replace(resumed, state="SUCCESS", updated_us=T + 2 * M)
    result = wb.report(snap(completed, minute=2), base)
    assert result["exit_code"] == 0
    assert result["stages"][ASR]["completed"] == 1


@pytest.mark.parametrize(
    "changes",
    [{"stage": SUMMARY}, {"sequence_no": 7}, {"start_ms": 99}, {"dispatch_generation": 1}],
)
def test_original_identity_cannot_regress(changes: wb.Json) -> None:
    first = task(1, dispatch_generation=2)
    second = task(2, stage=SUMMARY)
    moved = replace(first, state="SUCCESS", updated_us=T + M, **changes)
    result = wb.report(snap(moved, second, minute=2), snap(first, second))
    assert result["exit_code"] == 3
    assert result["alerts"] == ["identity_mismatch"]
    assert result["stages"][SUMMARY]["old"]["missing"] == 0
    assert result["stages"][ASR]["old"]["total"] == 1


def test_unattributed_fee_disappearing_does_not_prove_resolution() -> None:
    base = replace(snap(), orphan_fees=1)
    observed = wb.report(snap(minute=1), base)
    assert observed["exit_code"] == 3
    assert observed["alerts"] == ["unverified_baseline_reservations"]


def test_unknown_earlier_attempt_blocks_even_if_current_attempt_runs() -> None:
    old = task(1, "RUNNING", submitted=1, hold=True)
    result = wb.report(snap(old, minute=1), snap(old))
    assert result["old"]["reconciliation_required"] == 1
    assert result["exit_code"] == 3


@pytest.mark.parametrize(
    "pending",
    [{"unknown": 1}, {"hold": True}, {"submitted": 1}, {"reserved": 1}],
)
def test_missing_task_preserves_unverified_fee_warning_after_same_size_replacement(
    pending: wb.Json,
) -> None:
    # 前后均为两行。新任务在基线时刻创建，与失踪任务的分片位置也相同。
    first = task(10, "RUNNING", **pending)
    second = task(11, stage=SUMMARY)
    base = snap(first, second)
    replacement = replace(
        first,
        id=task(20).id,
        state="SUCCESS",
        created_us=T,
        updated_us=T + M,
        reserved=0,
        submitted=0,
        unknown=0,
        hold=False,
    )
    result = wb.report(
        snap(replacement, replace(second, state="SUCCESS", updated_us=T + M), minute=2), base
    )
    assert result["exit_code"] == 3
    assert result["old"]["missing"] == 1
    assert result["new"]["success"] == 1
    assert "unverified_baseline_reservations" in result["alerts"]
    assert result["old"]["missing_with_unverified_fees"] == 1
    assert result["stages"][ASR]["old"]["missing_with_unverified_fees"] == 1
    assert result["stages"][SUMMARY]["old"]["missing_with_unverified_fees"] == 0
    assert result["new"]["missing_with_unverified_fees"] == 0
    # 不能把失踪前的费用数量当成新的观测值。
    assert sum(result["old"]["reservations"].values()) == 0


@pytest.mark.parametrize("offset_us", [0, -1])
def test_success_with_nonadvancing_snapshot_clock_is_indeterminate(
    docker: Mock, capsys: pytest.CaptureFixture[str], tmp_path: Path, offset_us: int
) -> None:
    path = tmp_path / "before"
    prior = task(1, "RUNNING")
    when = T + offset_us
    done = replace(prior, state="SUCCESS", updated_us=when)
    docker.side_effect = [raw(snap(prior)), raw(replace(snap(done), at_us=when))]
    run(capsys, "snapshot", "--output", str(path), code=0)
    result = run(capsys, "verify", "--baseline", str(path), code=3)
    assert result["status"] == "indeterminate"
    assert result["alerts"] == ["inconsistent_clock"]


def test_empty_batch_with_simultaneous_arrivals_tracks_each_stage_and_unknown_fees(
    docker: Mock, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    path = tmp_path / "before"
    transcribed = task(1, "SUCCESS", 0)
    writing = task(2, "RUNNING", 0, stage=SUMMARY, submitted=1)
    uncertain = replace(writing, state="SUCCESS", updated_us=T + 2 * M, submitted=0, unknown=1)
    docker.side_effect = [
        raw(snap()),
        raw(snap(transcribed, writing, minute=1)),
        raw(snap(transcribed, uncertain, minute=2)),
    ]
    run(capsys, "snapshot", "--output", str(path), code=0)
    verify = ["verify", "--baseline", str(path)]
    waiting = run(capsys, *verify, code=2)
    assert "t.created_at >= " in docker.call_args.kwargs["query"]
    assert waiting["old"]["total"] == 0
    assert waiting["new"]["total"] == 2
    assert waiting["stages"][ASR]["completed"] == 1
    assert waiting["stages"][SUMMARY]["new"]["unfinished"] == 1
    unresolved = run(capsys, *verify, code=3)
    assert unresolved["new"]["success"] == 2
    assert unresolved["stages"][SUMMARY]["new"]["reconciliation_required"] == 1
    assert "reconciliation_required" in unresolved["alerts"]


def test_new_and_resumed_work_progress_together_across_stages() -> None:
    asr = task(1, "RUNNING", dispatch_generation=1)
    summary = task(2, stage=SUMMARY)
    base = snap(asr, summary)
    resumed = replace(asr, dispatch_generation=2, updated_us=T + M)
    written = replace(summary, state="SUCCESS", updated_us=T + M)
    incoming = [task(3, "SUCCESS", 1), task(4, "SUCCESS", 1, stage=SUMMARY), task(5, "RUNNING", 2)]
    midway = wb.report(snap(resumed, written, *incoming, minute=2), base)
    assert midway["exit_code"] == 2
    assert midway["stages"][ASR]["redispatched_old"] == 1
    assert midway["stages"][ASR]["completed"] == 1
    assert midway["stages"][SUMMARY]["completed"] == 2
    done = replace(resumed, state="SUCCESS", updated_us=T + 3 * M)
    result = wb.report(snap(*incoming, written, done, minute=4), base)
    assert result["exit_code"] == 0
    assert result["old"]["success"] == 2
    assert result["new"]["unfinished"] == 1
    assert result["new"]["success"] == 2
    for stage, arrivals, growth in [(ASR, 0.5, 0), (SUMMARY, 0.25, -0.25)]:
        stats = result["stages"][stage]
        assert stats["throughput_per_min"] == 0.5
        assert stats["arrivals_per_min"] == arrivals
        assert stats["growth_per_min"] == growth


def test_matching_totals_cannot_hide_every_original_id_missing_from_observation() -> None:
    # 总表增量与新建数一致，但观测结果漏掉了全部旧 ID，两个阶段的行数均不变。
    base = snap(task(1), task(2, stage=SUMMARY), total=12)
    after = snap(task(3, "SUCCESS", 0), task(4, "SUCCESS", 0, stage=SUMMARY), minute=1, total=14)
    result = wb.report(after, base)
    assert result["exit_code"] == 3
    assert result["alerts"] == ["missing_tasks"]
    assert result["old"]["missing"] == result["new"]["success"] == 2
    for stage in (ASR, SUMMARY):
        assert result["stages"][stage]["old"]["missing"] == 1
        assert result["stages"][stage]["old"]["success"] == 0


@pytest.mark.parametrize("state", ["PENDING", "QUEUED", "RETRY_WAITING", "WAITING_DEPENDENCY"])
def test_deferred_work_stays_unfinished_until_due(state: str, tmp_path: Path) -> None:
    deferred = task(1, state, minute=-60, available_us=T + 15 * M)
    path = tmp_path / "before.json"
    wb.save(path, snap(deferred))
    before = wb.load(path)
    assert wb.report(before) == wb.report(snap(deferred))
    for minute in (10, 15, 24):
        report = wb.report(snap(deferred, minute=minute), before)
        assert report["exit_code"] == 2
        assert report["alerts"] == []
        assert report["old"]["unfinished"] == 1
        old = report["stages"][ASR]["old"]
        assert old["future_waiting"] == int(minute < 15)
        due = int(minute >= 15 and state != "WAITING_DEPENDENCY")
        assert old["due_waiting"] == due
        if due:
            assert old["oldest_due"]["due_wait_s"] == (minute - 15) * 60
        else:
            assert old["oldest_due"] is None
    late = wb.report(snap(deferred, minute=25), before)
    assert late["exit_code"] == 3
    assert late["alerts"] == ["old_batch_not_draining", "stalled_tasks"]


def test_due_order_and_earliest_media_are_independent_of_creation_order() -> None:
    early = task(1, "PENDING", minute=-20, available_us=T - M)
    later = task(2, "RETRY_WAITING", minute=-10, available_us=T - 4 * M)
    first = task(3, minute=-30, available_us=T + M)
    held = task(4, minute=-40, available_us=T - 40 * M, hold=True)
    stats = wb.report(snap(first, early, later, held))["old"]
    assert (stats["unfinished"], stats["due_waiting"], stats["future_waiting"]) == (4, 2, 1)
    assert stats["oldest_unfinished"]["sequence_no"] == 4
    assert stats["oldest_due"]["sequence_no"] == 2
    assert stats["oldest_due"]["due_wait_s"] == 240
    assert stats["earliest_position"]["sequence_no"] == 1


def test_not_yet_due_arrivals_are_not_sustained_overload() -> None:
    items = [task(i, "PENDING", minute=i, available_us=T + 30 * M) for i in (2, 3, 6, 7)]
    result = wb.report(snap(*items, minute=10), snap())
    assert result["new"]["future_waiting"] == 4
    assert result["stages"][ASR]["backlog_delta"] == 4
    assert result["alerts"] == []
    assert result["exit_code"] == 2


@pytest.mark.parametrize("change", [{"control": "paused"}, {"unknown": 1}, {"lease_error": True}])
def test_future_schedule_never_bypasses_controls_fees_or_leases(change: wb.Json) -> None:
    item = task(1, "RETRY_WAITING", available_us=T + 20 * M, **change)
    report = wb.report(snap(item, minute=12), snap(item))
    assert report["exit_code"] == 3
    assert {"blocked", "reconciliation_required", "lease_errors"}.intersection(report["alerts"])
    assert report["old"]["oldest_due"] is None


def test_legacy_snapshot_without_available_time_still_blocks_stalled_work(tmp_path: Path) -> None:
    data: wb.Json = {"version": 1, **asdict(snap(task(1)))}
    data["tasks"][0].pop("available_us", None)
    data["sha256"] = hashlib.sha256(wb.encode(data)).hexdigest()
    path = tmp_path / "v1.json"
    path.write_bytes(wb.encode(data))
    path.chmod(0o600)
    before = wb.load(path)
    assert wb.report(before)["old"]["oldest_due"] is None
    assert "stalled_tasks" in wb.report(snap(task(1), minute=11), before)["alerts"]


def test_later_arrival_still_waits_when_a_peer_has_completed() -> None:
    finished = task(1, "SUCCESS", minute=1)
    delayed = task(2, "RETRY_WAITING", minute=2, available_us=T + 30 * M)
    result = wb.report(snap(finished, delayed, minute=15), snap())
    assert result["alerts"] == []
    assert result["exit_code"] == 2
    assert result["new"]["future_waiting"] == 1


def test_delay_cannot_hide_stale_running_or_expired_peer() -> None:
    future = task(1, "RETRY_WAITING", available_us=T + 20 * M)
    running = task(2, "RUNNING", available_us=T + 20 * M)
    peer = task(3, "QUEUED", available_us=T)
    for other in (running, peer):
        result = wb.report(snap(future, other, minute=10), snap(future, other))
        assert result["exit_code"] == 3
        assert result["old"]["future_waiting"] == 1
        assert result["alerts"] == ["old_batch_not_draining", "stalled_tasks"]


@pytest.mark.parametrize("value", [True, -1, 0, "late", 2**53])
def test_invalid_ready_time_fails_closed(value: object) -> None:
    with pytest.raises(wb.Invalid):
        task(1, available_us=value)
