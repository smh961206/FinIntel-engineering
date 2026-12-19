"""Durable dependency-release and outbox dispatcher entrypoint."""

from __future__ import annotations

import asyncio
import signal
from contextlib import suppress

from finintel.app_runtime import (
    CURRENT_MIGRATION_REVISION,
    EXPECTED_BUSINESS_TABLES,
    RuntimeContext,
    queue_database_url,
)
from finintel.config.models import Role
from finintel.heartbeat import write_heartbeat
from finintel.runtime.bootstrap import (
    require_recovery_marker,
    runtime_config_from_environment,
)
from finintel.runtime.queue import OutboxDispatcher, ProcrastinateGateway
from finintel.runtime.scheduler import scheduler_tick
from finintel.runtime.service import TaskRuntime


async def run_scheduler_service() -> None:
    context = await RuntimeContext.build(Role.SCHEDULER)
    config = runtime_config_from_environment()
    await require_recovery_marker(
        context.database,
        schema_revision=CURRENT_MIGRATION_REVISION,
        business_tables=EXPECTED_BUSINESS_TABLES,
    )
    runtime = TaskRuntime(
        context.database,
        limits=config.queues.limits,
        config=config,
    )
    dispatcher = OutboxDispatcher(
        context.database,
        ProcrastinateGateway(queue_database_url(context.settings)),
    )
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    async def heartbeat_loop() -> None:
        while True:
            write_heartbeat(
                context.settings.deployment.heartbeat_file,
                role=Role.SCHEDULER.value,
                runtime_mode=context.settings.runtime.mode,
                capture_enabled=context.settings.runtime.capture_enabled,
                paid_calls_enabled=context.settings.runtime.paid_calls_enabled,
                business_runtime="ready",
            )
            await asyncio.sleep(5)

    heartbeat_task = asyncio.create_task(heartbeat_loop())
    try:
        while not stop.is_set():
            await scheduler_tick(
                runtime=runtime,
                dispatcher=dispatcher,
                media_root=context.settings.deployment.media_dir,
            )
            try:
                await asyncio.wait_for(
                    stop.wait(),
                    timeout=config.queues.limits.outbox_poll_seconds,
                )
            except TimeoutError:
                continue
    finally:
        heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat_task
        context.settings.deployment.heartbeat_file.unlink(missing_ok=True)
        await context.close()


def main() -> None:
    asyncio.run(run_scheduler_service())


if __name__ == "__main__":
    main()
