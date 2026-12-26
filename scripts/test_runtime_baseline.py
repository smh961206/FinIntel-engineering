"""CPU 采样离线回归，仅使用内存中的 Docker 和 PostgreSQL 输出。"""

import json
import subprocess
from typing import Any
from unittest.mock import patch

import pytest
import runtime_baseline as perf


def point(seconds: int) -> dict[str, Any]:
    return {
        "epoch": seconds,
        "commits": seconds * 12,
        "monitored": 3,
        "scheduled_cursors": 5,
        **dict.fromkeys(perf.LOAD, 0),
        "reset": None,
        "tables": {
            "finintel.media_blobs": [1, seconds * 2, seconds * 100, 0, 0],
            "finintel.task_attempts": [2, 1, 123, 8, 9],
            "finintel.recording_runs": [3, 0, 0, 0, 0],
            "procrastinate.procrastinate_jobs": [4, 0, 0, 0, 0],
        },
        "statements": None,
    }


def summarize(*points: dict[str, Any]) -> dict[str, Any]:
    return perf.report(list(points), [{"api": (5.0, 9)}] * len(points), [4] * len(points))


def pulse(
    at: str = "2026-12-26T20:12:10.300+08:00",
    role: str = "worker",
    /,
    started: int = 815,
    **counts: object,
) -> str:
    return json.dumps(
        {
            "role": role,
            "at": at,
            "secret": "sensitive",
            "activity": {"started_ns": started, "counts": counts, "private": "sensitive"},
        }
    )


def test_fixed_window_without_business_tasks() -> None:
    ids = {name: f"{n:012x}" for n, name in enumerate(sorted(perf.SERVICES))}
    inventory = "\n".join(f"{key} {name}" for name, key in ids.items())
    cpu = "\n".join(
        f"{key} 0.50% 512KiB / 4GiB" if name != "db" else f"{key} 120.5% 1.5GiB / 4GiB"
        for name, key in ids.items()
    )
    top = "PID COMMAND\n1 python\n2 chrome\n3 chromium\n4 headless_shell\n"
    with (
        patch.object(perf, "target", return_value=ids["db"]),
        patch("runtime_baseline.time.sleep") as sleep,
        patch.object(
            perf,
            "docker",
            side_effect=[
                inventory,
                cpu,
                top,
                "null\n" + json.dumps(point(50)),
                pulse(**{"scan.holds.calls": 10}),
                '{"role":"scheduler","at":"2026-12-26T12:12:10Z"}',
                pulse("2026-12-26T12:12:10Z", "api", requests=4),
                pulse("2026-12-26T12:12:09Z", "collector", polls=4),
                cpu,
                top,
                "null\n" + json.dumps(point(55)),
                cpu,
                top,
                "null\n" + json.dumps(point(60)),
                pulse("2026-12-26T12:12:19.5Z", **{"scan.holds.calls": 12, "scan.holds.us": 132}),
                subprocess.CalledProcessError(1, "sensitive"),
                pulse("2026-12-26T12:12:20Z", "api", requests=12),
                pulse("2026-12-26T12:12:18Z", "collector", polls=5),
                inventory,
            ],
        ) as docker,
    ):
        result = perf.sample(3, 5)
        assert sleep.call_count == 2
        assert result["service_activity"] == {
            "worker": {
                "status": "ok",
                "elapsed_s": 9.2,
                "counts": {"scan.holds.calls": 2, "scan.holds.us": 132},
            },
            "scheduler": {"status": "unknown", "elapsed_s": None, "counts": None},
            "api": {"status": "ok", "elapsed_s": 10, "counts": {"requests": 8}},
            "collector": {"status": "ok", "elapsed_s": 9, "counts": {"polls": 1}},
        }
        assert "sensitive" not in json.dumps(result)
        assert [c.args for c in docker.call_args_list if "cat" in c.args] == [
            ("exec", ids["worker"], "cat", "/tmp/finintel-heartbeat.json"),
            ("exec", ids["scheduler"], "cat", "/tmp/finintel-heartbeat.json"),
            ("exec", ids["api"], "cat", "/tmp/finintel-activity.json"),
            ("exec", ids["collector"], "cat", "/tmp/finintel-activity.json"),
        ] * 2
        assert result["activity"] == "no_work_observed"
        assert result["peak"]["monitored"] == 3
        assert result["peak"]["scheduled_cursors"] == 5
        assert result["elapsed_s"] == 10
        assert result["commits"] == 120
        assert result["commits_per_s"] == 12
        assert result["seq_scans"] == [{"table": "finintel.media_blobs", "rows": 1000, "scans": 20}]
        assert result["pg_stat_statements"] == {"status": "unavailable", "top": None}
        assert result["cpu_total_pct"]["mean"] == 124.5
        assert result["services"]["db"]["memory_mib"]["max"] == 1536
        assert result["services"]["api"]["memory_mib"]["mean"] == 0.5
        assert result["chromium_processes"]["max"] == 3
        sql = docker.call_args_list[3].kwargs["query"]
        assert sql.startswith("BEGIN READ ONLY;")
        assert "statement_timeout" in sql
        assert "lock_timeout" in sql
        assert "pg_stat_statements(false)" in sql
        assert "SET LOCAL ROLE finintel_app" in sql
        assert "a.live_enabled AND c.active AND c.archived_at IS NULL" in sql
        assert "cpu_time" not in result


