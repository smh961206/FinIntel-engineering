from __future__ import annotations

import asyncio
import datetime as dt
import time

from conftest import (
    app,
    defer,
    fetch_all,
    fetch_one,
    run_worker,
    run_worker_oneshot,
    unique_marker,
    wait_until,
)


def _job(job_id: int):
    return fetch_one(
        """
        SELECT id, status, attempts, queue_name, task_name, worker_id
        FROM procrastinate.procrastinate_jobs
        WHERE id = %s
        """,
        (job_id,),
    )


def _marker_events(marker: str):
    return fetch_all(
        """
        SELECT event_type, worker_name, observed_at, detail
        FROM poc02_probe.task_events
        WHERE marker = %s
        ORDER BY observed_at, id
        """,
        (marker,),
    )


def _max_overlap(events) -> int:
    active = 0
    maximum = 0
    for event in sorted(
        events,
        key=lambda row: (
            row["observed_at"],
            0 if row["event_type"] == "probe_end" else 1,
        ),
    ):
        if event["event_type"] == "probe_start":
            active += 1
            maximum = max(maximum, active)
        elif event["event_type"] == "probe_end":
            active -= 1
    return maximum


def test_independent_queues_and_transport_retry() -> None:
    marker_a = unique_marker("queue-a")
    marker_b = unique_marker("queue-b")
    job_a = defer(
        "poc02.concurrency_probe",
        queue="poc02_queue_a",
        task_kwargs={"marker": marker_a, "duration_ms": 50},
    )
    job_b = defer(
        "poc02.concurrency_probe",
        queue="poc02_queue_b",
        task_kwargs={"marker": marker_b, "duration_ms": 50},
    )

    run_worker_oneshot("queue-a-only", ["poc02_queue_a"])
    wait_until(lambda: _job(job_a)["status"] == "succeeded")
    assert _job(job_b)["status"] == "todo"

    run_worker_oneshot("queue-b-only", ["poc02_queue_b"])
    wait_until(lambda: _job(job_b)["status"] == "succeeded")

    retry_marker = unique_marker("retry")
    retry_job = defer(
        "poc02.retry_probe",
        queue="poc02_queue_a",
        task_kwargs={"marker": retry_marker},
    )
    run_worker_oneshot("queue-a-retry", ["poc02_queue_a"])
    wait_until(lambda: _job(retry_job)["status"] == "succeeded")
    retry_events = _marker_events(retry_marker)
    assert [row["event_type"] for row in retry_events] == [
        "retry_probe",
        "retry_probe",
    ]
    assert [row["detail"]["attempt_no"] for row in retry_events] == [1, 2]


def test_priority_and_persistent_schedule_across_worker_restarts() -> None:
    marker = unique_marker("priority")
    low_job = defer(
        "poc02.concurrency_probe",
        queue="poc02_queue_a",
        priority=1,
        task_kwargs={"marker": f"{marker}-low", "duration_ms": 100},
    )
    high_job = defer(
        "poc02.concurrency_probe",
        queue="poc02_queue_a",
        priority=100,
        task_kwargs={"marker": f"{marker}-high", "duration_ms": 100},
    )
    run_worker_oneshot("priority-worker", ["poc02_queue_a"], concurrency=1)
    starts = fetch_all(
        """
        SELECT marker
        FROM poc02_probe.task_events
        WHERE marker LIKE %s AND event_type = 'probe_start'
        ORDER BY observed_at, id
        """,
        (f"{marker}-%",),
    )
    assert [row["marker"] for row in starts] == [
        f"{marker}-high",
        f"{marker}-low",
    ]
    assert _job(low_job)["status"] == "succeeded"
    assert _job(high_job)["status"] == "succeeded"

    schedule_marker = unique_marker("schedule")
    scheduled_job = defer(
        "poc02.concurrency_probe",
        queue="poc02_queue_a",
        task_kwargs={"marker": schedule_marker, "duration_ms": 50},
        schedule_in={"seconds": 1.2},
    )
    run_worker_oneshot("before-schedule", ["poc02_queue_a"])
    assert _job(scheduled_job)["status"] == "todo"
    assert _job(scheduled_job)["attempts"] == 0
    time.sleep(1.3)
    run_worker_oneshot("after-schedule", ["poc02_queue_a"])
    wait_until(lambda: _job(scheduled_job)["status"] == "succeeded")


