"""ADR-331 本次指定两笔已核账外部失败的独立交接复核。默认只读，不替代发布验收。"""

import argparse
import json
import os
import subprocess
import sys
from dataclasses import asdict
from pathlib import Path

import worker_rollout as roll
from worker_rollout import Json, require

SERVICE = "batch-worker-1"
PLAN = "4ad226b02148b083ff51192849b3cb8ab1949f246591a4b75d5da9b872b5363a"
BASELINE = "39df9748cd83aa5de8645aa798349a37aa2a2d801cbd987ca780fbca681aa052"
OTHER = "worker-19b8784409854984b02c0d6f241b9909"
# 仅允许这两张各有唯一失败尝试、唯一模型调用和唯一核账记录的正式评测单。
CASES = [
    (
        "8425516c-1d67-539b-b562-a5be418fbd46|prompt.test.reading|PT-026|"
        "fbb9316e-069e-444e-88d1-8d063e7b29e1|6c1cf4a1-919f-476e-8316-e720abeee9ec|"
        "82b37018-d41e-408b-9db0-eec240065d08|0.08264000"
    ),
    (
        "502e4603-d854-5f2f-9ce1-22dbf6e246fe|prompt.test.summary|PT-010|"
        "f48c3de0-a943-42dc-a8c1-bcdc94e08a9a|13239e9e-2a24-4685-addc-22c7b8068810|"
        "4f8b987b-09c7-4915-bdf9-768e8583a164|0.23052800"
    ),
]

SQL = """
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SET LOCAL ROLE finintel_app;
SET LOCAL search_path=pg_catalog,finintel;
SET LOCAL lock_timeout='500ms';
SET LOCAL statement_timeout='4s';
SELECT (SELECT count(*) FROM tasks WHERE state NOT IN
           ('SUCCESS','FAILED','PARTIAL_SUCCESS','CANCELLED')),
       (SELECT count(*) FROM task_attempts WHERE state='RUNNING'),
       (SELECT count(*) FROM usage_reservations WHERE state NOT IN ('settled','released')),
       (SELECT count(*) FROM agent_runs WHERE state='RUNNING');
SELECT t.id,t.kind,r.agent_kind,r.id,u.id,l.id,l.budget_amount,
    (t.state='FAILED' AND t.control='none' AND t.dispatch_generation=1
     AND t.workflow_key='prompt.review' AND t.control_reason='PROMPT_REVIEW_UNKNOWN_USAGE'
     AND a.state='FAILED' AND a.ended_at IS NOT NULL AND a.worker_id=:'other'
     AND a.error->>'code'=t.control_reason
     AND r.state='UNKNOWN_EXTERNAL' AND r.finished_at IS NOT NULL
     AND r.model_snapshot->>'model_id'='deepseek-flash'
     AND u.state='settled' AND u.estimated_amount=l.budget_amount
     AND l.quality='reconciled' AND l.provider='deepseek' AND l.budget_currency='CNY'
     AND l.pricing_snapshot->>'basis'='reservation_estimated_upper_bound'
     AND l.usage->>'basis'='reserved_upper_bound'
     AND h.actor='operator' AND h.changes->>'reservation_id'=u.id::text
     AND h.changes->>'ledger_id'=l.id::text AND h.changes->>'basis'='reserved_upper_bound'
     AND length(trim(h.changes->>'evidence'))>0
     AND (h.changes->>'amount')::numeric=l.budget_amount)
FROM tasks t LEFT JOIN task_attempts a ON a.task_id=t.id
 LEFT JOIN agent_runs r ON r.task_attempt_id=a.id
 LEFT JOIN usage_reservations u ON u.agent_run_id=r.id
 LEFT JOIN usage_ledger l ON l.reservation_id=u.id
 LEFT JOIN audit_log h ON h.object_id=t.id AND h.operation='live.unknown_reconciled'
WHERE t.id=:'first' OR t.created_at >= to_timestamp(1798529194.710875)
ORDER BY t.created_at,t.id;
COMMIT;
"""


def check_pair(evidence: Json, report: Json, rows: list[str]) -> None:
    require(
        evidence["service"] == SERVICE
        and evidence["plan"] == PLAN
        and evidence["baseline"] == BASELINE
        and OTHER not in (evidence["worker"], evidence["old_worker"]),
        "非本次交接或任务归属不符",
    )
    require(
        rows == ["0|0|0|0", *(case + "|t" for case in CASES)],
        "存在在途、额外任务、尝试、费用或审计不符",
    )
    require(
        report["version"] == 1
        and report["scope"] == "created_tasks_only"
        and report["status"] == "abnormal"
        and report["exit_code"] == 3
        and report["alerts"] == ["blocked", "failed", "reconciliation_required"]
        and report["unattributed_reservations"]
        == report["baseline_unattributed_reservations"]
        == 0
        and set(report["stages"]) == {"other"}
        and report["stages"]["other"]["redispatched_old"] == 0,
        "原报告不符合指定失败现场",
    )
    for group in (report["old"], report["new"]):
        require(
            group["states"] == {"FAILED": 1}
            and group["total"]
            == group["failed"]
            == group["blocked"]
            == group["reconciliation_required"]
            == 1
            and group["missing"] == group["lease_errors"] == group["unfinished"] == 0
            and group["reservations"] == {"reserved": 0, "submitted": 0, "unknown": 0},
            "存在非指定失败、租约或费用问题",
        )