def test_cpu_time_normalizes_each_service_by_its_own_elapsed_time() -> None:
    ids = {"worker": "a", "scheduler": "b"}
    with (
        patch.object(
            perf,
            "docker",
            side_effect=[
                "time1\ntime2",
                "usage_usec 2000000\nuser_usec 1000000",
                "usage_usec 123",
                "time1\ntime2",
                "usage_usec 17000000",
                "usage_usec 2000123",
            ],
        ),
        patch("runtime_baseline.time.monotonic", side_effect=[0, 2, 2, 4, 10, 12, 22, 24]),
    ):
        assert perf.cpu_window(perf.cpu_times(ids), perf.cpu_times(ids)) == {
            "total_pct": 160,
            "services": {
                "worker": {"cpu_pct": 150, "elapsed_s": 10},
                "scheduler": {"cpu_pct": 10, "elapsed_s": 20},
            },
        }


def test_cpu_time_rejects_missing_restarted_or_reset_readings() -> None:
    original = {"api": perf.CPUTime("start", 5, 5)}
    for last in (perf.CPUTime("restart", 10, 8), perf.CPUTime("start", 10, 3), original["api"]):
        with pytest.raises(ValueError, match="重启"):
            perf.cpu_window(original, {"api": last})
    with pytest.raises(ValueError, match="不完整"):
        perf.cpu_window(original, {})
    with (
        patch.object(perf, "docker", side_effect=["start", "user_usec 123"]),
        pytest.raises(ValueError, match="缺少"),
    ):
        perf.cpu_times({"api": "container"})


@pytest.mark.parametrize(
    "last",
    [
        pulse(ticks=5),
        pulse("2026-12-26T12:12:09Z", ticks=6),
        pulse("2026-12-26T12:12:15Z", started=816, ticks=10),
        pulse("2026-12-26T12:12:15Z", ticks=3),
        pulse("2026-12-26T12:12:15Z", other=4),
    ],
)
def test_no_delta_after_restart_stale_heartbeat_or_counter_loss(last: str) -> None:
    with patch.object(perf, "docker", side_effect=[pulse(ticks=4), last]):
        before = perf.read_activity("fixture", "worker")
        after = perf.read_activity("fixture", "worker")
    assert before is not None
    assert after is not None
    assert perf.activity_delta(before, after) == {
        "status": "unknown",
        "counts": None,
        "elapsed_s": None,
    }


@pytest.mark.parametrize(
    "payload",
    [
        "not-json",
        "{}",
        "null",
        pulse("2026-12-26T12:12:09"),
        pulse(started=True),
        pulse(**{"invalid key": 2}),
        pulse(ticks=-1),
        pulse(ticks=True),
        pulse(ticks="sensitive"),
    ],
)
def test_optional_heartbeat_is_strict_and_private(payload: str) -> None:
    with patch.object(perf, "docker", return_value=payload):
        assert perf.read_activity("fixture", "worker") is None


@pytest.mark.parametrize("role", ["api", "collector"])
def test_missing_or_mismatched_activity_file_never_tries_another_path(role: str) -> None:
    with patch.object(
        perf, "docker", side_effect=[subprocess.CalledProcessError(1, "cat"), pulse()]
    ) as read:
        assert perf.read_activity("fixture", role) is None
        assert perf.read_activity("fixture", role) is None
        assert [call.args for call in read.call_args_list] == [
            ("exec", "fixture", "cat", "/tmp/finintel-activity.json")
        ] * 2


