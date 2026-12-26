"""每分钟执行一次的本机只读性能观测。聚合数据仅写入指定的本地目录。"""

import argparse
import fcntl
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import runtime_baseline as base

type Record = dict[str, Any]
RESERVATIONS = "finintel.usage_reservations"
CPU_TARGET = 20
SCAN_BUDGET = 30
SUSTAINED = 3
DAYS = 7


def collect() -> Record:
    ids = base.inventory()
    cpu = base.cpu_times(ids)
    db = base.snapshot(ids["db"], False)
    activity = {}
    for service in base.ACTIVITY_FILES:
        pulse = base.read_activity(ids[service], service)
        if pulse is not None and abs(db["epoch"] - pulse.at.timestamp()) <= 30:
            activity[service] = [pulse.started_ns, pulse.at.isoformat(), pulse.counts]
    if ids != base.inventory():
        raise ValueError("采样期间容器替换")
    return {"ids": ids, "cpu": cpu, "db": db, "activity": activity}


def _pulse(point: Record, service: str) -> base.Activity | None:
    if row := point["activity"].get(service):
        return base.Activity(row[0], datetime.fromisoformat(row[1]), row[2])
    return None


def window(prev: Record, current: Record, streak: dict[str, int]) -> Record:
    """空闲 CPU 与预留表异常分开计算，真实工作不会计入空闲高占用。"""
    if prev["ids"] != current["ids"]:
        raise ValueError("容器更换")
    db = base.database_window([prev["db"], current["db"]])
    elapsed = db["elapsed_s"]
    if not 40 <= elapsed <= 100 or RESERVATIONS not in current["db"]["tables"]:
        raise ValueError("观测中断或缺表")
    cpu = base.cpu_window(
        *[{k: base.CPUTime(*v) for k, v in p["cpu"].items()} for p in (prev, current)]
    )
    if any(abs(v["elapsed_s"] - elapsed) > 10 for v in cpu["services"].values()):
        raise ValueError("容器时钟异常")
    seq = next((x for x in db["seq_scans"] if x["table"] == RESERVATIONS), None)
    scans = round(60 * seq["scans"] / elapsed, 2) if seq else 0.0
    reads = {}
    for service in base.ACTIVITY_FILES:
        result = base.activity_delta(_pulse(prev, service), _pulse(current, service))
        counts = result["counts"]
        reads[service] = (
            None
            if counts is None
            else {
                k: v
                for k, v in counts.items()
                if v
                and (
                    k.startswith("reservation.")
                    or k.startswith("history.")
                    or k.startswith("browser.")
                    or k.endswith(".errors")
                )
            }
        )
    active = db["activity"] == "work_observed"
    issues = {
        "idle_cpu": not active and cpu["total_pct"] > CPU_TARGET,
        "reservation_scans": scans > SCAN_BUDGET,
    }
    consecutive = {k: streak.get(k, 0) + 1 if v else 0 for k, v in issues.items()}
    return {
        "status": "ok",
        "activity": db["activity"],
        "elapsed_s": elapsed,
        "cpu_pct": cpu["total_pct"],
        "services": {k: v["cpu_pct"] for k, v in cpu["services"].items()},
        "commits_per_s": db["commits_per_s"],
        "reservation_scans_per_min": scans,
        "reservation_rows": seq["rows"] if seq else 0,
        "counts": reads,
        "streak": consecutive,
        "spikes": [k for k, v in issues.items() if v],
        "sustained": [k for k, v in consecutive.items() if v >= SUSTAINED],
    }


def _write(path: Path, data: Record) -> None:
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False) + "\n")
    temp.replace(path)


def once(root: Path) -> Record:
    # 原子写入快照，按 UTC 日期滚动，只删除本工具的过期日文件。
    path = root / "state.json"
    now = datetime.now(UTC)
    current = None
    try:
        current = collect()
        if path.exists():
            saved = json.loads(path.read_text())
            result = (
                window(saved["point"], current, saved["streak"])
                if saved["point"]
                else {"status": "warming"}
            )
        else:
            result = {"status": "warming"}
    except (
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OverflowError,
        OSError,
        subprocess.SubprocessError,
    ):
        result = {"status": "gap"}
    result["at"] = now.isoformat()
    _write(path, {"point": current, "streak": result.get("streak", {})})
    _write(root / "latest.json", result)
    with (root / f"runtime-{now.date()}.jsonl").open("a") as out:
        out.write(json.dumps(result) + "\n")
    for p in root.glob("runtime-????-??-??.jsonl"):
        try:
            day = datetime.strptime(p.stem, "runtime-%Y-%m-%d").date()
        except ValueError:
            continue
        if (now.date() - day).days >= DAYS:
            p.unlink()
    return result


def trends(root: Path) -> Record:
    days = {}
    for path in sorted(root.glob("runtime-????-??-??.jsonl")):
        points = []
        bad = 0
        with path.open() as stream:
            for line in stream:
                try:
                    point = json.loads(line)
                    if point["status"] == "ok":
                        points.append(point)
                    else:
                        bad += 1
                except (ValueError, KeyError, TypeError):
                    bad += 1
        idle = [x for x in points if x["activity"] == "no_work_observed"]
        days[path.stem[8:]] = {
            "windows": len(points),
            "incomplete": bad,
            "idle_windows": len(idle),
            "idle_cpu_pct": base.distribution([x["cpu_pct"] for x in idle]) if idle else None,
            "max_reservation_scans_per_min": max(
                (x["reservation_scans_per_min"] for x in points), default=None
            ),
            "sustained_windows": sum(bool(x["sustained"]) for x in points),
        }
    if not days:
        raise ValueError("尚无记录")
    latest = json.loads((root / "latest.json").read_text())
    age = (datetime.now(UTC) - datetime.fromisoformat(latest["at"])).total_seconds()
    return {"latest": latest, "stale": not 0 <= age <= 150, "days_utc": days}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--directory", required=True, type=Path)
    parser.add_argument("--report", action="store_true")
    args = parser.parse_args()
    root: Path = args.directory
    os.umask(0o077)
    try:
        if args.report:
            output = trends(root)
            print(json.dumps(output, ensure_ascii=False, indent=2))
            return 2 if output["stale"] or output["latest"]["status"] != "ok" else 0
        root.mkdir(parents=True, exist_ok=True)
        with (root / "watch.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            point = once(root)
            return 2 if point["status"] == "gap" else 0
    except (KeyError, TypeError, ValueError, OSError):
        print("本机运行观测暂不可用", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
