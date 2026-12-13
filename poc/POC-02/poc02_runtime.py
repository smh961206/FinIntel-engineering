from __future__ import annotations

import argparse
import asyncio
import json
import os
import signal
import sys
import uuid
from typing import Any

import psycopg
from procrastinate import App, JobContext, PsycopgConnector, RetryStrategy, exceptions
from psycopg.rows import dict_row

APP_DSN = os.environ.get("POC02_APP_DSN", "")
if not APP_DSN:
    raise RuntimeError("POC02_APP_DSN is required")

app = App(
    connector=PsycopgConnector(
        conninfo=APP_DSN,
        min_size=1,
        max_size=16,
    ),
    import_paths=["poc02_runtime"],
)


async def _connect_async() -> psycopg.AsyncConnection[dict[str, Any]]:
    return await psycopg.AsyncConnection.connect(
        APP_DSN,
        autocommit=False,
        row_factory=dict_row,
        connect_timeout=5,
    )


def _connect_sync() -> psycopg.Connection[dict[str, Any]]:
    return psycopg.connect(
        APP_DSN,
        autocommit=False,
        row_factory=dict_row,
        connect_timeout=5,
    )


async def _record_event(
    conn: psycopg.AsyncConnection[dict[str, Any]],
    *,
    marker: str,
    event_type: str,
    task_id: uuid.UUID | None = None,
    dispatch_generation: int | None = None,
    worker_name: str | None = None,
    fence: int | None = None,
    detail: dict[str, Any] | None = None,
) -> None:
    await conn.execute(
        """
        INSERT INTO poc02_probe.task_events(
            marker, task_id, dispatch_generation, event_type,
            worker_name, fence, detail
        )
        VALUES (%s, %s, %s, %s, %s, %s, %s)
        """,
        (
            marker,
            task_id,
            dispatch_generation,
            event_type,
            worker_name,
            fence,
            json.dumps(detail or {}),
        ),
    )


