"""人工核对后结算未知直播调用，并可明确批准一次同任务重发。"""

import argparse
import asyncio
import json
import sys
from uuid import UUID

from sqlalchemy.exc import SQLAlchemyError

from finintel.app_runtime import RuntimeContext
from finintel.config.models import Role
from finintel.live_reconcile import (
    cancel_stalled_tasks,
    pending_unknown,
    reconcile_unknown_calls,
)
from finintel.runtime.bootstrap import runtime_config_from_environment
from finintel.runtime.service import TaskRuntime


async def _run(args: argparse.Namespace) -> dict[str, object]:
    context = await RuntimeContext.build(Role.WORKER)
    database = context.database
    try:
        if not args.apply:
            if args.cancel_stalled:
                return {"mode": "dry_run", "cancel_task_ids": [str(x) for x in args.task_id]}
            rows = await pending_unknown(database, args.task_id)
            return {"mode": "dry_run", "items": [row.model_dump(mode="json") for row in rows]}
        config = runtime_config_from_environment()
        runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
        if args.cancel_stalled:
            cancelled = await cancel_stalled_tasks(
                database,
                runtime,
                task_ids=args.task_id,
                evidence=args.evidence,
            )
            return {"mode": "cancelled", "task_ids": [str(row) for row in cancelled]}
        results = await reconcile_unknown_calls(
            database,
            runtime,
            task_ids=args.task_id,
            evidence=args.evidence,
            approve_retry=args.approve_retry,
        )
        return {
            "mode": "applied",
            "count": len(results),
            "amount": str(sum((row.amount for row in results), start=0)),
            "requeued": sum(int(row.requeued) for row in results),
            "items": [
                {
                    "task_id": str(row.task_id),
                    "reservation_id": str(row.reservation_id),
                    "ledger_id": str(row.ledger_id),
                    "amount": str(row.amount),
                    "requeued": row.requeued,
                }
                for row in results
            ],
        }
    finally:
        await context.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="核对并结算直播任务中结果未知的外部调用")
    selection = parser.add_mutually_exclusive_group(required=True)
    selection.add_argument("--all-unknown", action="store_true")
    selection.add_argument("--task-id", action="append", type=UUID)
    parser.add_argument("--apply", action="store_true", help="实际写入对账账本，默认只读")
    parser.add_argument("--approve-retry", action="store_true", help="批准同一等待任务重发一次")
    parser.add_argument("--cancel-stalled", action="store_true", help="取消指定的旧待对账任务")
    parser.add_argument("--evidence", help="操作者核对依据，仅在 --apply 时使用")
    args = parser.parse_args()
    if args.all_unknown:
        args.task_id = None
    if args.apply and not (args.evidence and args.evidence.strip()):
        parser.error("--apply 需要 --evidence")
    if args.approve_retry and not args.apply:
        parser.error("--approve-retry 只能与 --apply 使用")
    if args.cancel_stalled and (args.all_unknown or args.approve_retry):
        parser.error("--cancel-stalled 需要精确 --task-id，且不能批准重发")
    try:
        result = asyncio.run(_run(args))
    except (ValueError, RuntimeError, SQLAlchemyError) as exc:
        print(
            json.dumps(
                {"error": type(exc).__name__, "message": "对账操作未完成，未扩大执行范围"},
                ensure_ascii=False,
            ),
            file=sys.stderr,
        )
        return 2
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
