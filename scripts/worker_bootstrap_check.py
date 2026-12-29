"""M1-14 旧 Worker 首次切换离线排查。只读已有私有文件，结论始终为阻塞，退出 3。

--service 指定单个服务，--target 指定独立核对的旧容器完整 ID。
--before 和 --after 各为 worker_rollout.FORMAT 九服务原始行（复核前后）。
--counts 为其 CHECK 的三列原始输出，--baseline 为 worker_backlog.save 的 v1 快照。
--control 和 --recheck 仅用于辨认误用的 worker_control CLI 回执。缺失也不推断旧版。
--jobs 可选，输入 M1-14-bootstrap B9 的多次活动作业观测，只增加风险提示。
禁止输入完整 inspect、配置、环境、密钥或日志。文件须为当前用户私有普通文件。
以上格式分别核对 worker_rollout d240dec0、worker_backlog ab4d1eb3、worker_control
23d6109e。发布脚本没有为旧实例持久化这些完整记录，plan.json 也不能还原它们。

现有来源没有可信的首升交接凭证。最小采集缺口见 GAPS。后续应由获批的独立
采集端在同一发布锁内关联这些记录，绑定项目、服务、旧实例启动身份和同一次
请求，保留退出码和单调时间。不得从手写标记、文件时间或摘要推断现场安全。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import time
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path, PurePosixPath
from typing import Any, NoReturn
from uuid import UUID

from check_live_recovery import PROJECT
from runtime_baseline import SERVICES

WORKERS = ("worker", "batch-worker-1", "batch-worker-2")
FILES = ("before", "after", "counts", "baseline", "control", "recheck")
HEX = re.compile("[0-9a-f]{64}")
MAX_BYTES = 4 * 1024 * 1024
# 沿用 worker_rollout 默认等待上限，仅能排除过旧样本，不能证明请求未超时。
MAX_AGE_US = 300_000_000
GAPS = {
    "exit_unverified": "缺旧进程树完整退出记录、退出原因和最终取单事务结局",
    "restart_unfenced": "缺重启策略及其他控制者持续禁止旧实例再起的证据",
    "deadline_unverified": "缺同一请求的起止时刻、截止时间和退出码，无法排除超时",
    "handoff_unbound": "缺旧进程与全部消费者、在途尝试、无主作业、未结调用的逐项交接",
    "rollback_unverified": "缺兼容回退包、加载版本和回退所需排空能力的独立核验",
    "source_unbound": "原始记录未绑定同一次持锁采集、项目、目标容器和进程启动身份",
    "isolation_unverified": "缺持锁期间逐服务录制门禁、真实挂载来源和版本复核",
}
Issues = dict[str, str]


def require(valid: bool) -> None:
    if not valid:
        raise ValueError


def read(path: Path) -> tuple[str, os.stat_result]:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        require(
            stat.S_ISREG(info.st_mode)
            and info.st_uid == os.geteuid()
            and info.st_nlink == 1
            and not info.st_mode & 0o077
            and 0 < info.st_size <= MAX_BYTES
        )
        raw = stream.read(MAX_BYTES + 1)
        require(len(raw) == info.st_size and os.fstat(fd).st_ctime_ns == info.st_ctime_ns)
        return raw.decode("utf-8"), info


def unique(items: list[tuple[str, Any]]) -> dict[str, Any]:
    result = dict(items)
    require(len(result) == len(items))
    return result


def absolute(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    require(
        path.is_absolute()
        and not value.startswith("//")
        and ".." not in path.parts
        and "\0" not in value
    )
    return path


@dataclass(frozen=True)
class Instance:
    cid: str
    started: str
    restarts: int
    image: str
    config: str
    networks: dict[str, str]
    mounts: dict[PurePosixPath, dict[str, Any]]


def instances(raw: str, service: str, phase: str, issues: Issues) -> dict[str, Instance]:
    found: dict[str, Instance] = {}
    for line in raw.splitlines():
        cid, name, started, count, health, image, config, links, data = line.split(" ", 8)
        require(
            name in SERVICES
            and name not in found
            and HEX.fullmatch(cid) is not None
            and datetime.fromisoformat(started).tzinfo is not None
            and count.isdecimal()
            and re.fullmatch("sha256:[0-9a-f]{64}", image) is not None
            and HEX.fullmatch(config) is not None
        )
        require(re.fullmatch("[a-z]+/[a-z]+", health) is not None)
        if name == service and phase == "after":
            if not health.startswith("exited/"):
                issues["not_exited"] = "复核时旧实例未确认退出，运行、暂停或重启均阻塞"
        elif health != "running/healthy":
            issues["unhealthy"] = "初始目标或依赖实例状态异常"
        networks: dict[str, str] = {}
        for pair in links.removesuffix(",").split(","):
            key, value = pair.split("=")
            require(bool(key) and key not in networks and HEX.fullmatch(value) is not None)
            networks[key] = value
        volumes = json.loads(data, object_pairs_hook=unique)
        require(isinstance(volumes, list))
        mounts: dict[PurePosixPath, dict[str, Any]] = {}
        for item in volumes:
            dest = absolute(item["Destination"])
            require(dest not in mounts and type(item["RW"]) is bool)
            require(item["Type"] in {"bind", "volume", "tmpfs"})
            if item["Type"] != "tmpfs":
                absolute(item["Source"])
            if item["Type"] == "volume":
                require(isinstance(item["Name"], str) and bool(item["Name"]))
            mounts[dest] = item
        found[name] = Instance(cid, started, int(count), image, config, networks, mounts)

    require(found.keys() == SERVICES and len({v.cid for v in found.values()}) == len(found))
    check_mounts(found, service, issues)
    return found


def check_mounts(found: dict[str, Instance], service: str, issues: Issues) -> None:
    # 仅比较记录中的来源，不解析主机文件、媒体或凭据。只读绑定也可能被宿主端覆盖。
    target = found[service].mounts
    src = PurePosixPath("/app/src")
    if (
        src not in target
        or target[src]["Type"] != "bind"
        or target[src]["RW"]
        or any(p != src and p.is_relative_to(src) for p in target)
    ):
        issues["source_unknown"] = "旧实例缺独立只读源码挂载或有遮挡"
    for name, peer in found.items():
        if name == service:
            continue
        for left in target.values():
            for right in peer.mounts.values():
                if "tmpfs" in (left["Type"], right["Type"]):
                    continue
                a, b = absolute(left["Source"]), absolute(right["Source"])
                if (
                    a.is_relative_to(b)
                    or b.is_relative_to(a)
                    or (left["Type"] == right["Type"] == "volume" and left["Name"] == right["Name"])
                ):
                    issues["shared_mount"] = "目标与其他服务存在共享或嵌套挂载，须独立核验影响"
                    return


def counts(raw: str, issues: Issues) -> None:
    require(re.fullmatch(r"[0-9]+\|[0-9]+\|[0-9]+\n?", raw) is not None)
    running, unowned, fees = map(int, raw.split("|"))
    require(raw.removesuffix("\n") == f"{running}|{unowned}|{fees}")
    if running or unowned:
        issues["inflight"] = "仍有在途尝试或缺少有效归属的运行任务"
    if fees:
        issues["unsettled"] = "在途检查发现未结或无法归属费用"


def encoded(data: object) -> str:
    return json.dumps(
        data, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


def baseline(raw: str, db: str | None, issues: Issues) -> None:
    # 仅取积压 v1 中与首升风险有关的字段。摘要只能发现内容变化，不能认证采集者。
    data = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(data, dict) and raw == encoded(data))
    require(set(data) == {"version", "target", "at_us", "total", "orphan_fees", "tasks", "sha256"})
    require(data.pop("sha256") == hashlib.sha256(encoded(data).encode()).hexdigest())
    require(type(data["version"]) is int and data["version"] == 1)
    require(HEX.fullmatch(data["target"]) is not None)
    if not db or not any(
        hashlib.sha256(f"{PROJECT}/{db[:n]}".encode()).hexdigest() == data["target"]
        for n in range(12, len(db) + 1)
    ):
        issues["database_mismatch"] = "快照无法与目标项目的数据库实例匹配"
    at, tasks = data["at_us"], data["tasks"]
    require(type(at) is int and 0 < at < 2**53)
    if not 0 <= time.time_ns() // 1000 - at < MAX_AGE_US:
        issues["stale_baseline"] = "快照达到默认等待上限或来自未来，无法确认时效"
    require(isinstance(tasks, list) and len(tasks) <= 5000)
    require(type(data["total"]) is int and data["total"] >= len(tasks))
    require(type(data["orphan_fees"]) is int and data["orphan_fees"] >= 0)
    if data["orphan_fees"]:
        issues["orphan_fees"] = "存在无归属费用"
    task_risks(tasks, at, issues)


def task_risks(tasks: list[dict[str, Any]], at: int, issues: Issues) -> None:
    seen = set()
    for row in tasks:
        require(
            set(row) - {"available_us"}
            == {
                "id",
                "stage",
                "state",
                "control",
                "created_us",
                "updated_us",
                "sequence_no",
                "start_ms",
                "reserved",
                "submitted",
                "unknown",
                "hold",
                "lease_error",
                "dispatch_generation",
            }
        )
        require(
            row["state"]
            in {
                "SUCCESS",
                "PARTIAL_SUCCESS",
                "CANCELLED",
                "FAILED",
                "PENDING",
                "QUEUED",
                "RUNNING",
                "WAITING_DEPENDENCY",
                "WAITING_BUDGET",
                "WAITING_AUTH",
                "RETRY_WAITING",
            }
        )
        require(row["control"] in {"none", "pause_requested", "paused", "cancel_requested"})
        require(
            row["stage"]
            in {
                "live_segment.asr",
                "live_segment.correct",
                "transcript.reading_layout",
                "live.topics",
                "live.summary",
                "legacy.final_timeline",
                "live.analysis",
                "other",
            }
        )
        for pos in (row["start_ms"], row["sequence_no"]):
            require(pos is None or (type(pos) is int and pos >= 0))
        key = row["id"]
        require(str(UUID(key)) == key and key not in seen)
        seen.add(key)
        for field in (
            "reserved",
            "submitted",
            "unknown",
            "dispatch_generation",
            "created_us",
            "updated_us",
        ):
            require(type(row[field]) is int and row[field] >= 0)
        require(0 < row["created_us"] <= row["updated_us"] <= at)
        if "available_us" in row:
            require(type(row["available_us"]) is int and 0 < row["available_us"] < 2**53)
        require(type(row["hold"]) is bool and type(row["lease_error"]) is bool)
        if row["unknown"] or row["submitted"] or row["hold"]:
            issues["unknown_fees"] = "存在已提交、未知或待对账调用，包括已结束任务的历史尝试"
        if row["reserved"]:
            issues["reservation"] = "仍有未关闭的费用预留"
        if row["state"] == "RUNNING" or row["lease_error"]:
            issues["task_unresolved"] = "任务仍在运行或租约异常，缺旧进程归属证明"


def dispatch_samples(raw: str, issues: Issues) -> None:
    """对照同批任务的按时序观测。无法根据缺行或业务进程名推断退出。"""
    data = json.loads(raw, object_pairs_hook=unique)
    require(set(data) == {"version", "samples"})
    require(type(data["version"]) is int and data["version"] == 1)
    samples = data["samples"]
    require(isinstance(samples, list) and 2 <= len(samples) <= 100)
    last_at = 0
    previous: set[int] = set()
    dispatches: dict[int, tuple[str, int]] = {}
    assignments: dict[tuple[str, int, int], tuple[int, str, int | None, int]] = {}
    for sample in samples:
        require(set(sample) == {"at_us", "jobs"})
        at, rows = sample["at_us"], sample["jobs"]
        require(type(at) is int and last_at < at < 2**53)
        require(isinstance(rows, list) and len(rows) <= 5000)
        current: set[int] = set()
        names: dict[str, int] = {}
        for row in rows:
            require(
                set(row) == {"id", "task", "gen", "state", "owner", "worker", "attempt", "fence"}
            )
            job, task, gen = row["id"], row["task"], row["gen"]
            require(type(job) is int and job > 0 and job not in current)
            require(type(gen) is int and gen > 0 and str(UUID(task)) == task)
            current.add(job)
            if dispatches.setdefault(job, (task, gen)) != (task, gen):
                issues["dispatch_changed"] = "同一队列作业关联的任务或派发代次变化"
            state, owner = row["state"], row["owner"]
            worker, attempt, fence = row["worker"], row["attempt"], row["fence"]
            require(state in {"todo", "doing"})
            require(owner is None or (type(owner) is int and owner > 0 and state == "doing"))
            if state == "doing" and owner is None:
                issues["queue_owner_missing"] = "执行中作业缺队列注册归属"
            if attempt is None:
                require(worker is None and fence is None)
                if state == "doing":
                    issues["fetch_pending"] = "已取单但未核实业务尝试，不能按空闲处理"
                continue
            require(state == "doing" and type(attempt) is int and attempt > 0)
            require(type(fence) is int and fence > 0)
            require(re.fullmatch("worker(?:-[0-9a-f]{32})?", worker) is not None)
            key = (task, gen, attempt)
            if last_at and key not in assignments:
                issues["late_attempt"] = "初次观测后出现新业务尝试，交接须计入增量"
            if owner is not None and names.setdefault(worker, owner) != owner:
                issues["shared_worker_name"] = "同时存在同名不同队列注册，不能按名称排空"
            assignment = (job, worker, owner, fence)
            if assignments.setdefault(key, assignment) != assignment:
                issues["assignment_changed"] = "同一业务尝试的作业、进程、队列归属或 fence 变化"
        if previous - current:
            issues["job_disappeared"] = "作业已离开活动清单，须核对最终任务与费用"
        previous, last_at = current, at


def receipt(raw: str, issues: Issues) -> tuple[str, str | None]:
    data = json.loads(raw, object_pairs_hook=unique)
    require(set(data) == {"worker_id", "owner", "state"})
    worker, owner, state = data["worker_id"], data["owner"], data["state"]
    require(re.fullmatch("worker-[0-9a-f]{32}", worker) is not None)
    require(state in {"running", "draining", "drained"})
    require(
        owner is None if state == "running" else re.fullmatch("[0-9a-f]{32}", owner) is not None
    )
    if state != "drained":
        issues["not_drained"] = "控制回执未排空，不能转为旧版例外"
    else:
        issues["controlled_worker"] = "有新版排空回执，须按常规流程在线复核，不能用于首升"
    return worker, owner


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        # 参数中也可能含路径或错误粘贴的凭据。
        raise ValueError


def diagnose(args: argparse.Namespace, issues: Issues) -> None:
    inventories = {}
    controls = {}
    files: dict[str, os.stat_result] = {}
    for label in (*FILES, "jobs"):
        path = getattr(args, label, None)
        if label == "jobs" and path is None:
            continue
        if path is None:
            issues[f"{label}_missing"] = f"缺少 {label} 记录，不能据此推断空闲或无控制能力"
            continue
        try:
            raw, files[label] = read(path)
            if label in ("before", "after"):
                rows = instances(raw, args.service, label, issues)
                if rows[args.service].cid != args.target:
                    issues["wrong_instance"] = "目标服务与预期的旧容器完整 ID 不符"
                inventories[label] = rows
            elif label == "jobs":
                dispatch_samples(raw, issues)
            elif label == "counts":
                counts(raw, issues)
            elif label == "baseline":
                db = inventories["before"]["db"].cid if "before" in inventories else None
                baseline(raw, db, issues)
            else:
                controls[label] = receipt(raw, issues)
        except (
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            OSError,
            RecursionError,
            OverflowError,
        ):
            issues[f"{label}_invalid"] = f"{label} 证据不可读、不完整或格式无效"

    # 以实际读到的文件身份识别父目录别名，不重新按路径打开或推断两次采集独立。
    def reused(first: str, second: str) -> bool:
        path = getattr(args, first)
        return (path is not None and path == getattr(args, second)) or (
            first in files and second in files and os.path.samestat(files[first], files[second])
        )

    if reused("before", "after"):
        issues["inventory_reused"] = "复核复用了同一份实例记录"
    if reused("control", "recheck"):
        issues["receipt_reused"] = "复核复用了同一份控制回执"
    if len(inventories) == 2:
        for name, old in inventories["before"].items():
            if old != inventories["after"][name]:
                key = "target_changed" if name == args.service else "peer_changed"
                issues[key] = "旧实例或其他服务启动身份、版本、网络或挂载发生变化"
    if len(controls) == 2 and controls["control"] != controls["recheck"]:
        issues["control_changed"] = "两次控制回执的进程或排空归属不一致"


def main(argv: list[str] | None = None) -> int:
    parser = Parser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        allow_abbrev=False,
    )
    parser.add_argument("--service", choices=WORKERS, action="append", required=True)
    parser.add_argument("--target", action="append", required=True)
    for option in (*FILES, "jobs"):
        parser.add_argument("--" + option, type=Path, action="append")
    issues: Issues = {}
    try:
        args = parser.parse_args(argv)
        for name, values in vars(args).items():
            if values is not None:
                require(len(values) == 1)
                setattr(args, name, values[0])
        require(HEX.fullmatch(args.target) is not None)
    except ValueError:
        issues["invalid_arguments"] = "请指定一个 Worker 服务、完整旧容器 ID 和不重复的证据参数"
    else:
        diagnose(args, issues)
    report = {"status": "blocked", "exit_code": 3, "blockers": issues, "missing_sources": GAPS}
    print(json.dumps(report, ensure_ascii=False, sort_keys=True))
    return 3


if __name__ == "__main__":
    raise SystemExit(main())
