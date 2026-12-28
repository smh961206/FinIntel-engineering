"""M1-14 本机单实例发布。仅替换已有 /app/src 只读绑定，保持镜像及其他配置。

--service、--compose-file（按现行顺序重复）、--env-file、--candidate-src 默认只读预检。
审核实例、回退和候选源码摘要后，同参数追加 --execute --expect-plan <plan>。
积压仍在追赶时退出 2，使用 --service 原服务 --verify 重验，不再次切换。
排空超时且旧消费者已自动恢复时，用 --service 原服务 --verify-aborted 核验中止。
中止核验仅归档未切换的现场，不能作为新版发布通过的依据。
异常或证据不全退出 3。切换结果不明时保留主线 data/worker-rollout 中的记录，
须人工核对，绝不自动重建、重发或对新进程执行 resume。回退须重新逐台预检。
"""

from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import os
import re
import secrets
import signal
import stat
import subprocess
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import worker_backlog
from check_live_recovery import PROJECT, target
from runtime_baseline import SERVICES

WORKERS = ("worker", "batch-worker-1", "batch-worker-2")
LOCK = Path("/private/tmp/finintel-demo-deploy.lock")
ROOT = Path(__file__).resolve().parents[1]
HEX = re.compile("[a-f0-9]{64}")
Json = dict[str, Any]

# 与任务运行时及 notice_pipeline 共用归属口径。结束的尝试也可能仍在等账单。
# 缺少归属的在途记录不能证明属于别的进程，保守阻断。
COUNTS = """
SELECT
 (SELECT count(*) FROM finintel.task_attempts
   WHERE state='RUNNING' AND (worker_id=:'worker' OR nullif(worker_id,'') IS NULL)),
 (SELECT count(*) FROM finintel.tasks t
   WHERE t.state='RUNNING' AND NOT EXISTS (
       SELECT 1 FROM finintel.task_attempts a WHERE a.task_id=t.id AND a.state='RUNNING')),
 (SELECT count(*) FROM finintel.usage_reservations r
    LEFT JOIN finintel.tool_calls c ON c.id=r.tool_call_id
    LEFT JOIN finintel.agent_runs g ON g.id=coalesce(r.agent_run_id,c.agent_run_id)
    LEFT JOIN finintel.task_attempts a ON a.id=g.task_attempt_id
   WHERE r.state NOT IN ('released','settled')
     AND (a.worker_id=:'worker' OR nullif(a.worker_id,'') IS NULL
          OR (r.agent_run_id IS NOT NULL AND c.agent_run_id<>r.agent_run_id)));
"""
CHECK = (
    """
BEGIN READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL lock_timeout='500ms';
SET LOCAL statement_timeout='4s';
"""
    + COUNTS
    + "COMMIT;"
)

# 不读取容器环境或完整 inspect，尤其不把凭据或平台配置写入日志。
FORMAT = " ".join(
    [
        "{{.Id}}",
        '{{index .Config.Labels "com.docker.compose.service"}}',
        "{{.State.StartedAt}}",
        "{{.RestartCount}}",
        "{{.State.Status}}/{{.State.Health.Status}}",
        "{{.Image}}",
        '{{index .Config.Labels "com.docker.compose.config-hash"}}',
        "{{range $name, $net := .NetworkSettings.Networks}}{{$name}}={{$net.NetworkID}},{{end}}",
        "{{json .Mounts}}",
    ]
)


class Refused(Exception):
    """仅含可以报告给操作者的固定原因。"""


class DrainTimeout(Refused):
    """控制端明确返回失败且仍在收尾。传输超时不构成此证据。"""

    def __init__(self, receipt: Json) -> None:
        super().__init__("排空超时，原进程自行续接后请用 --verify-aborted 复核")
        self.receipt = receipt


def require(ok: bool, reason: str) -> None:
    if not ok:
        raise Refused(reason)


def receipt(raw: str | bytes) -> Json:
    def unique(pairs: list[tuple[str, Any]]) -> Json:
        data = dict(pairs)
        require(len(data) == len(pairs), "回执字段重复")
        return data

    data: Json = json.loads(raw, object_pairs_hook=unique)
    require(isinstance(data, dict), "回执格式异常")
    return data


