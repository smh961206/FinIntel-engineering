"""Startup recovery process for leases, dispatch wake-ups and dependencies."""

from __future__ import annotations

import argparse
import asyncio
import json
import os

from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import TaskRuntime
from finintel.runtime.worker import async_to_sync_dsn


async def recover_once() -> dict[str, int]:
    async_dsn = os.environ.get("FININTEL_DATABASE_URL")
    if async_dsn is None:
        raise RuntimeError("FININTEL_DATABASE_URL is required")
    config = load_runtime_config()
    database = Database(DatabaseSettings(dsn=async_dsn))
    runtime = TaskRuntime(
        database,
        limits=config.queues.limits,
        config=config,
    )
    gateway = ProcrastinateGateway(async_to_sync_dsn(async_dsn))
    manager = RecoveryManager(
        database,
        runtime,
        gateway,
        dispatch_reconcile_seconds=config.queues.limits.dispatch_reconcile_seconds,
    )
    try:
        report = await manager.startup_recovery()
        return {
            "expired_leases": report.expired_leases,
            "safe_retries": report.safe_retries,
            "unknown_side_effect_holds": report.unknown_side_effect_holds,
            "attempts_cancelled": report.attempts_cancelled,
            "attempts_paused": report.attempts_paused,
            "lost_dispatches": report.lost_dispatches,
            "dependencies_released": report.dependencies_released,
        }
    finally:
        await database.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FinIntel one-shot startup recovery")
    parser.parse_args(argv)
    print(json.dumps(asyncio.run(recover_once()), sort_keys=True))
    return 0


__all__ = ["main", "recover_once"]


if __name__ == "__main__":
    raise SystemExit(main())
