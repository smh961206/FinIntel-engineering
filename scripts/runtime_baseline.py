"""只读采样本机 finintel-demo，输出 JSON。须用相同样本数、间隔和负载对照。"""

import argparse
import itertools
import json
import math
import re
import subprocess
import time
from datetime import UTC, datetime
from statistics import mean
from typing import Any, NamedTuple

from check_live_recovery import PROJECT, docker, target

SERVICES = {
    "api",
    "worker",
    "batch-worker-1",
    "batch-worker-2",
    "collector",
    "scheduler",
    "web",
    "db",
    "auth-egress",
}
LOAD = ("queued", "executing", "attempts", "outbox_due", "live", "recording")
ACTIVITY_FILES = {
    "worker": "/tmp/finintel-heartbeat.json",
    "scheduler": "/tmp/finintel-heartbeat.json",
    "api": "/tmp/finintel-activity.json",
    "collector": "/tmp/finintel-activity.json",
}
BUSINESS_TABLES = {
    "finintel.task_attempts",
    "finintel.recording_runs",
    "procrastinate.procrastinate_jobs",
}
# 限本库业务角色，showtext=false。没有预加载、安装或开启该扩展时明确返回 null。
# 只在窗口两端取语句统计，按 queryid 聚合不同角色/嵌套层。全程不安装、不重置。
STATEMENTS = r"""
SELECT to_regprocedure('public.pg_stat_statements(boolean)') IS NOT NULL
   AND to_regclass('public.pg_stat_statements_info') IS NOT NULL
   AND coalesce(current_setting('pg_stat_statements.track', true),'none') <> 'none'
   AS tracked \gset
\if :tracked
SELECT jsonb_build_object('reset', stats_reset, 'evictions', dealloc, 'values',
    (SELECT coalesce(jsonb_object_agg(queryid, jsonb_build_array(calls, ms, blocks)), '{}')
       FROM (SELECT queryid, sum(calls) calls, sum(total_exec_time) ms,
                    sum(shared_blks_hit + shared_blks_read) blocks
             FROM public.pg_stat_statements(false)
             WHERE dbid=(SELECT oid FROM pg_database WHERE datname=current_database())
               AND userid IN ('finintel_app'::regrole, 'finintel_collector'::regrole)
               AND queryid IS NOT NULL GROUP BY queryid) s))
FROM public.pg_stat_statements_info;
\else
SELECT 'null';
\endif
"""
SNAPSHOT = """
SET LOCAL ROLE finintel_app;
SELECT jsonb_build_object(
 'epoch', extract(epoch FROM clock_timestamp()), 'commits', xact_commit,
 'reset', jsonb_build_array(stats_reset, pg_postmaster_start_time()),
 'queued', (SELECT count(*) FROM procrastinate.procrastinate_jobs WHERE status='todo'),
 'executing', (SELECT count(*) FROM procrastinate.procrastinate_jobs WHERE status='doing'),
 'attempts', (SELECT count(*) FROM finintel.task_attempts WHERE state='RUNNING'),
 'outbox_due', (SELECT count(*) FROM finintel.outbox
                WHERE published_at IS NULL AND available_at <= now()),
 'live', (SELECT count(*) FROM finintel.live_sessions
          WHERE state IN ('ACTIVE','SUSPECT_END','FINALIZING')),
 'recording', (SELECT count(*) FROM finintel.recording_runs WHERE ended_at IS NULL),
 'scheduled_cursors', (SELECT count(*) FROM finintel.monitor_cursors
               WHERE kind='live' AND next_poll_at IS NOT NULL),
 'monitored', (SELECT count(*) FROM finintel.platform_accounts a
               JOIN finintel.creators c ON c.id=a.creator_id
               WHERE a.live_enabled AND c.active AND c.archived_at IS NULL),
 'tables', (SELECT jsonb_object_agg(schemaname || '.' || relname,
     jsonb_build_array(relid::bigint, seq_scan, seq_tup_read, n_tup_ins, n_tup_upd))
     FROM pg_stat_user_tables WHERE schemaname IN ('finintel','procrastinate')))
FROM pg_stat_database WHERE datname=current_database() AND current_setting('track_counts')='on';
COMMIT;
"""


