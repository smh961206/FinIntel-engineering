"""ADR-315 实时 Worker 本次交接。仅逐笔复核明确指定的外部评测，默认只读。"""

import argparse
import hashlib
import json
import os
from pathlib import Path

import worker_backlog as backlog
import worker_rollout as roll
from review_handoff_1229 import verify_web_change
from worker_rollout import Json, require

PLAN = "3b290d2d44fb57036f124ee896a24f70adaf5d20545bf87c8d01d866dfce2959"
BASELINE = "ddcaf091920c37fab553257ecd299c800260a67706dbb43dbffdb04dd001bf55"
OTHER = "worker-ecbcb40d42554853a3f92d698da146ee"
CASES = [
    (
        "c90eb966-111e-597f-b4d2-67038c51e048|prompt.test.reading|PT-026|"
        "e52234ed-f132-4720-b64e-f2390f4f7745|db6a6d29-3a2e-450b-a140-984f82fb43c9|"
        "2888f903-9e33-423d-aa6b-d5d290a4fcc2|0.00127304|reported|FAILED|t"
    ),
    (
        "211b46dc-285e-5668-bbe4-1fa4c0f6b324|prompt.test.summary|PT-010|"
        "646bdb64-4dfc-4f8f-8e1a-27bd6e15d181|45f70ac9-e372-43b3-b1f1-ba331979ee46|"
        "3f32e9d6-860e-452b-8757-50b9c61dcfd6|0.11281224|reported|VALIDATED|t"
    ),
    (
        "211b46dc-285e-5668-bbe4-1fa4c0f6b324|prompt.test.summary|PT-010|"
        "b0c429fa-9c40-4ce8-9ea0-ea5ef553ef2e|3539d794-52c6-4828-8579-e865f074fe2e|"
        "cafc6909-781e-4cff-ae7f-f78cb733b87d|0.11772672|reported|FAILED|t"
    ),
    (
        "04f636b7-dbd0-5af2-9df3-739e92a05850|prompt.test.topics|PT-003|"
        "daa8af67-6a85-4bbc-807f-090030241298|a3967ad6-a97f-40d3-bfc2-3e3e37231de2|"
        "93cf21e2-6746-4955-bd79-f647decfa4dd|0.00598136|reported|VALIDATED|t"
    ),
    (
        "04f636b7-dbd0-5af2-9df3-739e92a05850|prompt.test.topics|PT-003|"
        "35a5a3da-ee78-45f1-bdf3-9cfbcef75e45|c496be1d-0a3b-48fd-aaf2-23ac40365965|"
        "a7efdd20-4148-49fd-91e2-f80363d6bd40|0.01275560|reported|FAILED|t"
    ),
]

# 使用原积压查询的同一只读事务。扫描所有新增失败的全部尝试和账本，重复或缺失均拒绝。
REVIEW = """
SELECT 'review_rows';
SELECT (SELECT count(*) FROM tasks WHERE state NOT IN
          ('SUCCESS','FAILED','PARTIAL_SUCCESS','CANCELLED')),
       (SELECT count(*) FROM task_attempts WHERE state='RUNNING'),
       (SELECT count(*) FROM usage_reservations WHERE state NOT IN ('settled','released')),
       (SELECT count(*) FROM agent_runs WHERE state='RUNNING');
SELECT t.id,t.kind,r.agent_kind,r.id,u.id,l.id,l.budget_amount,l.quality,r.state,
 (t.state='FAILED' AND t.control='none' AND t.dispatch_generation=1
  AND t.workflow_key='prompt.review' AND t.rerun_of_task_id IS NULL
  AND a.state='FAILED' AND a.attempt_no=1 AND a.dispatch_generation=1
  AND a.worker_id=:'other' AND a.ended_at IS NOT NULL AND r.finished_at IS NOT NULL
  AND a.error->>'code'=t.control_reason AND u.state='settled'
  AND l.provider='deepseek' AND l.budget_currency='CNY'
  AND l.usage->>'simulated'='false' AND l.usage->>'real_supplier_spend'='true'
  AND NOT EXISTS (SELECT FROM tasks retry WHERE retry.rerun_of_task_id=t.id)
  AND (SELECT count(*) FROM outbox o WHERE o.topic='task.dispatch'
       AND o.payload->>'task_id'=t.id::text)=1
  AND EXISTS (SELECT FROM outbox o WHERE o.topic='task.dispatch'
       AND o.payload->>'task_id'=t.id::text AND o.published_at IS NOT NULL)
  AND t.control_reason='PROMPT_REVIEW_INCOMPLETE' AND r.model_snapshot->>'model_id'='deepseek-flash'
  AND t.result_manifest#>>'{failure,side_effect_state}'='confirmed'
  AND l.quality='reported' AND l.entry_key=u.request_key||':settle'
  AND l.native_amount=l.budget_amount AND l.budget_amount<=u.estimated_amount
  AND length(trim(l.provider_request_id))>0)
FROM tasks t LEFT JOIN task_attempts a ON a.task_id=t.id
 LEFT JOIN agent_runs r ON r.task_attempt_id=a.id
 LEFT JOIN usage_reservations u ON u.agent_run_id=r.id
 LEFT JOIN usage_ledger l ON l.reservation_id=u.id
WHERE t.created_at>=to_timestamp(1798531039.852045) AND t.state<>'SUCCESS'
ORDER BY t.created_at,t.id,r.created_at LIMIT 10;
SELECT count(distinct a.id),count(distinct l.provider_request_id),
       count(distinct r.input_manifest->>'prompt_version_ids'),
       count(distinct r.input_manifest->>'envelope_hash')
FROM tasks t JOIN task_attempts a ON a.task_id=t.id
 JOIN agent_runs r ON r.task_attempt_id=a.id
 JOIN usage_reservations u ON u.agent_run_id=r.id
 JOIN usage_ledger l ON l.reservation_id=u.id
WHERE t.created_at>=to_timestamp(1798531039.852045) AND t.state='FAILED'
GROUP BY t.id ORDER BY t.created_at,t.id;
"""


