"""M1-14 部署前后按业务任务只读验收。独立运行，无须导入应用或连接模型。

python scripts/worker_backlog.py snapshot --output /私有目录/部署前.json
python scripts/worker_backlog.py verify --baseline /私有目录/部署前.json

只跟踪已建 Task。基线收录所有非终态任务及未结费用关联任务，核验另查区间新增。
未建单媒体、模型质量和供应商是否重复扣费均不在证明范围。
标准输出为一份脱敏 JSON。快照写入成功返回 0。核验完成返回 0，仍在追赶返回 2，
异常或无法证明返回 3。不改写基线。速率为两次观测间的任务数/分钟，不代表调用次数。
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import stat
import subprocess
from collections import Counter
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn
from uuid import UUID

import check_live_recovery as gate

VERSION = 1
LIMIT = 5000
MAX_BYTES = 4 * 1024 * 1024
MINUTE = 60_000_000
# 本 CLI 的观测窗口，不修改业务超时、任务状态或重试策略。
WATCH_US = 10 * MINUTE
TERMINAL = {"SUCCESS", "PARTIAL_SUCCESS", "CANCELLED", "FAILED"}
ACTIVE = {
    "PENDING",
    "QUEUED",
    "RUNNING",
    "WAITING_DEPENDENCY",
    "WAITING_BUDGET",
    "WAITING_AUTH",
    "RETRY_WAITING",
}
CONTROLS = {"none", "pause_requested", "paused", "cancel_requested"}
STAGES = {
    "live_segment.asr",
    "live_segment.correct",
    "transcript.reading_layout",
    "live.topics",
    "live.summary",
    "legacy.final_timeline",
    "live.analysis",
    "other",
}
Json = dict[str, Any]


class Invalid(ValueError):
    """只允许固定错误码进入标准输出。"""


def require(ok: bool, code: str = "invalid_evidence") -> None:
    if not ok:
        raise Invalid(code)


@dataclass(frozen=True)
class Task:
    id: str
    stage: str
    state: str
    control: str
    created_us: int
    updated_us: int
    sequence_no: int | None
    start_ms: int | None
    reserved: int
    submitted: int
    unknown: int
    hold: bool
    lease_error: bool
    dispatch_generation: int = 0
    available_us: int | None = None  # 旧 v1 基线未采集，不能从创建时间推测是否到期。

    def __post_init__(self) -> None:
        require(isinstance(self.id, str) and str(UUID(self.id)) == self.id)
        require(self.stage in STAGES and self.state in ACTIVE | TERMINAL)
        require(self.control in CONTROLS)
        require(type(self.hold) is bool and type(self.lease_error) is bool)
        for n in (
            self.dispatch_generation,
            self.created_us,
            self.updated_us,
            self.reserved,
            self.submitted,
            self.unknown,
        ):
            require(type(n) is int and n >= 0)
        for pos in (self.sequence_no, self.start_ms):
            require(pos is None or (type(pos) is int and pos >= 0))
        require(0 < self.created_us <= self.updated_us)
        at = self.available_us
        require(at is None or (type(at) is int and 0 < at < 2**53))

    @property
    def watch_from(self) -> int:
        # 对运行中任务仍看实际心跳。旧快照缺到期时间时保持原来的告警门槛。
        if self.open and self.state != "RUNNING" and self.available_us is not None:
            return max(self.created_us, self.available_us)
        return self.created_us

    @property
    def open(self) -> bool:
        return self.state in ACTIVE

    @property
    def reconcile(self) -> bool:
        # 运行中已提交的调用可正常等待。任务退出后仍未决、显式未知不可当作完成。
        return bool(
            self.hold
            or self.unknown
            or (self.state != "RUNNING" and (self.submitted or self.reserved))
        )

    @property
    def blocked(self) -> bool:
        return (
            self.reconcile
            or self.control != "none"
            or self.state in {"WAITING_AUTH", "WAITING_BUDGET"}
        )


@dataclass(frozen=True)
class Snapshot:
    target: str
    at_us: int
    total: int
    orphan_fees: int
    tasks: list[Task]

    def __post_init__(self) -> None:
        require(
            isinstance(self.target, str)
            and len(self.target) == 64
            and all(c in "0123456789abcdef" for c in self.target)
        )
        require(type(self.at_us) is int and 0 < self.at_us < 2**53)
        require(type(self.total) is int and self.total >= len(self.tasks))
        require(type(self.orphan_fees) is int and self.orphan_fees >= 0)
        require(len(self.tasks) <= LIMIT, "observation_limit")
        require(len({t.id for t in self.tasks}) == len(self.tasks))
        require(all(t.updated_us <= self.at_us for t in self.tasks), "inconsistent_clock")


# 一条一致性查询。先限额选 ID，之后才解析少量白名单位置字段。所有尝试的预留
# 按 runtime.ledger_usage.reservation_runs 归属。禁止返回正文、错误、路径、调用键或金额。
# 同时对照任务总数，检测长事务在基线之后提交但 created_at 早于基线等不可证明情形。
SQL = """
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL search_path = pg_catalog;
SET LOCAL statement_timeout = '3s';
SET LOCAL lock_timeout = '250ms';
SET LOCAL max_parallel_workers_per_gather = 0;
SET LOCAL work_mem = '4MB';
WITH fees AS MATERIALIZED (
    SELECT a.task_id,
           count(*) FILTER (WHERE u.state='reserved') AS reserved,
           count(*) FILTER (WHERE u.state='submitted') AS submitted,
           count(*) FILTER (WHERE u.state='unknown') AS unknown_count,
           bool_or(a.state IS DISTINCT FROM 'RUNNING') AS prior_unsettled
    FROM finintel.usage_reservations u
    LEFT JOIN finintel.tool_calls tc ON tc.id=u.tool_call_id
    LEFT JOIN finintel.agent_runs r ON r.id=coalesce(u.agent_run_id,tc.agent_run_id)
    LEFT JOIN finintel.task_attempts a ON a.id=r.task_attempt_id
    WHERE u.state IN ('reserved','submitted','unknown')
    GROUP BY a.task_id
), selected AS MATERIALIZED (
    SELECT t.id FROM finintel.tasks t
    WHERE t.state NOT IN ('SUCCESS','FAILED','CANCELLED','PARTIAL_SUCCESS')
       OR t.id IN (SELECT task_id FROM fees WHERE task_id IS NOT NULL)
       OR t.control_reason='unknown_external_side_effect'
       OR /* cohort */
    LIMIT /* limit */
), inputs AS (
    SELECT t.*, t.input_manifest->'semantic_inputs' AS sem
    FROM selected s JOIN finintel.tasks t ON t.id=s.id
), observations AS (
    SELECT t.id,
        CASE WHEN t.kind='timeline.delta' THEN 'live.topics'
             WHEN t.kind IN ('live.summary','live.analysis') THEN
                CASE t.sem->>'code' WHEN 'PT-003' THEN 'live.topics'
                    WHEN 'PT-004' THEN 'legacy.final_timeline'
                    WHEN 'PT-010' THEN 'live.summary' ELSE t.kind END
             WHEN t.kind IN ('live_segment.asr','live_segment.correct',
                             'transcript.reading_layout','live.topics') THEN t.kind
             ELSE 'other' END AS stage,
        t.state, t.control, t.dispatch_generation,
        (extract(epoch FROM t.created_at)*1000000)::bigint AS created_us,
        (extract(epoch FROM t.available_at)*1000000)::bigint AS available_us,
        (extract(epoch FROM t.updated_at)*1000000)::bigint AS updated_us,
        CASE WHEN t.kind='live_segment.asr' AND t.sem->>'sequence_no' ~ '^[0-9]{1,12}$'
                 THEN (t.sem->>'sequence_no')::bigint
             WHEN t.kind='transcript.reading_layout' AND t.sem->>'window' ~ '^[0-9]{1,12}$'
                 THEN (t.sem->>'window')::bigint * 6
             ELSE seg.sequence_no END AS sequence_no,
        CASE WHEN t.kind='live_segment.asr'
                  AND t.sem#>>'{audio,start_ms}' ~ '^[0-9]{1,12}$'
                  AND t.sem#>>'{audio,sample_count}' ~ '^[1-9][0-9]{0,11}$'
                 THEN (t.sem#>>'{audio,start_ms}')::bigint
             ELSE seg.start_ms END AS start_ms,
        coalesce(f.reserved,0) AS reserved, coalesce(f.submitted,0) AS submitted,
        coalesce(f.unknown_count,0) AS unknown,
        coalesce(f.prior_unsettled OR t.control_reason='unknown_external_side_effect'
           OR t.result_manifest->>'manual_reconciliation_required'='true'
           OR t.result_manifest->>'side_effect_state'='unknown'
           OR (t.state<>'RUNNING' AND t.result_manifest->>'side_effect_state'='submitted')
           OR t.result_manifest#>>'{failure,side_effect_state}' IN ('submitted','unknown')
           OR t.result_manifest#>>'{recovery,side_effect_state}' IN ('submitted','unknown'),
           false) AS hold,
        ((t.state='RUNNING') <> (a.id IS NOT NULL)
          OR (a.id IS NOT NULL AND (a.lease_expires_at <= statement_timestamp()
              OR a.dispatch_generation <> t.dispatch_generation))) AS lease_error
    FROM inputs t
    LEFT JOIN fees f ON f.task_id=t.id
    LEFT JOIN finintel.task_attempts a ON a.task_id=t.id AND a.state='RUNNING'
    LEFT JOIN finintel.transcript_segments seg ON t.kind='live_segment.correct'
        AND seg.content_id=t.content_id AND seg.id=CASE
            WHEN coalesce(t.sem#>>'{correction,segment_id}',t.sem->>'segment_id')
              ~ '^[0-9a-fA-F]{8}(-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$'
            THEN coalesce(t.sem#>>'{correction,segment_id}',t.sem->>'segment_id')::uuid END
)
SELECT json_build_object(
    'at_us',(extract(epoch FROM statement_timestamp())*1000000)::bigint,
    'total',(SELECT count(*) FROM finintel.tasks),
    'orphan_fees',coalesce(
        (SELECT reserved+submitted+unknown_count FROM fees WHERE task_id IS NULL),0),
    'tasks',coalesce((SELECT json_agg(o ORDER BY created_us,id) FROM observations o),'[]'::json)
);
COMMIT;
"""


def observe(base: Snapshot | None) -> Snapshot:
    db = gate.target()
    target = hashlib.sha256(f"{gate.PROJECT}/{db}".encode()).hexdigest()
    cohort = "false"
    if base is not None:
        require(base.target == target, "target_changed")
        # 只接受规范 UUID 与已验证的正整数。通过 stdin 发送，不出现在命令行。
        ids = ",".join(f"'{UUID(t.id)}'" for t in base.tasks)
        cohort = (
            f"t.id=ANY(ARRAY[{ids}]::uuid[]) OR t.created_at >= "
            f"timestamptz 'epoch' + {base.at_us} * interval '1 microsecond'"
        )
    raw = gate.docker(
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
        query=SQL.replace("/* cohort */", cohort).replace("/* limit */", str(LIMIT + 1)),
    )
    require(gate.target() == db, "target_changed")
    data = json.loads(raw)
    require(isinstance(data, dict) and isinstance(data.get("tasks"), list))
    data["tasks"] = [Task(**row) for row in data["tasks"]]
    return Snapshot(target=target, **data)


def encode(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def save(path: Path, snap: Snapshot) -> None:
    data = {"version": VERSION, **asdict(snap)}
    for row in data["tasks"]:
        if row["available_us"] is None:
            del row["available_us"]
    data["sha256"] = hashlib.sha256(encode(data)).hexdigest()
    raw = encode(data)
    require(len(raw) <= MAX_BYTES, "observation_limit")
    # 只新建，拒绝覆写已有证据或跟随软链接。写入失败的残片无法通过校验。
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
    with os.fdopen(fd, "wb") as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(fd)


def load(path: Path) -> Snapshot:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as stream:
        st = os.fstat(fd)
        require(
            stat.S_ISREG(st.st_mode)
            and st.st_uid == os.geteuid()
            and st.st_nlink == 1
            and not st.st_mode & 0o077
            and st.st_size <= MAX_BYTES,
            "unsafe_baseline",
        )
        raw = stream.read(MAX_BYTES + 1)
    data = json.loads(raw)
    require(isinstance(data, dict) and raw == encode(data), "invalid_baseline")
    checksum = data.pop("sha256")
    require(checksum == hashlib.sha256(encode(data)).hexdigest(), "invalid_baseline")
    require(
        type(data["version"]) is int and data.pop("version") == VERSION,
        "invalid_version",
    )
    require(isinstance(data["tasks"], list))
    data["tasks"] = [Task(**row) for row in data["tasks"]]
    return Snapshot(**data)


def position(t: Task, now: int) -> Json:
    return {
        "ref": hashlib.sha256(t.id.encode()).hexdigest()[:12],
        "state": t.state,
        "dispatch_generation": t.dispatch_generation,
        "age_s": round((now - t.created_us) / 1e6, 3),
        "unchanged_s": round((now - t.updated_us) / 1e6, 3),
        "sequence_no": t.sequence_no,
        "start_ms": t.start_ms,
    }


def counts(tasks: list[Task], now: int, missing: Sequence[Task] = ()) -> Json:
    states = Counter(t.state for t in tasks)
    pending = [t for t in tasks if t.open]
    oldest = min(pending, key=lambda t: (t.created_us, t.id), default=None)
    # 仅时间到期的候选。任务锁内仍须复核依赖、容量、费用和代次。
    due = [
        t
        for t in pending
        if t.available_us is not None
        and t.watch_from <= now
        and t.state in {"PENDING", "RETRY_WAITING", "QUEUED"}
        and not t.blocked
        and not t.lease_error
    ]
    first = min(due, key=lambda t: (max(t.watch_from, t.updated_us), t.id), default=None)
    oldest_due = None
    if first is not None:
        wait = now - max(first.watch_from, first.updated_us)
        oldest_due = {**position(first, now), "due_wait_s": round(wait / 1e6, 3)}
    # 到达顺序可能和分片顺序相反。位置是各自素材内的相对偏移，不能相加为覆盖率。
    earliest = min(
        (t for t in pending if t.start_ms is not None or t.sequence_no is not None),
        key=lambda t: (t.start_ms is None, t.start_ms, t.sequence_no is None, t.sequence_no, t.id),
        default=None,
    )
    return {
        "total": len(tasks) + len(missing),
        "success": states["SUCCESS"],
        "unfinished": sum(t.open for t in tasks),
        "failed": states["FAILED"],
        "cancelled": states["CANCELLED"],
        "partial": states["PARTIAL_SUCCESS"],
        "missing": len(missing),
        # 失踪任务的在途预留也无法确认结算，单列任务数，避免混入当前费用观测。
        "missing_with_unverified_fees": sum(
            bool(t.hold or t.unknown or t.submitted or t.reserved) for t in missing
        ),
        "blocked": sum(t.blocked for t in tasks),
        "reconciliation_required": sum(t.reconcile for t in tasks),
        "reservations": {
            k: sum(getattr(t, k) for t in tasks) for k in ("reserved", "submitted", "unknown")
        },
        "lease_errors": sum(t.lease_error for t in tasks),
        "states": dict(states),
        "future_waiting": sum(t.watch_from > now for t in pending),
        "due_waiting": len(due),
        "oldest_due": oldest_due,
        "oldest_unfinished": position(oldest, now) if oldest else None,
        "earliest_position": position(earliest, now) if earliest else None,
    }


def report(snap: Snapshot, base: Snapshot | None = None) -> Json:
    """快照与 verify 使用同一套分组。只认原 UUID 达到 SUCCESS，替代任务不能冲销。"""
    previous = base if base is not None else snap
    require(previous.target == snap.target, "target_changed")
    elapsed = snap.at_us - previous.at_us
    require(base is None or elapsed > 0, "inconsistent_clock")
    before = {t.id: t for t in previous.tasks}
    after = {t.id: t for t in snap.tasks}
    missing = [t for t in previous.tasks if t.id not in after]
    old = [t for t in snap.tasks if t.id in before]
    new = [t for t in snap.tasks if t.id not in before]
    alerts: set[str] = set()
    if missing:
        alerts.add("missing_tasks")
    if snap.total != previous.total + len(new) or any(t.created_us < previous.at_us for t in new):
        alerts.add("cohort_mismatch")
    for t in old:
        prior = before[t.id]
        if prior.open and not t.open and t.updated_us < previous.at_us:
            alerts.add("inconsistent_clock")
        if (
            (t.stage, t.created_us, t.sequence_no, t.start_ms)
            != (prior.stage, prior.created_us, prior.sequence_no, prior.start_ms)
            or t.updated_us < prior.updated_us
            or t.dispatch_generation < prior.dispatch_generation
        ):
            alerts.add("identity_mismatch")
        if not prior.open and t.state != prior.state:
            alerts.add("terminal_changed")
    old_stats = counts(old, snap.at_us, missing)
    new_stats = counts(new, snap.at_us)
    if (previous.orphan_fees and not snap.orphan_fees) or old_stats["missing_with_unverified_fees"]:
        alerts.add("unverified_baseline_reservations")
    if snap.orphan_fees:
        alerts.add("unattributed_reservations")

    for stats in (old_stats, new_stats):
        for name in (
            "failed",
            "cancelled",
            "partial",
            "blocked",
            "reconciliation_required",
            "lease_errors",
        ):
            if stats[name]:
                alerts.add(name)
    stages = {}
    catching_up = bool(old_stats["unfinished"])
    for stage in sorted({t.stage for t in [*previous.tasks, *new]}):
        initial = [t for t in previous.tasks if t.stage == stage]
        # 即便存在异常换阶段，也按原阶段对账，防止错把同一 ID 算成另一阶段的完成。
        prior_batch = [t for t in old if before[t.id].stage == stage]
        arrivals = [t for t in new if t.stage == stage]
        stage_old = counts(prior_batch, snap.at_us, [t for t in missing if t.stage == stage])
        stage_new = counts(arrivals, snap.at_us)
        if stage_new["unfinished"] and (not stage_new["success"] or stage_new["future_waiting"]):
            catching_up = True
        successes = [
            t
            for t in prior_batch + arrivals
            if t.state == "SUCCESS" and (t.id not in before or before[t.id].open)
        ]
        start_open = sum(t.open for t in initial)
        end_open = stage_old["unfinished"] + stage_new["unfinished"]
        growth = end_open - start_open
        # 两个半窗分别核对到达和成功，避免把刚来的突发批次误报为长期过载。
        midpoint = previous.at_us + elapsed // 2
        # 总流入、净积压仍包括未到期任务，只有已到期的流入参与持续过载判断。
        arrived = [t for t in arrivals if t.watch_from <= snap.at_us]
        early_in = sum(t.watch_from < midpoint for t in arrived)
        early_out = sum(t.updated_us < midpoint for t in successes)
        sustained = (
            elapsed >= WATCH_US
            and growth > 0
            and early_in > early_out
            and len(arrived) - early_in > len(successes) - early_out
        )
        stalled = elapsed >= WATCH_US and any(
            t.open and max(t.updated_us, t.watch_from) <= snap.at_us - WATCH_US
            for t in prior_batch + arrivals
        )
        no_old_progress = (
            elapsed >= WATCH_US
            and stage_old["unfinished"] == start_open
            and any(t.open and t.watch_from <= snap.at_us - WATCH_US for t in prior_batch)
        )
        if no_old_progress:
            alerts.add("old_batch_not_draining")
        if sustained:
            alerts.add("sustained_backlog_growth")
        if stalled:
            alerts.add("stalled_tasks")
        stages[stage] = {
            "old": stage_old,
            "new": stage_new,
            "initial_unfinished": start_open,
            "redispatched_old": sum(
                t.dispatch_generation > before[t.id].dispatch_generation for t in prior_batch
            ),
            "backlog_delta": growth,
            "completed": len(successes),
            "arrivals_per_min": round(len(arrivals) * MINUTE / elapsed, 4) if elapsed else None,
            "throughput_per_min": round(len(successes) * MINUTE / elapsed, 4) if elapsed else None,
            "growth_per_min": round(growth * MINUTE / elapsed, 4) if elapsed else None,
            "sustained_growth": sustained,
            "stalled": stalled,
            "old_batch_not_draining": no_old_progress,
        }

    if base is None:
        status, code = "snapshot", 0
    elif alerts:
        status, code = "abnormal", 3
    elif catching_up:
        status, code = "catching_up", 2
    else:
        status, code = "complete", 0
    return {
        "version": VERSION,
        "status": status,
        "scope": "created_tasks_only",
        "media_coverage_verified": False,
        "exit_code": code,
        "checked_at": datetime.fromtimestamp(snap.at_us / 1e6, UTC).isoformat(),
        "elapsed_s": round(elapsed / 1e6, 3),
        "watch_window_s": WATCH_US // 1_000_000,
        "old": old_stats,
        "new": new_stats,
        "stages": stages,
        "unattributed_reservations": snap.orphan_fees,
        "baseline_unattributed_reservations": previous.orphan_fees,
        "alerts": sorted(alerts),
    }


class Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        raise Invalid("invalid_arguments")


def main(argv: list[str] | None = None) -> int:
    parser = Parser(description=__doc__, allow_abbrev=False)
    commands = parser.add_subparsers(dest="action", required=True)
    commands.add_parser("snapshot", allow_abbrev=False).add_argument(
        "--output", type=Path, required=True
    )
    commands.add_parser("verify", allow_abbrev=False).add_argument(
        "--baseline", type=Path, required=True
    )
    try:
        args = parser.parse_args(argv)
        base = load(args.baseline) if args.action == "verify" else None
        current = observe(base)
        result = report(current, base)
        if base is None:
            save(args.output, current)
    except (
        OSError,
        ValueError,
        KeyError,
        TypeError,
        OverflowError,
        RecursionError,
        subprocess.SubprocessError,
    ) as exc:
        # Docker、psql、文件名和任意原始异常均可能含用户数据。
        reason = str(exc) if isinstance(exc, Invalid) else "observation_unavailable"
        result = {
            "version": VERSION,
            "status": "indeterminate",
            "exit_code": 3,
            "alerts": [reason],
        }
    print(encode(result).decode())
    return int(result["exit_code"])


if __name__ == "__main__":
    raise SystemExit(main())