async def _claim_business_task(
    *,
    task_id: uuid.UUID,
    dispatch_generation: int,
    worker_name: str,
) -> dict[str, Any] | None:
    async with await _connect_async() as conn:
        async with conn.transaction():
            task = await (
                await conn.execute(
                    """
                    SELECT *, available_at <= clock_timestamp() AS is_available
                    FROM finintel.tasks
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (task_id,),
                )
            ).fetchone()
            if task is None:
                return None

            blocker = await (
                await conn.execute(
                    """
                    SELECT COUNT(*) AS n
                    FROM finintel.task_dependencies d
                    JOIN finintel.tasks dep ON dep.id = d.depends_on_id
                    WHERE d.task_id = %s AND dep.state <> 'SUCCESS'
                    """,
                    (task_id,),
                )
            ).fetchone()
            assert blocker is not None
            active = await (
                await conn.execute(
                    """
                    SELECT id, fence
                    FROM finintel.task_attempts
                    WHERE task_id = %s AND state = 'RUNNING'
                    """,
                    (task_id,),
                )
            ).fetchone()
            claimable = (
                task["state"] == "QUEUED"
                and task["dispatch_generation"] == dispatch_generation
                and task["control"] == "none"
                and task["is_available"]
                and blocker["n"] == 0
                and active is None
            )
            if not claimable:
                await _record_event(
                    conn,
                    marker=str(task_id),
                    task_id=task_id,
                    dispatch_generation=dispatch_generation,
                    event_type="claim_rejected",
                    worker_name=worker_name,
                    detail={
                        "state": task["state"],
                        "expected_generation": task["dispatch_generation"],
                        "message_generation": dispatch_generation,
                        "active_attempt": active,
                    },
                )
                return None

            next_fence = await (
                await conn.execute(
                    """
                    SELECT COALESCE(MAX(fence), 0) + 1 AS next_fence
                    FROM finintel.task_attempts
                    WHERE task_id = %s
                    """,
                    (task_id,),
                )
            ).fetchone()
            assert next_fence is not None
            attempt = await (
                await conn.execute(
                    """
                    INSERT INTO finintel.task_attempts(
                        task_id, attempt_no, worker_id, fence, state,
                        started_at, heartbeat_at, lease_expires_at,
                        dispatch_generation
                    )
                    VALUES (
                        %s,
                        (
                            SELECT COALESCE(MAX(attempt_no), 0) + 1
                            FROM finintel.task_attempts
                            WHERE task_id = %s
                        ),
                        %s, %s, 'RUNNING',
                        clock_timestamp(), clock_timestamp(),
                        clock_timestamp() + interval '2 seconds',
                        %s
                    )
                    RETURNING id, fence
                    """,
                    (
                        task_id,
                        task_id,
                        worker_name,
                        next_fence["next_fence"],
                        dispatch_generation,
                    ),
                )
            ).fetchone()
            assert attempt is not None
            await conn.execute(
                """
                UPDATE finintel.tasks
                SET state = 'RUNNING', updated_at = clock_timestamp()
                WHERE id = %s
                """,
                (task_id,),
            )
            await _record_event(
                conn,
                marker=str(task_id),
                task_id=task_id,
                dispatch_generation=dispatch_generation,
                event_type="claimed",
                worker_name=worker_name,
                fence=attempt["fence"],
                detail={"attempt_id": str(attempt["id"])},
            )
            return {
                "attempt_id": attempt["id"],
                "fence": attempt["fence"],
                "input_manifest": task["input_manifest"],
            }


async def _heartbeat_attempt(
    *,
    task_id: uuid.UUID,
    attempt_id: uuid.UUID,
    fence: int,
    dispatch_generation: int,
    worker_name: str,
    stop: asyncio.Event,
) -> None:
    while not stop.is_set():
        await asyncio.sleep(0.25)
        async with await _connect_async() as conn:
            async with conn.transaction():
                row = await (
                    await conn.execute(
                        """
                        UPDATE finintel.task_attempts AS a
                        SET heartbeat_at = clock_timestamp(),
                            lease_expires_at = clock_timestamp() + interval '2 seconds'
                        FROM finintel.tasks AS t
                        WHERE a.id = %s
                          AND a.task_id = t.id
                          AND a.fence = %s
                          AND a.state = 'RUNNING'
                          AND t.state = 'RUNNING'
                          AND t.dispatch_generation = %s
                          AND t.control = 'none'
                        RETURNING a.heartbeat_at, a.lease_expires_at
                        """,
                        (attempt_id, fence, dispatch_generation),
                    )
                ).fetchone()
                if row is not None:
                    await _record_event(
                        conn,
                        marker=str(task_id),
                        task_id=task_id,
                        dispatch_generation=dispatch_generation,
                        event_type="heartbeat",
                        worker_name=worker_name,
                        fence=fence,
                        detail={
                            "heartbeat_at": row["heartbeat_at"].isoformat(),
                            "lease_expires_at": row["lease_expires_at"].isoformat(),
                        },
                    )


async def _publish_business_result(
    *,
    task_id: uuid.UUID,
    attempt_id: uuid.UUID,
    fence: int,
    dispatch_generation: int,
    worker_name: str,
) -> str:
    async with await _connect_async() as conn:
        async with conn.transaction():
            task = await (
                await conn.execute(
                    """
                    SELECT *
                    FROM finintel.tasks
                    WHERE id = %s
                    FOR UPDATE
                    """,
                    (task_id,),
                )
            ).fetchone()
            attempt = await (
                await conn.execute(
                    """
                    SELECT *
                    FROM finintel.task_attempts
                    WHERE id = %s AND task_id = %s
                    FOR UPDATE
                    """,
                    (attempt_id, task_id),
                )
            ).fetchone()
            max_fence = await (
                await conn.execute(
                    """
                    SELECT COALESCE(MAX(fence), 0) AS max_fence
                    FROM finintel.task_attempts
                    WHERE task_id = %s
                    """,
                    (task_id,),
                )
            ).fetchone()
            assert max_fence is not None
            valid = (
                task is not None
                and attempt is not None
                and task["state"] == "RUNNING"
                and task["dispatch_generation"] == dispatch_generation
                and task["control"] == "none"
                and attempt["state"] == "RUNNING"
                and attempt["fence"] == fence
                and attempt["fence"] == max_fence["max_fence"]
                and attempt["lease_expires_at"] is not None
            )
            if not valid:
                await _record_event(
                    conn,
                    marker=str(task_id),
                    task_id=task_id,
                    dispatch_generation=dispatch_generation,
                    event_type="publish_rejected",
                    worker_name=worker_name,
                    fence=fence,
                    detail={
                        "task_state": None if task is None else task["state"],
                        "attempt_state": (None if attempt is None else attempt["state"]),
                        "max_fence": max_fence["max_fence"],
                    },
                )
                return "rejected"

            assert task is not None
            assert attempt is not None
            lease_valid = await (
                await conn.execute(
                    "SELECT clock_timestamp() < %s AS valid",
                    (attempt["lease_expires_at"],),
                )
            ).fetchone()
            assert lease_valid is not None
            if not lease_valid["valid"]:
                await _record_event(
                    conn,
                    marker=str(task_id),
                    task_id=task_id,
                    dispatch_generation=dispatch_generation,
                    event_type="publish_rejected",
                    worker_name=worker_name,
                    fence=fence,
                    detail={"reason": "lease_expired"},
                )
                return "rejected"

            await conn.execute(
                """
                UPDATE finintel.task_attempts
                SET state = 'SUCCEEDED',
                    heartbeat_at = clock_timestamp(),
                    ended_at = clock_timestamp()
                WHERE id = %s
                """,
                (attempt_id,),
            )
            await conn.execute(
                """
                UPDATE finintel.tasks
                SET state = 'SUCCESS',
                    progress = 1,
                    revision = revision + 1,
                    result_manifest = %s,
                    updated_at = clock_timestamp()
                WHERE id = %s
                """,
                (json.dumps({"published_by_fence": fence}), task_id),
            )
            await _record_event(
                conn,
                marker=str(task_id),
                task_id=task_id,
                dispatch_generation=dispatch_generation,
                event_type="published",
                worker_name=worker_name,
                fence=fence,
            )
            return "published"


@app.task(
    name="poc02.execute",
    queue="poc02_queue_a",
    pass_context=True,
)
async def execute_business_task(
    context: JobContext,
    *,
    task_id: str,
    dispatch_generation: int,
) -> str:
    parsed_task_id = uuid.UUID(task_id)
    worker_name = context.worker_name or "worker"
    claim = await _claim_business_task(
        task_id=parsed_task_id,
        dispatch_generation=dispatch_generation,
        worker_name=worker_name,
    )
    if claim is None:
        return "noop"

    attempt_id = claim["attempt_id"]
    fence = claim["fence"]
    manifest = claim["input_manifest"]
    work_ms = max(0, int(manifest.get("work_ms", 100)))
    mode = str(manifest.get("mode", "normal"))

    stop_heartbeat = asyncio.Event()
    heartbeat_task = asyncio.create_task(
        _heartbeat_attempt(
            task_id=parsed_task_id,
            attempt_id=attempt_id,
            fence=fence,
            dispatch_generation=dispatch_generation,
            worker_name=worker_name,
            stop=stop_heartbeat,
        )
    )
    try:
        if mode == "lease_race":
            await asyncio.sleep(max(1.2, work_ms / 1000))
        else:
            await asyncio.sleep(work_ms / 1000)
    finally:
        stop_heartbeat.set()
        await heartbeat_task

    return await _publish_business_result(
        task_id=parsed_task_id,
        attempt_id=attempt_id,
        fence=fence,
        dispatch_generation=dispatch_generation,
        worker_name=worker_name,
    )


@app.task(
    name="poc02.concurrency_probe",
    pass_context=True,
)
async def concurrency_probe(
    context: JobContext,
    *,
    marker: str,
    duration_ms: int,
) -> None:
    worker_name = context.worker_name or "worker"
    async with await _connect_async() as conn:
        async with conn.transaction():
            await _record_event(
                conn,
                marker=marker,
                event_type="probe_start",
                worker_name=worker_name,
            )
    await asyncio.sleep(duration_ms / 1000)
    async with await _connect_async() as conn:
        async with conn.transaction():
            await _record_event(
                conn,
                marker=marker,
                event_type="probe_end",
                worker_name=worker_name,
            )


@app.task(
    name="poc02.retry_probe",
    pass_context=True,
    retry=RetryStrategy(max_attempts=2),
)
async def retry_probe(context: JobContext, *, marker: str) -> None:
    worker_name = context.worker_name or "worker"
    attempt_no = context.job.attempts + 1
    async with await _connect_async() as conn:
        async with conn.transaction():
            await _record_event(
                conn,
                marker=marker,
                event_type="retry_probe",
                worker_name=worker_name,
                detail={"attempt_no": attempt_no},
            )
    if attempt_no == 1:
        raise RuntimeError("intentional transport retry")


def _insert_queued_task_with_outbox(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    task_id: uuid.UUID,
    generation: int,
    marker: str,
    mode: str = "normal",
) -> uuid.UUID:
    task = conn.execute(
        """
        INSERT INTO finintel.tasks(
            id, kind, state, idempotency_key, input_manifest,
            priority, dispatch_generation
        )
        VALUES (
            %s, 'poc02.message', 'QUEUED', %s, %s, 0, %s
        )
        RETURNING id
        """,
        (
            task_id,
            f"poc02:{marker}:{task_id}:{generation}",
            json.dumps({"mode": mode, "work_ms": 100}),
            generation,
        ),
    ).fetchone()
    assert task is not None
    outbox_id = conn.execute(
        """
        INSERT INTO finintel.outbox(dedup_key, topic, payload)
        VALUES (%s, 'task.ready', %s)
        RETURNING id
        """,
        (
            f"{task_id}:{generation}",
            json.dumps(
                {
                    "task_id": str(task["id"]),
                    "dispatch_generation": generation,
                }
            ),
        ),
    ).fetchone()
    assert outbox_id is not None
    return outbox_id["id"]


def _claim_outbox(
    conn: psycopg.Connection[dict[str, Any]],
    *,
    outbox_id: uuid.UUID,
) -> dict[str, Any] | None:
    return conn.execute(
        """
        SELECT *
        FROM finintel.outbox
        WHERE id = %s
          AND published_at IS NULL
          AND available_at <= clock_timestamp()
          AND (lease_until IS NULL OR lease_until < clock_timestamp())
        FOR UPDATE SKIP LOCKED
        """,
        (outbox_id,),
    ).fetchone()


def dispatch_outbox_sync(
    outbox_id: uuid.UUID,
    *,
    mark_published: bool,
) -> int:
    with _connect_sync() as conn:
        with conn.transaction():
            row = _claim_outbox(conn, outbox_id=outbox_id)
            if row is None:
                raise RuntimeError("outbox row is not claimable")
            lease_token = uuid.uuid4()
            conn.execute(
                """
                UPDATE finintel.outbox
                SET lease_token = %s,
                    lease_until = clock_timestamp() + interval '1 second',
                    attempts = attempts + 1
                WHERE id = %s
                """,
                (lease_token, outbox_id),
            )

    assert row is not None
    payload = row["payload"]
    task_id = str(payload["task_id"])
    generation = int(payload["dispatch_generation"])
    with app.open():
        try:
            job_id = app.configure_task(
                "poc02.execute",
                queue="poc02_queue_a",
                queueing_lock=f"task:{task_id}:{generation}",
            ).defer(task_id=task_id, dispatch_generation=generation)
        except exceptions.AlreadyEnqueued:
            existing = app.job_manager.list_jobs(queueing_lock=f"task:{task_id}:{generation}")
            if not existing:
                raise
            existing_job_id = existing[-1].id
            if existing_job_id is None:
                raise
            job_id = existing_job_id

    if mark_published:
        with _connect_sync() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE finintel.outbox
                    SET published_at = clock_timestamp()
                    WHERE id = %s AND lease_token = %s
                    """,
                    (outbox_id, lease_token),
                )
    return job_id


def _crash() -> None:
    sys.stdout.flush()
    sys.stderr.flush()
    os.kill(os.getpid(), signal.SIGKILL)


def _cmd_crash_before_commit(marker: str) -> None:
    task_id = uuid.UUID(os.environ["POC02_CRASH_TASK_ID"])
    with _connect_sync() as conn:
        with conn.transaction():
            _insert_queued_task_with_outbox(
                conn,
                task_id=task_id,
                generation=1,
                marker=marker,
            )
            _crash()


def _cmd_crash_after_commit(marker: str) -> None:
    task_id = uuid.UUID(os.environ["POC02_CRASH_TASK_ID"])
    with _connect_sync() as conn:
        with conn.transaction():
            _insert_queued_task_with_outbox(
                conn,
                task_id=task_id,
                generation=1,
                marker=marker,
            )
    _crash()


def _cmd_dispatch_then_crash(outbox_id: uuid.UUID) -> None:
    dispatch_outbox_sync(outbox_id, mark_published=False)
    _crash()


def _csv(value: str) -> list[str]:
    return [item.strip() for item in value.split(",") if item.strip()]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    worker = subparsers.add_parser("worker")
    worker.add_argument("--name", required=True)
    worker.add_argument("--queues", required=True)
    worker.add_argument("--concurrency", type=int, default=1)
    worker.add_argument("--one-shot", action="store_true")

    crash_before = subparsers.add_parser("crash-before-commit")
    crash_before.add_argument("--marker", required=True)

    crash_after = subparsers.add_parser("crash-after-commit")
    crash_after.add_argument("--marker", required=True)

    dispatch_crash = subparsers.add_parser("dispatch-then-crash")
    dispatch_crash.add_argument("--outbox-id", required=True, type=uuid.UUID)

    args = parser.parse_args(argv)

    if args.command == "worker":
        app.run_worker(
            queues=_csv(args.queues),
            concurrency=args.concurrency,
            name=args.name,
            wait=not args.one_shot,
            listen_notify=True,
            fetch_job_polling_interval=0.2,
            update_heartbeat_interval=1.0,
            stalled_worker_timeout=3.0,
            install_signal_handlers=True,
            delete_jobs="never",
        )
        return 0
    if args.command == "crash-before-commit":
        _cmd_crash_before_commit(args.marker)
        return 0
    if args.command == "crash-after-commit":
        _cmd_crash_after_commit(args.marker)
        return 0
    if args.command == "dispatch-then-crash":
        _cmd_dispatch_then_crash(args.outbox_id)
        return 0
    raise AssertionError(args.command)


if __name__ == "__main__":
    raise SystemExit(main())