def verify_workers_and_web(root: Path, ev: Json) -> None:
    verify_web_change(root, ev, SERVICE, "quality-web-0691ef5d", "563cf967")


def verify_web_change(
    root: Path, ev: Json, service: str, previous: str, revision: str
) -> None:
    # 此后 Web 独立更新过一次。两次 Web 发布回执要与交接前后两个完整指纹同时吻合。
    releases = root / "data/releases"
    prior = roll.receipt(roll.read_record(releases / previous / "web.verified.json"))
    updated = releases / f"tabs-web-{revision}"
    proof = roll.receipt(roll.read_record(updated / "web.verified.json"))
    preflight = roll.receipt(roll.read_record(updated / "preflight.json"))
    current, peers = roll.inventory(service)
    web = peers["web"]
    live = {k: asdict(v) for k, v in peers.items()}
    worker = asdict(current)
    static = "/usr/share/nginx/html"
    require(
        prior["active"] == proof["old"] == preflight["old"]
        and prior["newconfig"] == proof["oldconfig"]
        and prior["candidate"] == proof["source"]
        and proof["newconfig"] == web.config
        and proof["active"] == web.cid
        and proof["started"] == web.started
        and not web.restarts
        and proof["others_unchanged"] == 8
        and proof["health"] == "ok"
        and proof["revision"] == revision
        and proof["candidate"] == web.mounts[static]["Source"]
        and proof["after"] == roll.fingerprint({**live, service: worker})
        and proof["peers"]
        == roll.fingerprint(
            {k: v for k, v in {**live, service: worker}.items() if k != "web"}
        ),
        "Web 独立发布回执或运行实例不符",
    )
    old_web = asdict(web)
    old_web.update(
        cid=prior["active"], config=prior["newconfig"], started=prior["started"]
    )
    old_web["mounts"][static]["Source"] = prior["candidate"]
    before = {**live, "web": old_web}
    require(
        roll.fingerprint(before) == ev["peers"]
        and roll.fingerprint({**before, service: worker}) == preflight["inventory"],
        "Web 变更不能完整解释交接以来的实例差异",
    )
    require(
        current.cid == ev["target"]
        and roll.fingerprint(worker) == ev["instance"]
        and roll.source_digest(roll.source(current), current.cid) == ev["candidate"]
        and roll.running(current.cid) == ev["worker"],
        "接单进程或源码变化",
    )
    roll.quiescent(peers["db"].cid, ev["old_worker"])


def review(archive: bool) -> None:
    root = roll.mainline()
    pending = root / "data/worker-rollout/pending"
    dest = pending.with_name("external-failures-reviewed-" + PLAN)
    with roll.locked() as fd:
        identity = roll.pending_identity(pending)
        require(not os.path.lexists(dest), "已复核")
        require(
            {p.name for p in pending.iterdir()} == set(identity) - {"."}, "额外记录"
        )
        ev = roll.switched_evidence(pending)
        baseline = pending / "baseline.json"
        require(roll.baseline_digest(baseline) == BASELINE, "交接基线改变")
        roll.gate(SERVICE)
        verify_workers_and_web(root, ev)
        current, peers = roll.inventory(SERVICE)
        db = peers["db"].cid
        roll.quiescent(db, ev["worker"])
        others = [roll.running(peers[k].cid) for k in roll.WORKERS if k != SERVICE]
        require(others.count(OTHER) == 1, "不能证明失败来自另一台实例")
        result = subprocess.run(
            [
                sys.executable,
                "-B",
                str(root / "scripts/worker_backlog.py"),
                "verify",
                "--baseline",
                str(baseline),
            ],
            check=False,
            capture_output=True,
            timeout=60,
        )
        require(result.returncode == 3, "须走原复核或人工检查")
        report = roll.receipt(result.stdout)
        roll.gate(SERVICE)
        verify_workers_and_web(root, ev)
        require(roll.inventory(SERVICE) == (current, peers), "实例改变")
        require(
            roll.switched_evidence(pending) == ev
            and roll.baseline_digest(baseline) == BASELINE,
            "证据变化",
        )
        rows = roll.output(
            "docker",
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
            "-v",
            f"other={OTHER}",
            "-v",
            "first=" + CASES[0].split("|")[0],
            stdin=SQL,
        ).splitlines()
        check_pair(ev, report, rows)
        require(roll.pending_identity(pending) == identity, "原交接记录改变")
        roll.check_lock(fd)
        record = {
            "state": "reviewed_with_external_failures",
            "release_passed": False,
            "plan": PLAN,
            "worker": ev["worker"],
            "other": OTHER,
            "reviewed": CASES,
            "backlog": report,
        }
        if archive:
            with (pending / "external-review.json").open("x") as stream:
                json.dump(record, stream, sort_keys=True)
                stream.flush()
                os.fsync(stream.fileno())
            pending.rename(dest)
        print(record["state"], "已归档" if archive else "只读", report["checked_at"])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", action="store_true")
    os.umask(0o077)
    review(parser.parse_args().archive)