def inventory() -> dict[str, str]:
    db = target()  # 同录制核验工具，仅接受本机 Unix socket 和唯一目标。
    rows = docker(
        "ps",
        "--filter",
        f"label=com.docker.compose.project={PROJECT}",
        "--filter",
        "health=healthy",
        "--format",
        '{{.ID}} {{.Label "com.docker.compose.service"}}',
    )
    found: dict[str, str] = {}
    for row in rows.splitlines():
        key, name = row.split()
        if name in SERVICES:
            if name in found or not re.fullmatch("[a-f0-9]{12}", key):
                raise ValueError("目标不唯一")
            found[name] = key
    if found.keys() != SERVICES or found["db"] != db:
        raise ValueError("目标缺失或发生替换")
    return found


def snapshot(db: str, endpoint: bool) -> dict[str, Any]:
    query = (
        "BEGIN READ ONLY; SET LOCAL lock_timeout='300ms'; SET LOCAL statement_timeout='2s';\n"
        + (STATEMENTS if endpoint else "SELECT 'null';\n")
        + SNAPSHOT
    )
    statements, row = docker(
        "exec",
        "-i",
        db,
        "psql",
        "-XwAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-U",
        "postgres",
        "-d",
        "finintel",
        query=query,
    ).splitlines()
    data: dict[str, Any] = json.loads(row)
    data["statements"] = json.loads(statements)
    return data


def chromium_count(container: str) -> int:
    rows = docker("top", container, "-eo", "pid,comm").splitlines()
    if len(rows) < 2 or "PID" not in rows[0].split():
        raise ValueError("缺少进程信息")
    return sum(
        row.split(maxsplit=1)[1].startswith(("chrome", "chromium", "headless_shell"))
        for row in rows[1:]
    )


class Activity(NamedTuple):
    started_ns: int
    at: datetime
    counts: dict[str, int]


def read_activity(container: str, role: str) -> Activity | None:
    """只保留计算差值必需的三个字段，旧版及缺失的可选信息不影响基础采样。"""
    try:
        payload = json.loads(docker("exec", container, "cat", ACTIVITY_FILES[role]))
        if payload["role"] != role:
            return None
        at = datetime.fromisoformat(payload["at"])
        activity = payload["activity"]
        started, counts = activity["started_ns"], activity["counts"]
        if (
            at.tzinfo is None
            or type(started) is not int
            or started <= 0
            or not isinstance(counts, dict)
            or any(
                not re.fullmatch(r"[a-z0-9_.-]+", key) or type(value) is not int or value < 0
                for key, value in counts.items()
            )
        ):
            return None
        return Activity(started, at.astimezone(UTC), counts)
    except (OSError, subprocess.SubprocessError, ValueError, TypeError, KeyError, OverflowError):
        return None


def activity_delta(first: Activity | None, last: Activity | None) -> dict[str, Any]:
    if (
        first is None
        or last is None
        or first.started_ns != last.started_ns
        or last.at <= first.at
        or any(last.counts.get(key, -1) < value for key, value in first.counts.items())
    ):
        return {"status": "unknown", "elapsed_s": None, "counts": None}
    return {
        "status": "ok",
        "elapsed_s": (last.at - first.at).total_seconds(),
        "counts": {key: value - first.counts.get(key, 0) for key, value in last.counts.items()},
    }


def resources(ids: dict[str, str]) -> dict[str, tuple[float, float]]:
    lines = docker(
        "stats",
        "--no-stream",
        "--format",
        "{{.ID}} {{.CPUPerc}} {{.MemUsage}}",
        *ids.values(),
    )
    samples = {}
    for line in lines.splitlines():
        stat, _, _limit = line.partition("/")
        key, cpu, mem = stat.split()
        measured = re.fullmatch(r"(\d+(?:\.\d+)?)([KMGT]?i?B)", mem)
        if not measured or not re.fullmatch(r"\d+(?:\.\d+)?%", cpu) or key in samples:
            raise ValueError("容器采样不完整")
        unit = measured[2]
        factor = (1024 if "i" in unit else 1000) ** "BKMGT".index(unit[0])
        samples[key] = float(cpu[:-1]), float(measured[1]) * factor / 1024**2
    if samples.keys() != set(ids.values()):
        raise ValueError("容器列表有变化")
    return {name: samples[key] for name, key in ids.items()}