def test_worker_concurrency_task_lock_and_multiprocess_claim() -> None:
    marker = unique_marker("concurrency")
    jobs = [
        defer(
            "poc02.concurrency_probe",
            queue="poc02_queue_a",
            task_kwargs={"marker": f"{marker}-{index}", "duration_ms": 350},
        )
        for index in range(6)
    ]
    with run_worker("concurrency-worker", ["poc02_queue_a"], concurrency=2):
        wait_until(
            lambda: all(_job(job_id)["status"] == "succeeded" for job_id in jobs),
            timeout=20,
        )
    concurrency_events = fetch_all(
        """
        SELECT event_type, observed_at
        FROM poc02_probe.task_events
        WHERE marker LIKE %s
        ORDER BY observed_at, id
        """,
        (f"{marker}-%",),
    )
    assert _max_overlap(concurrency_events) == 2

    lock_marker = unique_marker("lock")
    lock_key = f"poc02-lock:{lock_marker}"
    lock_jobs = [
        defer(
            "poc02.concurrency_probe",
            queue="poc02_queue_a",
            lock=lock_key,
            task_kwargs={
                "marker": f"{lock_marker}-{index}",
                "duration_ms": 300,
            },
        )
        for index in range(4)
    ]
    with run_worker("lock-worker", ["poc02_queue_a"], concurrency=4):
        wait_until(
            lambda: all(_job(job_id)["status"] == "succeeded" for job_id in lock_jobs),
            timeout=20,
        )
    lock_events = fetch_all(
        """
        SELECT event_type, observed_at
        FROM poc02_probe.task_events
        WHERE marker LIKE %s
        ORDER BY observed_at, id
        """,
        (f"{lock_marker}-%",),
    )
    assert _max_overlap(lock_events) == 1

    multi_marker = unique_marker("multi")
    with (
        run_worker("multi-worker-1", ["poc02_queue_a"], concurrency=1),
        run_worker("multi-worker-2", ["poc02_queue_a"], concurrency=1),
    ):
        multi_jobs = [
            defer(
                "poc02.concurrency_probe",
                queue="poc02_queue_a",
                task_kwargs={
                    "marker": f"{multi_marker}-{index}",
                    "duration_ms": 180,
                },
            )
            for index in range(16)
        ]
        wait_until(
            lambda: all(_job(job_id)["status"] == "succeeded" for job_id in multi_jobs),
            timeout=25,
        )
    workers = {
        row["worker_name"]
        for row in fetch_all(
            """
            SELECT DISTINCT worker_name
            FROM poc02_probe.task_events
            WHERE marker LIKE %s
            """,
            (f"{multi_marker}-%",),
        )
    }
    assert workers == {"multi-worker-1", "multi-worker-2"}


def test_worker_heartbeat_and_kill_restart_recovery() -> None:
    heartbeat_marker = unique_marker("heartbeat")
    heartbeat_job = defer(
        "poc02.concurrency_probe",
        queue="poc02_queue_a",
        task_kwargs={"marker": heartbeat_marker, "duration_ms": 2200},
    )
    with run_worker("heartbeat-worker", ["poc02_queue_a"]) as worker:
        wait_until(
            lambda: _job(heartbeat_job)["status"] == "doing",
            message="heartbeat job did not start",
        )
        first = fetch_one("SELECT last_heartbeat FROM procrastinate.procrastinate_workers")[
            "last_heartbeat"
        ]
        time.sleep(1.2)
        second = fetch_one("SELECT last_heartbeat FROM procrastinate.procrastinate_workers")[
            "last_heartbeat"
        ]
        assert second > first
        assert worker.process.poll() is None

    crash_marker = unique_marker("kill-restart")
    crash_job = defer(
        "poc02.concurrency_probe",
        queue="poc02_queue_a",
        task_kwargs={"marker": crash_marker, "duration_ms": 4000},
    )
    with run_worker("kill-worker", ["poc02_queue_a"]) as worker:
        wait_until(
            lambda: _job(crash_job)["status"] == "doing",
            message="job did not reach doing",
        )
        worker.stop(force=True)

    assert _job(crash_job)["status"] == "doing"
    time.sleep(3.5)

    # A fresh worker prunes the stale worker row. Procrastinate intentionally
    # leaves the doing job for application recovery rather than silently
    # re-running an external side effect.
    run_worker_oneshot("kill-pruner", ["poc02_queue_a"])
    assert _job(crash_job)["status"] == "doing"
    assert _job(crash_job)["worker_id"] is None

    async def retry_stalled() -> None:
        async with app.open_async():
            stalled = await app.job_manager.get_stalled_jobs(seconds_since_heartbeat=1)
            matching = [job for job in stalled if job.id == crash_job]
            assert len(matching) == 1
            await app.job_manager.retry_job_by_id_async(
                job_id=crash_job,
                retry_at=dt.datetime.now(dt.UTC),
            )

    asyncio.run(retry_stalled())
    run_worker_oneshot("kill-restart-worker", ["poc02_queue_a"])
    wait_until(lambda: _job(crash_job)["status"] == "succeeded")

    events = _marker_events(crash_marker)
    assert len([row for row in events if row["event_type"] == "probe_start"]) == 2
    assert len([row for row in events if row["event_type"] == "probe_end"]) == 1
    assert _job(crash_job)["attempts"] == 2