def run(
    *args: str, stdin: str = "", timeout: int = 20, verify: bool = False, drain: bool = False
) -> tuple[int, str]:
    # 禁止继承 COMPOSE_REMOVE_ORPHANS 等会扩大操作范围的变量。
    result = subprocess.run(
        args,
        input=stdin,
        text=True,
        capture_output=True,
        timeout=timeout,
        env={
            **{k: v for k, v in os.environ.items() if not k.startswith("COMPOSE_")},
            "COMPOSE_REMOVE_ORPHANS": "false",
            "COMPOSE_DISABLE_ENV_FILE": "true",
        },
    )
    require(
        result.returncode == 0
        or (verify and result.returncode == 2)
        or (drain and result.returncode == 1),
        "子命令失败，无法确认检查或切换结果",
    )
    return result.returncode, result.stdout.strip()


def output(*args: str, **kwargs: Any) -> str:
    return run(*args, **kwargs)[1]


def fingerprint(value: object) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()


def mainline() -> Path:
    common = output(
        "git",
        "-C",
        str(ROOT),
        "rev-parse",
        "--path-format=absolute",
        "--git-common-dir",
    )
    root = Path(common).parent
    git = ("git", "-C", str(root))
    require(output(*git, "branch", "--show-current") == "master", "未定位当前主线")
    for name in ("check_live_recovery", "worker_backlog"):
        path = f"scripts/{name}.py"
        expected = output(*git, "rev-parse", f"HEAD:{path}")
        require(
            expected == output(*git, "hash-object", path),
            "主线门禁或积压脚本有未提交变化",
        )
    return root


def check_lock(fd: int) -> None:
    # flock 跟随已打开的文件。路径被删后重建时，另一进程可同时持有新文件的锁。
    info = os.fstat(fd)
    require(
        stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and os.path.samestat(info, LOCK.lstat()),
        "发布锁文件已变化，停止操作并核对现场",
    )


