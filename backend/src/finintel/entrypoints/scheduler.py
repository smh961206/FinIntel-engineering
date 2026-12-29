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
from finintel.notice_inspection import patrol
from finintel.notice_storage import MediaSpaceProbe
from finintel.recording import replica_policy
from finintel.recording.closeout_patrol import patrol as audit_closed_sessions
from finintel.recording.envelope_store import watch_envelopes
from finintel.runtime.bootstrap import (
    require_recovery_marker,
    runtime_config_from_environment,
)
from finintel.runtime.queue import OutboxDispatcher, ProcrastinateGateway
from finintel.runtime.scheduler import run_scheduler_loop
from finintel.runtime.worker_catchup import SchedulerRuntime


async def run_scheduler_service() -> None:
    context = await RuntimeContext.build(Role.SCHEDULER)
    config = runtime_config_from_environment()
    await require_recovery_marker(
        context.database,
        schema_revision=CURRENT_MIGRATION_REVISION,
        business_tables=EXPECTED_BUSINESS_TABLES,
    )
    runtime = SchedulerRuntime(
        context.database,
        limits=config.queues.limits,
        config=config,
    )
    outbox_dsn = queue_database_url(context.settings)
    dispatcher = OutboxDispatcher(
        context.database,
        ProcrastinateGateway(outbox_dsn),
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
    envelopes = asyncio.create_task(
        watch_envelopes(context.database, context.settings.deployment.media_dir),
        name="recording-envelopes",
    )
    replicas = None
    if replica_policy.APPROVED is not None:
        from finintel.recording.replica_scheduler import watch

        replicas = asyncio.create_task(
            watch(context.database, context.settings.deployment.media_dir),
            name="recording-replicas",
        )
    probe = MediaSpaceProbe(context.settings.deployment.media_dir)
    patrol_task = asyncio.create_task(patrol(context.database, probe), name="business-inspection")
    audit_task = asyncio.create_task(audit_closed_sessions(context.database), name="closeout-audit")
    try:
        await run_scheduler_loop(
            runtime=runtime,
            dispatcher=dispatcher,
            media_root=context.settings.deployment.media_dir,
            stop=stop,
            outbox_dsn=outbox_dsn,
            poll_seconds=config.queues.limits.outbox_poll_seconds,
        )
    finally:
        if replicas:
            replicas.cancel()
            with suppress(asyncio.CancelledError):
                await replicas
        envelopes.cancel()
        with suppress(asyncio.CancelledError):
            await envelopes
        audit_task.cancel()
        with suppress(asyncio.CancelledError):
            await audit_task
        patrol_task.cancel()
        with suppress(asyncio.CancelledError):
            await patrol_task
        heartbeat_task.cancel()
        with suppress(asyncio.CancelledError):
            await heartbeat_task
        context.settings.deployment.heartbeat_file.unlink(missing_ok=True)
        await context.close()


def main() -> None:
    asyncio.run(run_scheduler_service())


if __name__ == "__main__":
    main()