def test_unregistered_service_cannot_read_any_file() -> None:
    with patch.object(perf, "docker") as read:
        assert perf.read_activity("fixture", "web") is None
        read.assert_not_called()


def test_nearest_rank_and_totals_are_computed_from_each_observation() -> None:
    values = [*range(1, 20), 100]
    rows = [{"api": (i, 1.0), "db": (100 - i, 2.0)} for i in values]
    report = perf.report([point(i) for i in values], rows, values)
    assert report["services"]["api"]["cpu_pct"] == {"mean": 14.5, "p95": 19, "max": 100}
    assert report["cpu_total_pct"]["max"] == 100


@pytest.mark.parametrize("field", perf.LOAD)
def test_intermittent_work_is_not_ignored(field: str) -> None:
    busy = {**point(10), field: 1}
    assert summarize(point(5), busy, point(15))["activity"] == "work_observed"


def test_short_task_between_samples() -> None:
    after = point(10)
    after["tables"]["finintel.task_attempts"][3] += 1
    assert summarize(point(5), after)["activity"] == "work_observed"


def test_db_reset_and_lost_intermediate_counters_invalidate_window() -> None:
    invalid_snapshots: list[dict[str, Any]] = [
        {"reset": "2026-12-22"},
        {"tables": {}},
        {"commits": 0},
        {"epoch": 4},
    ]
    for bad in invalid_snapshots:
        with pytest.raises(ValueError, match="统计"):
            summarize(point(5), {**point(10), **bad}, point(15))
    with pytest.raises(ValueError, match="业务表统计"):
        summarize({**point(5), "tables": {}}, {**point(10), "tables": {}})
    for bad_row in [[1, 0, 1001, 0, 0], [5, 30, 1010, 0, 0], [1, 10, 500]]:
        invalid = point(10)
        invalid["tables"]["finintel.media_blobs"] = bad_row
        with pytest.raises(ValueError, match="表统计"):
            summarize(point(5), invalid, point(15))


def test_statements_rank_increments_only_and_discard_raw_data() -> None:
    before = {"reset": 1, "evictions": 0, "values": {"-1": [40, 100, 700]}}
    after = {**before, "values": {"-1": [45, 114, 900], "2": [1, 15.99, 10]}, "query": "secret"}
    assert perf.statements(before, after) == {
        "status": "ok",
        "top": [
            {"queryid": "2", "calls": 1, "exec_ms": 15.99, "blocks": 10},
            {"queryid": "-1", "calls": 5, "exec_ms": 14, "blocks": 200},
        ],
    }
    invalid_stats: list[dict[str, Any]] = [
        {"reset": 2},
        {"evictions": 1},
        {"values": {}},
        {"values": {"-1": [1, 1, 1]}},
    ]
    for bad in invalid_stats:
        assert perf.statements(before, {**after, **bad})["top"] is None


@pytest.mark.parametrize("rows", ["", "api -- -- / --", "db 2.3% 95.6MiB / 1GiB"])
def test_resources_cannot_turn_missing_readings_into_zero(rows: str) -> None:
    with patch.object(perf, "docker", return_value=rows), pytest.raises(ValueError, match="容器"):
        perf.resources({"api": "api"})


def test_replacement_during_measurement() -> None:
    ids = dict.fromkeys(perf.SERVICES, "old")
    with (
        patch.object(perf, "inventory", side_effect=[ids, {**ids, "db": "new"}]),
        patch.object(perf, "read_activity"),
        patch.object(perf, "resources"),
        patch.object(perf, "chromium_count"),
        patch.object(perf, "snapshot"),
        patch("runtime_baseline.time.sleep"),
        pytest.raises(ValueError, match="替换"),
    ):
        perf.sample(2, 3)


def test_command_failure_redacted(capsys: pytest.CaptureFixture[str]) -> None:
    with (
        patch("sys.argv", ["fixture"]),
        patch.object(
            perf,
            "target",
            side_effect=subprocess.CalledProcessError(
                1, ["docker", "top", "sensitive"], output="sensitive", stderr="sensitive"
            ),
        ),
    ):
        assert perf.main() == 2
        captured = capsys.readouterr()
        assert json.loads(captured.out)["status"] == "incomplete"
        assert json.loads(captured.out)["step"] == "top"
        assert "sensitive" not in captured.out + captured.err