def decode(output: str) -> tuple[Json, list[str]]:
    # PostgreSQL json_agg 会在复合行之间插入换行。
    raw, rows = output.split("\nreview_rows\n")
    return roll.receipt(raw), rows.splitlines()


def observe(path: Path, db: str) -> tuple[Json, list[str]]:
    base = backlog.load(path)
    require(not base.tasks and base.at_us == 1798531039852045, "不是已审核的空基线")
    short_id = backlog.gate.target()
    require(db.startswith(short_id), "数据库实例不符")
    query = backlog.SQL.replace(
        "/* cohort */", "t.created_at>=to_timestamp(1798531039.852045)"
    )
    query = query.replace("/* limit */", str(backlog.LIMIT + 1))
    require(query.count("COMMIT;") == 1, "积压事务已变化")
    query = query.replace("COMMIT;", REVIEW + "COMMIT;").replace(
        "SET LOCAL search_path = pg_catalog;",
        "SET LOCAL search_path = pg_catalog,finintel;",
    )
    output = roll.output(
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
        stdin=query,
    )
    result, rows = decode(output)
    result["tasks"] = [backlog.Task(**row) for row in result["tasks"]]
    target = hashlib.sha256(f"{roll.PROJECT}/{short_id}".encode()).hexdigest()
    return backlog.report(backlog.Snapshot(target=target, **result), base), rows


def validate(ev: Json, report: Json, rows: list[str]) -> None:
    require(
        ev["service"] == "worker"
        and ev["plan"] == PLAN
        and ev["baseline"] == BASELINE
        and OTHER not in (ev["worker"], ev["old_worker"]),
        "服务、计划、基线或进程归属不符",
    )
    require(
        rows == ["0|0|0|0", *CASES, "1|1|1|1", "1|2|2|1", "1|2|2|1"],
        "在途、额外失败、派发或费用不符",
    )
    new = report["new"]
    require(
        report["version"] == 1
        and report["scope"] == "created_tasks_only"
        and report["status"] == "abnormal"
        and report["exit_code"] == 3
        and report["alerts"] == ["failed"]
        and report["old"]["total"] == 0
        and report["unattributed_reservations"]
        == report["baseline_unattributed_reservations"]
        == 0
        and new["failed"] == 3
        and new["success"] + 3 == new["total"]
        and new["blocked"]
        == new["reconciliation_required"]
        == new["missing"]
        == new["unfinished"]
        == new["lease_errors"]
        == 0
        and new["reservations"] == {"reserved": 0, "submitted": 0, "unknown": 0},
        "除已审核失败外还有异常",
    )


def review(archive: bool) -> None:
    pending = roll.mainline() / "data/worker-rollout/pending"
    dest = pending.with_name("external-failures-reviewed-" + PLAN)
    with roll.locked() as fd:
        identity = roll.pending_identity(pending)
        require(
            not os.path.lexists(dest)
            and {p.name for p in pending.iterdir()} == set(identity) - {"."},
            "已有归档或额外证据",
        )
        ev = roll.switched_evidence(pending)
        base = pending / "baseline.json"
        require(
            ev["plan"] == PLAN and roll.baseline_digest(base) == BASELINE,
            "不是指定交接",
        )
        roll.gate("worker")
        verify_web_change(
            roll.mainline(), ev, "worker", "tabs-web-7a0a29f3", "1272689b"
        )
        _, peers = roll.inventory("worker")
        db = peers["db"].cid
        require(
            roll.running(peers["batch-worker-1"].cid) == OTHER, "不能确认批处理进程"
        )
        roll.quiescent(db, ev["worker"])
        roll.gate("worker")
        verify_web_change(
            roll.mainline(), ev, "worker", "tabs-web-7a0a29f3", "1272689b"
        )
        report, rows = observe(base, db)
        validate(ev, report, rows)
        require(
            roll.switched_evidence(pending) == ev
            and roll.pending_identity(pending) == identity
            and roll.baseline_digest(base) == BASELINE,
            "交接证据变更",
        )
        roll.check_lock(fd)
        record = {
            "state": "reviewed_with_external_failures",
            "release_passed": False,
            "plan": PLAN,
            "worker": ev["worker"],
            "other": OTHER,
            "web_receipts": ["tabs-web-7a0a29f3", "tabs-web-1272689b"],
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
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--archive", action="store_true")
    os.umask(0o077)
    review(parser.parse_args().archive)