@contextmanager
def locked() -> Iterator[int]:
    with os.fdopen(os.open(LOCK, os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600), "r+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise Refused("已有发布持锁") from exc
        check_lock(handle.fileno())
        yield handle.fileno()


@dataclass(frozen=True)
class Instance:
    cid: str
    started: str
    restarts: int
    image: str
    config: str
    networks: dict[str, str]
    mounts: dict[str, Json]


def inspect_instances(*ids: str, recovery: bool = False) -> dict[str, Instance]:
    rows = output("docker", "inspect", "--type", "container", "--format", FORMAT, *ids)
    found: dict[str, Instance] = {}
    for line in rows.splitlines():
        cid, name, started, count, health, image, config, links, raw = line.split(" ", 8)
        networks = dict(item.split("=", 1) for item in links.rstrip(",").split(","))
        require(
            cid in ids
            and all(HEX.fullmatch(value) for value in networks.values())
            and name not in found
            and (health == "running/healthy" or (recovery and health.startswith("running/")))
            and bool(HEX.fullmatch(config))
            and bool(re.fullmatch(r"sha256:[a-f0-9]{64}", image)),
            "容器不健康、重复或版本不可判定",
        )
        volumes = json.loads(raw)
        mounts = {v["Destination"]: v for v in volumes}
        require(len(mounts) == len(volumes), "重复挂载")
        found[name] = Instance(cid, started, int(count), image, config, networks, mounts)
    require(len(found) == len(ids), "实例缺失")
    return found


def inventory(service: str) -> tuple[Instance, dict[str, Instance]]:
    db = target()  # 复用门禁的本机 Unix socket、唯一数据库及录制器检查。
    rows = output(
        "docker",
        "ps",
        "-a",
        "--no-trunc",
        "--filter",
        f"label=com.docker.compose.project={PROJECT}",
        "--format",
        '{{.ID}} {{.Label "com.docker.compose.service"}}',
    )
    ids = []
    for line in rows.splitlines():
        cid, name = line.split()
        if name in ("migrate", "recover"):
            continue  # Compose 启动时的一次性任务
        require(name in SERVICES, "发现清单外的服务，无法排除额外消费者")
        require(bool(HEX.fullmatch(cid)) and cid not in ids, "实例标识不完整或重复")
        ids.append(cid)
    require(len(ids) == len(SERVICES), "常驻实例缺失或重复")
    found = inspect_instances(*ids)
    require(found.keys() == SERVICES and found["db"].cid.startswith(db), "项目实例变化")
    return found.pop(service), found


def control(cid: str, action: str = "status", *options: str, timeout: int = 10) -> Json:
    try:
        code, raw = run(
            "docker",
            "exec",
            cid,
            "python",
            "-m",
            "finintel.entrypoints.worker_control",
            action,
            *options,
            timeout=timeout,
            drain=action == "drain",
        )
        data = receipt(raw)
        worker = data["worker_id"]
        owner = data["owner"]
        require(
            len(raw.splitlines()) == 1
            and set(data) == {"worker_id", "owner", "state"}
            and isinstance(worker, str)
            and re.fullmatch("worker-[0-9a-f]{32}", worker) is not None
            and data["state"] in ("running", "draining", "drained")
            and (
                owner is None
                if data["state"] == "running"
                else isinstance(owner, str) and re.fullmatch("[0-9a-f]{32}", owner) is not None
            ),
            "控制响应无效",
        )
    except (
        Refused,
        KeyError,
        TypeError,
        ValueError,
        OSError,
        subprocess.SubprocessError,
    ) as exc:
        raise Refused(f"{action} 无有效回执，旧版无控制能力或进程不可达，停止发布") from exc
    if code:
        require(data["state"] == "draining", "排空请求被拒绝，未确认持有排空权")
        raise DrainTimeout(data)
    return data


def running(cid: str) -> str:
    data = control(cid)
    require(data["state"] == "running" and data["owner"] is None, "实例非正常接单状态")
    return str(data["worker_id"])


def quiescent(db: str, worker: str) -> None:
    counts = output(
        "docker",
        "exec",
        "-i",
        db,
        "psql",
        "-XwAtq",
        "-v",
        "ON_ERROR_STOP=1",
        "-v",
        f"worker={worker}",
        "-U",
        "postgres",
        "-d",
        "finintel",
        stdin=CHECK,
    )
    require(counts == "0|0|0", "存在运行中任务、未结费用或无法确认归属")


def source_digest(src: Path, cid: str | None = None) -> str:
    require(
        src.is_absolute() and src.resolve(strict=True) == src,
        "源码目录必须为真实绝对路径",
    )
    package = src / "finintel"
    require(
        package.is_dir()
        and not package.is_symlink()
        and (package / "entrypoints/worker_control.py").is_file()
        and (package / "entrypoints/worker.py").is_file(),
        "源码不完整或旧版无控制能力",
    )
    files = {}
    for directory, _dirs, names in src.walk(on_error=raise_io):
        for name in names:
            path = directory / name
            require(not path.is_symlink(), "源码含链接")
            require(
                path.is_file()
                and path.stat().st_nlink == 1
                and path.suffix == ".py"
                and path.is_relative_to(package),
                "仅支持独立、纯 Python 源码快照",
            )
            files[str(path.relative_to(src))] = hashlib.sha256(path.read_bytes()).hexdigest()
    if cid:
        paths = ["/app/src/" + rel for rel in files]
        actual = output("docker", "exec", cid, "sha256sum", *paths)
        expected = "\n".join(f"{sha}  /app/src/{rel}" for rel, sha in files.items())
        require(actual == expected, "容器内源码与发布快照不一致")
    return fingerprint(files)


def raise_io(exc: OSError) -> None:
    raise exc


def source(instance: Instance) -> Path:
    bind = instance.mounts["/app/src"]
    require(
        bind["Type"] == "bind"
        and bind["RW"] is False
        and not any(p.startswith("/app/src/") for p in instance.mounts),
        "源码挂载非只读或被遮挡",
    )
    return Path(bind["Source"])


def gate(service: str) -> None:
    script = mainline() / "scripts/check_live_recovery.py"
    output(sys.executable, "-B", str(script), "--service", service)


def backlog(path: Path, *, verify: bool) -> tuple[int, Json]:
    script = mainline() / "scripts/worker_backlog.py"
    mode = ("verify", "--baseline") if verify else ("snapshot", "--output")
    code, raw = run(sys.executable, "-B", str(script), *mode, str(path), verify=verify, timeout=60)
    report = receipt(raw)
    require(
        isinstance(report, dict) and bool(report) and path.is_file() and path.stat().st_size > 0,
        "积压证据缺失",
    )
    return code, report


def compose(service: str, config: Json, *args: str) -> str:
    # 只向 Compose 传内存中的已解析快照，不落盘、不再读取可变的配置链。
    frozen = json.dumps(config).replace("$", "$$")
    return output(
        "docker",
        "compose",
        "-p",
        PROJECT,
        "-f",
        "-",
        *args,
        service,
        stdin=frozen,
        timeout=150,
    )


def config_hash(service: str, config: Json) -> str:
    name, digest = compose(service, config, "config", "--hash").split()
    require(name == service and bool(HEX.fullmatch(digest)), "无法核对 Compose 服务摘要")
    return digest


def check_resources(old: Instance, service: Json, config: Json) -> None:
    # 服务摘要不能证明顶层网络、卷和凭据引用仍指向原资源。只比对引用，不打开文件。
    networks = {config["networks"][key]["name"] for key in service["networks"]}
    require(networks == old.networks.keys(), "运行网络与回退配置不一致")
    expected = {}
    for volume in service["volumes"]:
        kind = volume["type"]
        require(kind in ("volume", "bind"), "无法确认挂载类型")
        src = volume["source"]
        if kind == "volume":
            src = config["volumes"][src]["name"]
        expected[volume["target"]] = (kind, src, not volume.get("read_only", False))
    for secret in service.get("secrets", []):
        dest = Path("/run/secrets") / secret.get("target", secret["source"])
        expected[str(dest)] = ("bind", config["secrets"][secret["source"]]["file"], False)
    actual = {
        dest: (m["Type"], m["Name"] if m["Type"] == "volume" else m["Source"], m["RW"])
        for dest, m in old.mounts.items()
        if m["Type"] != "tmpfs"
    }
    require(actual == expected and not service.get("configs"), "挂载或凭据引用与现状不一致")


@dataclass
class Plan:
    old: Instance
    peers: dict[str, Instance]
    worker: str
    rollback: str
    candidate: str
    config: Json
    new_hash: str
    candidate_path: str

    def summary(self) -> Json:
        return dict(
            plan=fingerprint(asdict(self)),
            target=self.old.cid,
            rollback_sha256=self.rollback,
            candidate_sha256=self.candidate,
            collector=self.peers["collector"].cid,
        )


def prepare(args: argparse.Namespace, *, draining: tuple[str, str] | None = None) -> Plan:
    name = args.service
    old, peers = inventory(name)
    gate(name)
    worker = running(old.cid) if draining is None else drained(old.cid, *draining)
    original = source(old)
    candidate = args.candidate_src
    require(
        not candidate.is_relative_to(original) and not original.is_relative_to(candidate),
        "候选与回退源码目录重叠",
    )
    rollback = source_digest(original, old.cid)
    digest = source_digest(candidate)
    require(rollback != digest, "候选已在运行或与回退相同")
    files = [arg for file in args.compose_file for arg in ("-f", str(file))]
    raw = output(
        "docker",
        "compose",
        "-p",
        PROJECT,
        "--env-file",
        str(args.env_file),
        *files,
        "config",
        "--format",
        "json",
    )
    config = json.loads(raw)
    service = config["services"][name]
    require(
        config["name"] == PROJECT
        and service.get("scale", 1) == 1
        and service.get("deploy", {}).get("replicas", 1) == 1
        and service["command"] == ["python", "-m", "finintel.entrypoints.worker"]
        and not service.get("post_start")
        and not service.get("pre_stop"),
        "配置非单实例 Worker 或带额外操作",
    )
    check_resources(old, service, config)
    # 不允许 Compose 管理、重建或清理已有共享网络和卷。
    for key in ("networks", "volumes"):
        for resource, spec in config.get(key, {}).items():
            config[key][resource] = {"external": True, "name": spec["name"]}
    image = output("docker", "image", "inspect", "--format", "{{.Id}}", service["image"])
    require(
        image == old.image and config_hash(name, config) == old.config,
        "回退配置或镜像与在用实例不一致",
    )
    (bind,) = (v for v in service["volumes"] if v["target"] == "/app/src")
    require(
        bind["type"] == "bind" and bind["read_only"] is True and bind["source"] == str(original),
        "回退挂载不一致",
    )
    bind["source"] = str(candidate)
    new_hash = config_hash(name, config)
    require(new_hash != old.config, "候选配置未生效")
    return Plan(old, peers, worker, rollback, digest, config, new_hash, str(candidate))


def restore(service: str, plan: Plan, owner: str, lock_fd: int) -> None:
    # 即使 drain 超时或应答损坏也复查。绝不用服务名寻址，避免误恢复新进程。
    old = plan.old
    require(
        inspect_instances(old.cid, recovery=True) == {service: old}, "原实例变化，不发送恢复命令"
    )
    require(source_digest(source(old), old.cid) == plan.rollback, "原源码变化，不发送恢复命令")
    state = control(old.cid)
    require(state["worker_id"] == plan.worker, "进程已更换，不发送恢复命令")
    if state["state"] == "running" and state["owner"] is None:
        return
    require(
        state["owner"] == owner and state["state"] in ("draining", "drained"),
        "排空归属变化，不发送恢复命令",
    )
    check_lock(lock_fd)
    try:
        control(old.cid, "resume", "--owner", owner)
    except Refused:
        # 回执丢失不等于恢复失败。仅复查，不盲目重复发令。
        require(inspect_instances(old.cid, recovery=True) == {service: old}, "恢复时实例变化")
    require(running(old.cid) == plan.worker, "无法确认原进程恢复")


def check_worker(service: str, evidence: Json) -> None:
    current, peers = inventory(service)
    require(
        current.cid == evidence["target"]
        and fingerprint(asdict(current)) == evidence["instance"]
        and fingerprint({k: asdict(v) for k, v in peers.items()}) == evidence["peers"]
        and source_digest(source(current), current.cid) == evidence["candidate"]
        and running(current.cid) == evidence["worker"],
        "进程、版本或其他实例发生变化",
    )
    quiescent(peers["db"].cid, evidence["old_worker"])


def check_record(info: os.stat_result) -> None:
    require(
        stat.S_ISREG(info.st_mode)
        and info.st_nlink == 1
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o022,
        "发布证据须为当前用户持有、无链接且其他用户不可写的普通文件",
    )


def read_record(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        check_record(info)
        # 积压快照沿用 worker_backlog 的上限，其他凭据仅含实例标识和摘要。
        require(0 < info.st_size <= 4 * 1024 * 1024, "发布证据长度异常")
        raw = stream.read(info.st_size + 1)
        require(
            os.fstat(fd).st_ctime_ns == info.st_ctime_ns and len(raw) == info.st_size,
            "读取时发布证据变化",
        )
        return raw


def pending_identity(pending: Path) -> dict[str, tuple[int, int, int]]:
    # 同一份内容可以被复制到另一个文件。复核期间同时固定目录和各记录的身份。
    info = pending.lstat()
    require(
        stat.S_ISDIR(info.st_mode)
        and pending.resolve(strict=True) == pending
        and info.st_uid == os.geteuid()
        and not info.st_mode & 0o077,
        "发布目录异常",
    )
    result = {".": (info.st_dev, info.st_ino, info.st_ctime_ns)}
    for name in ("plan.json", "decision.json", "switched.json", "baseline.json"):
        try:
            entry = (pending / name).lstat()
        except FileNotFoundError:
            continue  # 中止和正常切换分别核对本轮必需记录。
        check_record(entry)
        result[name] = (entry.st_dev, entry.st_ino, entry.st_ctime_ns)
    return result


def baseline_digest(path: Path) -> str:
    raw = read_record(path)
    receipt(raw)
    return hashlib.sha256(raw).hexdigest()


def aborted_evidence(service: str, pending: Path) -> Json:
    # 不能从缺少 switched.json 推断没有发起切换。只认本次排空失败的正向回执。
    require(not os.path.lexists(pending / "switched.json"), "已有切换证据")
    plan = receipt(read_record(pending / "plan.json"))
    decision = receipt(read_record(pending / "decision.json"))
    require(
        decision["phase"] == "drain_timeout"
        and decision["plan"] == fingerprint(plan)
        and decision["baseline"] == plan["baseline"]
        and plan["service"] == service
        and decision["worker"] == plan["worker"]
        and decision["owner_hash"] == plan["owner_hash"]
        and bool(HEX.fullmatch(plan["owner_hash"])),
        "未确认本次排空失败、原进程或排空归属",
    )
    return dict(
        service=service,
        instance=plan["instance"],
        peers=plan["peers"],
        target=plan["target"],
        worker=plan["worker"],
        old_worker=plan["worker"],
        candidate=plan["rollback_sha256"],
        baseline=decision["baseline"],
        decision=fingerprint(decision),
    )


def require_complete(pending: Path, report: Json) -> None:
    # 正常切换和中止复核都不能将旧任务消失、未结费用或单独的退出码当作完成。
    old = report["old"]
    tasks = receipt(read_record(pending / "baseline.json"))["tasks"]
    require(
        isinstance(tasks, list)
        and type(report["version"]) is int
        and report["version"] == 1
        and report["status"] == "complete"
        and type(report["exit_code"]) is int
        and report["exit_code"] == 0
        and report["scope"] == "created_tasks_only"
        and report["alerts"] == []
        and type(old["total"]) is int
        and type(old["success"]) is int
        and old["success"] == old["total"] == len(tasks)
        and all(
            type(n) is int and n == 0
            for n in (
                old["missing"],
                old["unfinished"],
                old["reconciliation_required"],
                report["new"]["reconciliation_required"],
                report["unattributed_reservations"],
                report["baseline_unattributed_reservations"],
            )
        ),
        "复核缺少有效积压或费用证据",
    )


def archive_aborted(pending: Path, evidence: Json, report: Json) -> None:
    archive = pending.with_name("aborted-verified-" + evidence["decision"])
    require(not os.path.lexists(archive), "已存在同一轮中止归档")
    with (pending / "verification.json").open("x") as stream:
        json.dump(
            dict(
                state="aborted_verified",
                decision=evidence["decision"],
                target=evidence["target"],
                worker=evidence["worker"],
                worker_state="running",
                owner=None,
                running_attempts=0,
                orphan_running_tasks=0,
                unsettled_reservations=0,
                backlog_sha256=fingerprint(report),
                completed_baseline_tasks=report["old"]["success"],
            ),
            stream,
        )
    pending.rename(archive)


def switched_evidence(pending: Path) -> Json:
    # --verify 可能来自后续进程。现场恰好匹配一份孤立的切换回执，不能证明本轮曾排空。
    plan = receipt(read_record(pending / "plan.json"))
    decision = receipt(read_record(pending / "decision.json"))
    evidence = receipt(read_record(pending / "switched.json"))
    require(
        decision == {"phase": "switch_requested", "plan": fingerprint(plan)}
        and evidence["plan"] == decision["plan"]
        and HEX.fullmatch(plan["owner_hash"]) is not None
        and evidence["old_worker"] == plan["worker"] != evidence["worker"]
        and evidence["target"] != plan["target"]
        and evidence["candidate"] == plan["candidate_sha256"] != plan["rollback_sha256"]
        and all(evidence[key] == plan[key] for key in ("service", "peers", "baseline")),
        "切换记录未绑定本轮排空、旧进程和候选版本，保留现场待核对",
    )
    # 积压追赶可能跨多次复验，首次切换成功不能证明回退包仍可用。
    require(
        source_digest(Path(plan["rollback_path"])) == plan["rollback_sha256"],
        "回退源码已变化，保留现场待核对",
    )
    return evidence


def verify_pending(service: str, pending: Path, lock_fd: int, *, aborted: bool = False) -> int:
    identity = pending_identity(pending)
    record = pending / "switched.json"
    if aborted:
        evidence = aborted_evidence(service, pending)
    else:
        require(record.is_file(), "缺少切换确认，须先人工核对现场")
        evidence = switched_evidence(pending)
    require(service == evidence["service"], "只能复验上次切换的服务")
    gate(service)
    check_worker(service, evidence)
    baseline = pending / "baseline.json"
    require(baseline_digest(baseline) == evidence["baseline"], "积压基线已变化")
    code, report = backlog(baseline, verify=True)
    if code == 0:
        require_complete(pending, report)
    require(baseline_digest(baseline) == evidence["baseline"], "复验时积压基线变化")
    gate(service)
    check_worker(service, evidence)
    if not aborted:
        require(switched_evidence(pending) == evidence, "复核期间切换证据变化")
    require(pending_identity(pending) == identity, "复核期间发布证据变化")
    check_lock(lock_fd)
    state = "catching_up"
    if code == 0:
        if aborted:
            state = "aborted_verified"
            require(
                aborted_evidence(service, pending) == evidence
                and baseline_digest(baseline) == evidence["baseline"],
                "中止复核期间证据变化",
            )
            archive_aborted(pending, evidence, report)
        else:
            state = "verified"
            pending.rename(pending.with_name("passed-" + evidence["instance"]))
    print(
        json.dumps(
            {
                "service": service,
                "target": evidence["target"],
                "state": state,
            }
        )
    )
    return code


def switched(service: str, plan: Plan, pending: Path, baseline_hash: str, plan_hash: str) -> None:
    new, peers = inventory(service)
    require(peers == plan.peers, "录制器或其他服务发生变化")
    old = plan.old
    require(
        new.cid != old.cid
        and new.restarts == 0
        and new.image == old.image
        and new.networks == old.networks
        and new.config == plan.new_hash,
        "目标未按计划替换或发生重启",
    )
    expected = {
        **old.mounts,
        "/app/src": {**old.mounts["/app/src"], "Source": plan.candidate_path},
    }
    require(
        new.mounts == expected
        and source_digest(source(new), new.cid) == plan.candidate
        and source_digest(source(old)) == plan.rollback,
        "候选、回退或挂载变化",
    )
    worker = running(new.cid)
    require(worker != plan.worker, "未确认新进程身份")
    evidence = dict(
        service=service,
        plan=plan_hash,
        worker=worker,
        old_worker=plan.worker,
        candidate=plan.candidate,
        instance=fingerprint(asdict(new)),
        target=new.cid,
        peers=fingerprint({k: asdict(v) for k, v in peers.items()}),
        baseline=baseline_hash,
    )
    with (pending / "switched.json").open("x") as stream:
        json.dump(evidence, stream)


def execute(args: argparse.Namespace, plan: Plan, pending: Path, lock_fd: int) -> int:
    service = args.service
    owner = secrets.token_hex(16)
    cid = plan.old.cid
    pending.mkdir(parents=True, mode=0o700)
    original = dict(
        service=service,
        worker=plan.worker,
        owner_hash=fingerprint(owner),
        rollback_path=str(source(plan.old)),
        instance=fingerprint(asdict(plan.old)),
        peers=fingerprint({k: asdict(v) for k, v in plan.peers.items()}),
        **plan.summary(),
    )
    decision = pending / "decision.json"
    baseline = pending / "baseline.json"
    try:
        _, snapshot_report = backlog(baseline, verify=False)
        baseline_hash = baseline_digest(baseline)
        # 采样进程单独定位数据库。排空前用同一格式核对项目、快照校验和及分组回执。
        snapshot = worker_backlog.load(baseline)
        db = target()
        require(
            plan.peers["db"].cid.startswith(db)
            and snapshot.target == hashlib.sha256(f"{PROJECT}/{db}".encode()).hexdigest()
            and snapshot.orphan_fees == 0
            and fingerprint(snapshot_report) == fingerprint(worker_backlog.report(snapshot))
            and baseline_digest(baseline) == baseline_hash,
            "数据库、积压基线或回执不一致，或存在无归属费用",
        )
        original["baseline"] = baseline_hash
        with (pending / "plan.json").open("x") as stream:
            json.dump(original, stream)
        identity = pending_identity(pending)
        require(set(identity) == {".", "plan.json", "baseline.json"}, "出现未知切换记录")
        require(prepare(args) == plan, "预检后现场已变化")
        require(pending_identity(pending) == identity, "排空前发布证据变化")
    except BaseException:
        check_lock(lock_fd)
        pending.rename(pending.with_name("cancelled-" + secrets.token_hex(16)))
        raise
    check_lock(lock_fd)
    switch_requested = False
    try:
        response = control(
            cid,
            "drain",
            "--owner",
            owner,
            "--timeout",
            str(args.timeout),
            timeout=args.timeout + 10,
        )
        require(
            response["state"] == "drained"
            and response["owner"] == owner
            and response["worker_id"] == plan.worker,
            "未确认原进程排空",
        )
        require(prepare(args, draining=(owner, plan.worker)) == plan, "排空期间发布基线变化")
        quiescent(plan.peers["db"].cid, plan.worker)
        gate(service)
        require(inventory(service) == (plan.old, plan.peers), "切换前实例变化")
        # 门禁和盘点会跨进程耗时，期间回退包、候选包及旧进程费用都可能变化。
        require(
            source_digest(source(plan.old), cid) == plan.rollback
            and source_digest(args.candidate_src) == plan.candidate,
            "切换前回退或候选源码变化",
        )
        require(baseline_digest(baseline) == baseline_hash, "排空期间积压基线变化")
        quiescent(plan.peers["db"].cid, plan.worker)
        drained(cid, owner, plan.worker)
        require(pending_identity(pending) == identity, "排空期间发布证据变化")
        check_lock(lock_fd)
        # 与超时分支互斥，先留切换意图。Compose 丢回执也不得按未切换解除阻断。
        plan_hash = fingerprint(original)
        with decision.open("x") as stream:
            json.dump({"phase": "switch_requested", "plan": plan_hash}, stream)
        check_lock(lock_fd)
        switch_requested = True
        compose(
            service,
            plan.config,
            "up",
            "-d",
            "--no-deps",
            "--no-build",
            "--pull",
            "never",
            "--wait",
            "--wait-timeout",
            "95",
        )
        check_lock(lock_fd)
        switched(service, plan, pending, baseline_hash, plan_hash)
    except DrainTimeout as exc:
        check_lock(lock_fd)
        receipt = exc.receipt
        require(
            receipt["worker_id"] == plan.worker and receipt["owner"] == owner,
            "排空超时回执与原进程或持有人不符",
        )
        with decision.open("x") as stream:
            json.dump(
                dict(
                    phase="drain_timeout",
                    plan=fingerprint(original),
                    worker=receipt["worker_id"],
                    owner_hash=fingerprint(receipt["owner"]),
                    baseline=baseline_hash,
                ),
                stream,
            )
        raise
    except BaseException:
        check_lock(lock_fd)
        restore(service, plan, owner, lock_fd)
        check_lock(lock_fd)
        if switch_requested:
            # Compose 应答失败后，即使此刻仍是旧实例，也不能证明替换一定未发生。
            raise Refused("已确认原进程接单，切换结果仍不明确，保留基线待核对") from None
        pending.rename(pending.with_name("cancelled-" + secrets.token_hex(16)))
        raise
    return verify_pending(service, pending, lock_fd)


def drained(cid: str, owner: str, worker: str) -> str:
    status = control(cid)
    require(
        status["state"] == "drained" and status["owner"] == owner and status["worker_id"] == worker,
        "原进程排空状态已变化",
    )
    return worker


def interrupted(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--service", choices=WORKERS, required=True, action="append")
    parser.add_argument("--compose-file", type=Path, action="append")
    parser.add_argument("--env-file", type=Path)
    parser.add_argument("--candidate-src", type=Path)
    parser.add_argument("--expect-plan")
    parser.add_argument("--timeout", type=int, default=300)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--execute", action="store_true")
    modes.add_argument("--verify", action="store_true")
    modes.add_argument("--verify-aborted", action="store_true")
    args = parser.parse_args(argv)
    if len(args.service) != 1 or args.timeout <= 0:
        parser.error("每次仅一个 Worker，排空超时须为正整数秒")
    args.service = args.service[0]
    verify = args.verify or args.verify_aborted
    if not verify and not (args.compose_file and args.env_file and args.candidate_src):
        parser.error("预检和执行须提供当前 Compose 配置链、环境文件和候选源码绝对路径")
    if args.execute and not HEX.fullmatch(args.expect_plan or ""):
        parser.error("执行须绑定只读预检返回的 --expect-plan")
    try:
        if args.execute or verify:
            with locked() as lock_fd:
                pending = mainline() / "data/worker-rollout/pending"
                if verify:
                    return verify_pending(
                        args.service, pending, lock_fd, aborted=args.verify_aborted
                    )
                require(not os.path.lexists(pending), "前一台尚未验收，禁止切换")
                require(pending.resolve() == pending, "发布目录含链接")
                plan = prepare(args)
                require(plan.summary()["plan"] == args.expect_plan, "预检计划已变化")
                return execute(args, plan, pending, lock_fd)
        print(json.dumps(prepare(args).summary()))
        return 0
    except Refused as exc:
        print(f"停止发布，{exc}", file=sys.stderr)
    except (
        KeyboardInterrupt,
        ValueError,
        KeyError,
        TypeError,
        OSError,
        RuntimeError,
        AttributeError,
        subprocess.SubprocessError,
    ) as exc:
        print(f"停止发布，检查未完成（{type(exc).__name__}）", file=sys.stderr)
    return 3


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, interrupted)
    signal.signal(signal.SIGHUP, interrupted)
    sys.exit(main())
