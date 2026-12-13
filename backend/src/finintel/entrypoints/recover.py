"""One-shot schema preflight, lease recovery and dispatch repair."""

from __future__ import annotations

import asyncio
import json

from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
    queue_database_url,
)
from finintel.config.models import Role
from finintel.runtime.bootstrap import (
    runtime_config_from_environment,
    write_recovery_marker,
)
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import TaskRuntime


async def recover() -> None:
    context = await RuntimeContext.build(Role.RECOVER)
    try:
        await context.database.ping()
        revision = await context.schema_revision()
        tables = await context.business_table_count()
        if revision != CURRENT_MIGRATION_REVISION:
            raise RuntimeError(f"schema revision mismatch: {revision}")
        if tables != EXPECTED_BUSINESS_TABLES:
            raise RuntimeError(f"business table count mismatch: {tables}")
        if (
            context.settings.runtime.capture_enabled
            or context.settings.runtime.paid_calls_enabled
            or context.settings.runtime.mode != "fake"
        ):
            raise RuntimeError("unsafe runtime mode")
        config = runtime_config_from_environment()
        runtime = TaskRuntime(
            context.database,
            limits=config.queues.limits,
            config=config,
        )
        manager = RecoveryManager(
            context.database,
            runtime,
            ProcrastinateGateway(queue_database_url(context.settings)),
            dispatch_reconcile_seconds=config.queues.limits.dispatch_reconcile_seconds,
        )
        report = await manager.startup_recovery()
        marker = await write_recovery_marker(
            context.database,
            schema_revision=CURRENT_MIGRATION_REVISION,
            business_tables=EXPECTED_BUSINESS_TABLES,
        )
        print(
            json.dumps(
                {
                    "status": "ready",
                    "schema": revision,
                    "tables": tables,
                    "mode": "fake",
                    "business_runtime": "ready",
                    "event_epoch": str(marker.event_epoch),
                    "event_cursor": marker.event_cursor,
                    "expired_leases": report.expired_leases,
                    "safe_retries": report.safe_retries,
                    "unknown_side_effect_holds": report.unknown_side_effect_holds,
                    "attempts_cancelled": report.attempts_cancelled,
                    "attempts_paused": report.attempts_paused,
                    "lost_dispatches": report.lost_dispatches,
                    "dependencies_released": report.dependencies_released,
                },
                sort_keys=True,
            )
        )
    finally:
        await context.close()


def main() -> None:
    asyncio.run(recover())


if __name__ == "__main__":
    main()
