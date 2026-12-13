"""Local fault-injection commands used by M0-04 evidence tests."""

from __future__ import annotations

import argparse
import asyncio
import os
import signal
import sys
import uuid

from finintel.db.invariants import task_and_outbox
from finintel.db.models import Task
from finintel.db.session import Database, DatabaseSettings
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import OutboxDispatcher, ProcrastinateGateway
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.worker import async_to_sync_dsn


def _database() -> tuple[Database, str]:
    async_dsn = os.environ["FININTEL_DATABASE_URL"]
    return Database(DatabaseSettings(dsn=async_dsn)), async_dsn


async def _crash_before_commit(task_id: uuid.UUID) -> None:
    database, _ = _database()
    try:
        async with UnitOfWork(database.session_factory) as uow:
            task = Task(
                id=task_id,
                kind="fault.injected",
                state="QUEUED",
                idempotency_key=f"fault-before-{task_id}",
                input_manifest={
                    "runtime_queue": "batch_analysis",
                    "runtime_handler": "fake",
                },
                dispatch_generation=1,
            )
            await task_and_outbox(
                uow.session,
                task=task,
                topic="task.dispatch",
                outbox_payload={
                    "task_id": str(task_id),
                    "dispatch_generation": 1,
                },
            )
            sys.stdout.flush()
            os.kill(os.getpid(), signal.SIGKILL)
    finally:
        await database.dispose()


async def _crash_after_commit(task_id: uuid.UUID) -> None:
    database, _ = _database()
    try:
        config = load_runtime_config()
        runtime = TaskRuntime(
            database,
            limits=config.queues.limits,
            config=config,
        )
        await runtime.create_task(
            TaskDraft(
                task_id=task_id,
                kind="fault.injected",
                queue="batch_analysis",
                workflow_key="fault",
                workflow_version="1",
                scope_key=str(task_id),
                node_id="after_commit",
                semantic_inputs={},
                config_signature="1",
            )
        )
        sys.stdout.flush()
        os.kill(os.getpid(), signal.SIGKILL)
    finally:
        await database.dispose()


async def _dispatch_then_crash(task_id: uuid.UUID) -> None:
    database, async_dsn = _database()
    config = load_runtime_config()
    runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
    created = await runtime.create_task(
        TaskDraft(
            task_id=task_id,
            kind="fault.injected",
            queue="batch_analysis",
            workflow_key="fault",
            workflow_version="1",
            scope_key=str(task_id),
            node_id="dispatch",
            semantic_inputs={},
            config_signature="1",
        )
    )
    del created
    gateway = ProcrastinateGateway(async_to_sync_dsn(async_dsn))

    async def crash_after_defer(dispatched_task_id: uuid.UUID, job_id: int) -> None:
        del dispatched_task_id, job_id
        sys.stdout.flush()
        os.kill(os.getpid(), signal.SIGKILL)

    dispatcher = OutboxDispatcher(
        database,
        gateway,
        after_defer=crash_after_defer,
    )
    await dispatcher.dispatch_once()
    await database.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "command",
        choices=("crash-before-commit", "crash-after-commit", "dispatch-then-crash"),
    )
    parser.add_argument("--task-id", required=True, type=uuid.UUID)
    args = parser.parse_args(argv)
    if args.command == "crash-before-commit":
        asyncio.run(_crash_before_commit(args.task_id))
    elif args.command == "crash-after-commit":
        asyncio.run(_crash_after_commit(args.task_id))
    else:
        asyncio.run(_dispatch_then_crash(args.task_id))
    return 0


__all__ = ["main"]


if __name__ == "__main__":
    raise SystemExit(main())