def distribution(values: list[float]) -> dict[str, float]:
    """P95 用最近秩，小于 20 个样本时等于峰值。"""
    return {
        "mean": round(mean(values), 3),
        "p95": round(sorted(values)[math.ceil(0.95 * len(values)) - 1], 3),
        "max": round(max(values), 3),
    }


class CPUTime(NamedTuple):
    started: str
    at: float
    usec: int


def cpu_times(ids: dict[str, str]) -> dict[str, CPUTime]:
    """每个容器只在窗口首尾读取 cgroup v2 累计值。核对相同 ID 的进程重启。"""
    started = docker("inspect", "--format", "{{.State.StartedAt}}", *ids.values()).splitlines()
    result = {}
    for (name, container), stamp in zip(ids.items(), started, strict=True):
        begin = time.monotonic()
        raw = docker("exec", container, "cat", "/sys/fs/cgroup/cpu.stat")
        at = (begin + time.monotonic()) / 2
        match = re.search(r"^usage_usec ([0-9]+)$", raw, re.MULTILINE)
        if not match or not stamp:
            raise ValueError("容器缺少累计 CPU 用时")
        result[name] = CPUTime(stamp, at, int(match[1]))
    return result


def cpu_window(first: dict[str, CPUTime], last: dict[str, CPUTime]) -> dict[str, Any]:
    if first.keys() != last.keys() or not first:
        raise ValueError("累计 CPU 样本不完整")
    roles = {}
    total = 0.0
    for name, prev in first.items():
        end = last[name]
        elapsed = end.at - prev.at
        if end.started != prev.started or elapsed <= 0 or end.usec < prev.usec:
            raise ValueError("容器重启或 CPU 计数重置")
        pct = (end.usec - prev.usec) / (10_000 * elapsed)
        total += pct
        roles[name] = {"elapsed_s": round(elapsed, 3), "cpu_pct": round(pct, 3)}
    return {"total_pct": round(total, 3), "services": roles}


def statements(first: Any, last: Any) -> dict[str, Any]:
    if first is None or last is None:
        return {"status": "unavailable", "top": None}
    if first["reset"] != last["reset"] or first["evictions"] != last["evictions"]:
        return {"status": "reset_or_evicted", "top": None}
    src, dst = first["values"], last["values"]
    if not src.keys() <= dst.keys():
        return {"status": "missing", "top": None}
    rows = []
    for key, after in dst.items():
        if not re.fullmatch("-?[0-9]+", key):
            raise ValueError("语句编号异常")
        calls, ms, blocks = [b - a for a, b in zip(src.get(key, (0, 0, 0)), after, strict=True)]
        if min(calls, ms, blocks) < 0:
            return {"status": "reset", "top": None}
        if calls:
            rows.append({"queryid": key, "calls": calls, "exec_ms": round(ms, 3), "blocks": blocks})
    return {"status": "ok", "top": sorted(rows, key=lambda r: -float(r["exec_ms"]))[:15]}


def report(
    snapshots: list[dict[str, Any]],
    stats: list[dict[str, tuple[float, float]]],
    browsers: list[int],
) -> dict[str, Any]:
    if len(stats) != len(snapshots) or len(browsers) != len(stats) or len(stats) < 2:
        raise ValueError("样本数不完整")
    return {
        **database_window(snapshots),
        "chromium_processes": distribution([float(n) for n in browsers]),
        "services": {
            name: {
                "cpu_pct": distribution([row[name][0] for row in stats]),
                "memory_mib": distribution([row[name][1] for row in stats]),
            }
            for name in sorted(stats[0])
        },
        "cpu_total_pct": distribution([sum(cpu for cpu, _ in row.values()) for row in stats]),
    }


