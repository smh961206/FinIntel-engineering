"""Short-transaction scheduler and outbox dispatcher process."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
from contextlib import suppress
from pathlib import Path

from finintel.db.session import Database, DatabaseSettings
from finintel.live_media_cleanup import resume_live_media_cleanup
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import OutboxDispatcher, ProcrastinateGateway
from finintel.runtime.service import TaskRuntime
from finintel.runtime.worker import async_to_sync_dsn


async def scheduler_tick(
    *,
    runtime: TaskRuntime,
    dispatcher: OutboxDispatcher,
    media_root: Path | None = None,
) -> tuple[int, int]:
    if media_root is not None:
        await resume_live_media_cleanup(runtime.database, media_root)
    released = await runtime.release_waiting_tasks()
    dispatched = await dispatcher.dispatch_once()
    return released, dispatched.published


async def run_scheduler(*, once: bool) -> int:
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
    dispatcher = OutboxDispatcher(database, gateway)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for event in (signal.SIGINT, signal.SIGTERM):
        with suppress(NotImplementedError):
            loop.add_signal_handler(event, stop.set)
    try:
        while not stop.is_set():
            await scheduler_tick(
                runtime=runtime,
                dispatcher=dispatcher,
                media_root=Path(os.environ.get("FININTEL_MEDIA_DIR", "/data/media")),
            )
            if once:
                return 0
            try:
                await asyncio.wait_for(
                    stop.wait(),
                    timeout=config.queues.limits.outbox_poll_seconds,
                )
            except TimeoutError:
                continue
    finally:
        await database.dispose()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="FinIntel task scheduler/outbox dispatcher")
    parser.add_argument("--once", action="store_true")
    args = parser.parse_args(argv)
    return asyncio.run(run_scheduler(once=args.once))


__all__ = ["main", "run_scheduler", "scheduler_tick"]


if __name__ == "__main__":
    raise SystemExit(main())
