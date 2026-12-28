"""按只读计划收尾历史孤立运行。禁止改写业务任务、交付或费用。"""

import argparse
import asyncio
import hashlib
import json
from typing import Any

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import AuditLog

# 仅处理已有明确终态且不含工具调用的历史运行。对账取消须有人工决定。
_CANDIDATES = """
SELECT g.id, g.agent_kind, t.id AS task_id, t.revision, t.control_reason, t.state,
       a.id AS attempt_id, a.state AS attempt_state, a.ended_at,
       t.result_manifest #>> '{failure,side_effect_state}' AS effect
FROM finintel.tasks t
JOIN finintel.task_attempts a ON t.id=a.task_id
JOIN finintel.agent_runs g ON a.id=g.task_attempt_id
WHERE g.state='RUNNING' AND g.finished_at IS NULL
AND a.ended_at BETWEEN g.created_at AND now() - interval '10 minutes'
AND ((t.state='FAILED' AND a.state='FAILED' AND t.control_reason IN
      ('INVALID_ANALYSIS','EXECUTION_EXCEPTION'))
 OR (t.state='CANCELLED' AND
     ((a.state='CANCELLED' AND t.control_reason='input_superseded')
       OR (a.state='LOST' AND t.control_reason='manual_reconcile_cancelled'))))
AND NOT EXISTS (SELECT 1 FROM finintel.task_attempts x WHERE x.task_id=t.id
                AND (x.ended_at IS NULL OR x.state='RUNNING' OR x.attempt_no>a.attempt_no))
AND NOT EXISTS (SELECT 1 FROM finintel.tool_calls c WHERE c.agent_run_id=g.id)
AND NOT EXISTS (SELECT 1 FROM finintel.document_versions v WHERE v.agent_run_id=g.id)
ORDER BY g.id
"""
_RECEIPTS = """
SELECT r.id,r.state,ARRAY(SELECT l.quality FROM finintel.usage_ledger l
    WHERE l.reservation_id=r.id ORDER BY l.id) AS receipts
FROM finintel.usage_reservations r WHERE r.agent_run_id=:id ORDER BY r.id
"""


def verified(state: str, receipts: list[str]) -> bool:
    if state == "released":
        return not receipts
    return state == "settled" and bool(receipts) and set(receipts) <= {"reported", "reconciled"}


async def close_runs(db: AsyncSession, apply: str | None = None) -> dict[str, Any]:
    await db.execute(
        text("SET TRANSACTION ISOLATION LEVEL SERIALIZABLE" + ("" if apply else " READ ONLY"))
    )
    await db.execute(text("SET LOCAL lock_timeout='500ms'"))
    await db.execute(text("SET LOCAL statement_timeout='5s'"))
    await db.execute(text("SET LOCAL TIME ZONE 'UTC'"))
    rows = (
        (await db.execute(text(_CANDIDATES + (" FOR UPDATE OF t,a,g NOWAIT" if apply else ""))))
        .mappings()
        .all()
    )
    plan = []
    for row in rows:
        receipts = (
            (
                await db.execute(
                    text(_RECEIPTS + (" FOR UPDATE NOWAIT" if apply else "")), {"id": row.id}
                )
            )
            .mappings()
            .all()
        )
        if not all(verified(r.state, r.receipts) for r in receipts):
            continue
        state = row.state
        if state == "FAILED" and row.effect in ("submitted", "unknown"):
            state = "UNKNOWN_EXTERNAL"
        changes = json.loads(
            json.dumps(
                {
                    **row,
                    "before": "RUNNING",
                    "after": state,
                    "time_basis": "attempt_end_upper_bound",
                    "reservations": [dict(r) for r in receipts],
                },
                default=str,
            )
        )
        plan.append(changes)
    digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
    if apply is not None:
        if not plan or apply != digest or len(plan) > 50:
            raise ValueError("核验计划已变化、为空或超过单批上限")
        for item in plan:
            key = item["id"]
            found = await db.scalar(
                text("""
                UPDATE finintel.agent_runs SET state=:state,finished_at=CAST(:ended AS timestamptz)
                WHERE id=CAST(:id AS uuid) AND state='RUNNING' AND finished_at IS NULL RETURNING id
            """),
                {"state": item["after"], "ended": item["ended_at"], "id": key},
            )
            if str(found) != key:
                raise ValueError("运行状态变化")
            db.add(
                AuditLog(
                    actor="operator",
                    operation="agent_run.close_terminal_attempt",
                    object_id=found,
                    changes={**item, "plan": digest},
                )
            )
        await db.flush()
    return {
        "digest": digest,
        "applied": apply is not None,
        "count": len(plan),
        "rows": [
            [
                r["id"][:8],
                r["task_id"][:8],
                r["agent_kind"],
                r["after"],
                [x["state"] for x in r["reservations"]],
            ]
            for r in plan
        ],
    }


async def main() -> None:
    from finintel.app_runtime import _database
    from finintel.config.loader import load_effective_settings
    from finintel.config.models import Role

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", help="逐条核验后的只读计划 SHA256")
    parser.add_argument("--pages", action="store_true", help="核对历史总结分页，仅追加核验回执")
    args = parser.parse_args()
    database = _database(load_effective_settings(role=Role.API))
    try:
        async with database.session() as db, db.begin():
            if args.pages:
                from finintel.runtime.summary_receipts import record_pages

                result = await record_pages(db, args.apply)
            else:
                result = await close_runs(db, args.apply)
        print(json.dumps(result))
    finally:
        await database.dispose()


if __name__ == "__main__":
    asyncio.run(main())