def database_window(snapshots: list[dict[str, Any]]) -> dict[str, Any]:
    """手工复测和持续观测共用同一增量与重置判定。"""
    if len(snapshots) < 2:
        raise ValueError("样本数不完整")
    first, last = snapshots[0], snapshots[-1]
    if not first["tables"].keys() >= BUSINESS_TABLES:
        raise ValueError("缺少业务表统计")
    active = False
    for before, after in itertools.pairwise(snapshots):
        if (
            before["reset"] != after["reset"]
            or before["epoch"] >= after["epoch"]
            or before["commits"] > after["commits"]
            or before["tables"].keys() != after["tables"].keys()
        ):
            raise ValueError("数据库统计重置或表变化")
        for key, row in after["tables"].items():
            prev = before["tables"][key]
            if (
                len(row) != 5
                or row[0] != prev[0]
                or any(b < a for a, b in zip(prev, row, strict=True))
            ):
                raise ValueError("表统计重置")
            if key in BUSINESS_TABLES and prev[3:] != row[3:]:
                active = True  # 捕获两次点采样之间启动又结束的短任务。
    scans = []
    for key, row in last["tables"].items():
        if not re.fullmatch(r"(finintel|procrastinate)\.[a-z_0-9]+", key):
            raise ValueError("表名异常")
        prev = first["tables"][key]
        if row[1:3] != prev[1:3]:
            scans.append({"table": key, "scans": row[1] - prev[1], "rows": row[2] - prev[2]})
    peak = {k: max(int(s[k]) for s in snapshots) for k in (*LOAD, "monitored", "scheduled_cursors")}
    active |= any(peak[k] for k in LOAD)
    elapsed = last["epoch"] - first["epoch"]
    commits = last["commits"] - first["commits"]
    return {
        "project": PROJECT,
        "started_at": datetime.fromtimestamp(first["epoch"], UTC).isoformat(),
        "samples": len(snapshots),
        "elapsed_s": round(elapsed, 3),
        "activity": "work_observed" if active else "no_work_observed",
        "peak": peak,
        "commits": commits,
        "commits_per_s": round(commits / elapsed, 3),
        "seq_scans": sorted(scans, key=lambda r: -int(r["rows"])),
        "pg_stat_statements": statements(first["statements"], last["statements"]),
    }


def sample(count: int, interval: int, *, cpu_time: bool = False) -> dict[str, Any]:
    ids = inventory()
    initial = cpu_times(ids) if cpu_time else None
    stats, snapshots, browsers = [], [], []
    activity = []
    for index in range(count):
        start = time.monotonic()
        stats.append(resources(ids))
        browsers.append(chromium_count(ids["collector"]))
        endpoint = index in (0, count - 1)
        snapshots.append(snapshot(ids["db"], endpoint))
        if endpoint:
            activity.append({role: read_activity(ids[role], role) for role in ACTIVITY_FILES})
        if index < count - 1:
            time.sleep(max(0, interval - (time.monotonic() - start)))
    window = cpu_window(initial, cpu_times(ids)) if initial is not None else None
    if ids != inventory():
        raise ValueError("采样期间容器替换")
    result = report(snapshots, stats, browsers)
    if window is not None:
        result["cpu_time"] = window
    result["service_activity"] = {
        role: activity_delta(activity[0][role], activity[1][role]) for role in ACTIVITY_FILES
    }
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=6, help="采样点数，2 至 360")
    parser.add_argument("--interval", type=int, default=10, help="两点起始间隔，至少 3 秒")
    parser.add_argument(
        "--cpu-time", action="store_true", help="另用 cgroup v2 累计用时复核 CPU 均值"
    )
    args = parser.parse_args()
    if not 2 <= args.samples <= 360 or args.interval < 3:
        parser.error("样本数需在 2 至 360 之间，间隔至少 3 秒")
    try:
        result = sample(args.samples, args.interval, cpu_time=args.cpu_time)
        print(json.dumps(result, indent=2, allow_nan=False))
    except (
        ValueError,
        OSError,
        subprocess.SubprocessError,
        ArithmeticError,
        LookupError,
        TypeError,
        AttributeError,
    ) as exc:
        # 禁止回显 SQL、命令参数、stdout/stderr 或其他原始数据。
        error = {"error": type(exc).__name__, "status": "incomplete"}
        if isinstance(exc, (subprocess.CalledProcessError, subprocess.TimeoutExpired)):
            cmd = exc.cmd
            if (
                isinstance(cmd, (list, tuple))
                and len(cmd) >= 2
                and cmd[1] in {"context", "ps", "top", "stats", "exec"}
            ):
                error["step"] = cmd[1]
        print(json.dumps(error))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
