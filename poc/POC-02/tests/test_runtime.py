from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
import uuid

import psycopg
from conftest import (
    POC_DIR,
    connect,
    create_queued_business_task,
    defer,
    fetch_all,
    fetch_one,
    run_worker,
    run_worker_oneshot,
    unique_marker,
    wait_until,
)
from psycopg.types.json import Jsonb

from poc02_runtime import dispatch_outbox_sync


def _business_events(task_id: uuid.UUID):
    return fetch_all(
        """
        SELECT event_type, worker_name, fence, detail, observed_at
        FROM poc02_probe.task_events
        WHERE task_id = %s
        ORDER BY observed_at, id
        """,
        (task_id,),
    )


def _job_count_for_queueing_lock(task_id: uuid.UUID, generation: int) -> int:
    return fetch_one(
        """
        SELECT COUNT(*) AS n
        FROM procrastinate.procrastinate_jobs
        WHERE queueing_lock = %s
        """,
        (f"task:{task_id}:{generation}",),
    )["n"]


def _defer_business(
    task_id: uuid.UUID,
    generation: int,
    *,
    queueing_lock: bool = True,
) -> int:
    return defer(
        "poc02.execute",
        queue="poc02_queue_a",
        task_kwargs={
            "task_id": str(task_id),
            "dispatch_generation": generation,
        },
        queueing_lock=(f"task:{task_id}:{generation}" if queueing_lock else None),
    )


def _run_crash(mode: str, *, task_id: uuid.UUID, marker: str) -> int:
    env = os.environ.copy()
    env["POC02_CRASH_TASK_ID"] = str(task_id)
    result = subprocess.run(
        [sys.executable, "-m", "poc02_runtime", mode, "--marker", marker],
        cwd=POC_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=20,
        check=False,
    )
    return result.returncode


def test_outbox_precommit_and_postcommit_crash_windows() -> None:
    precommit_task = uuid.uuid4()
    precommit_marker = unique_marker("precommit")
    precommit_rc = _run_crash(
        "crash-before-commit",
        task_id=precommit_task,
        marker=precommit_marker,
    )
    assert precommit_rc == -signal.SIGKILL
    assert (
        fetch_one(
            "SELECT COUNT(*) AS n FROM finintel.tasks WHERE id = %s",
            (precommit_task,),
        )["n"]
        == 0
    )
    assert (
        fetch_one(
            "SELECT COUNT(*) AS n FROM finintel.outbox WHERE dedup_key = %s",
            (f"{precommit_task}:1",),
        )["n"]
        == 0
    )

    committed_task = uuid.uuid4()
    committed_marker = unique_marker("postcommit")
    committed_rc = _run_crash(
        "crash-after-commit",
        task_id=committed_task,
        marker=committed_marker,
    )
    assert committed_rc == -signal.SIGKILL
    assert fetch_one(
        "SELECT state, dispatch_generation FROM finintel.tasks WHERE id = %s",
        (committed_task,),
    ) == {"state": "QUEUED", "dispatch_generation": 1}
    outbox = fetch_one(
        """
        SELECT id, published_at, lease_token
        FROM finintel.outbox
        WHERE dedup_key = %s
        """,
        (f"{committed_task}:1",),
    )
    assert outbox["published_at"] is None
    assert outbox["lease_token"] is None
    assert _job_count_for_queueing_lock(committed_task, 1) == 0

    job_id = dispatch_outbox_sync(outbox["id"], mark_published=True)
    assert job_id > 0
    run_worker_oneshot("outbox-recovery", ["poc02_queue_a"])
    wait_until(
        lambda: (
            fetch_one(
                "SELECT state FROM finintel.tasks WHERE id = %s",
                (committed_task,),
            )["state"]
            == "SUCCESS"
        )
    )
    outbox = fetch_one(
        "SELECT published_at, attempts FROM finintel.outbox WHERE id = %s",
        (outbox["id"],),
    )
    assert outbox["published_at"] is not None
    assert outbox["attempts"] == 1


def test_outbox_defer_ack_crash_and_lost_job_reconciliation() -> None:
    task_id, outbox_id = create_queued_business_task(
        marker=unique_marker("defer-ack"),
    )
    env = os.environ.copy()
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "poc02_runtime",
            "dispatch-then-crash",
            "--outbox-id",
            str(outbox_id),
        ],
        cwd=POC_DIR,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=20,
        check=False,
    )
    assert result.returncode == -signal.SIGKILL

    outbox = fetch_one(
        """
        SELECT published_at, lease_token, lease_until, attempts
        FROM finintel.outbox
        WHERE id = %s
        """,
        (outbox_id,),
    )
    assert outbox["published_at"] is None
    assert outbox["lease_token"] is not None
    assert _job_count_for_queueing_lock(task_id, 1) == 1

    time.sleep(1.2)
    recovered_job = dispatch_outbox_sync(outbox_id, mark_published=True)
    assert recovered_job > 0
    assert _job_count_for_queueing_lock(task_id, 1) == 1
    run_worker_oneshot("outbox-defer-ack-recovery", ["poc02_queue_a"])
    wait_until(
        lambda: (
            fetch_one(
                "SELECT state FROM finintel.tasks WHERE id = %s",
                (task_id,),
            )["state"]
            == "SUCCESS"
        )
    )
    events = _business_events(task_id)
    assert [row["event_type"] for row in events].count("published") == 1

    lost_task, lost_outbox = create_queued_business_task(
        marker=unique_marker("lost-job"),
    )
    lost_job = dispatch_outbox_sync(lost_outbox, mark_published=True)
    with connect() as conn:
        with conn.transaction():
            conn.execute(
                "DELETE FROM procrastinate.procrastinate_jobs WHERE id = %s",
                (lost_job,),
            )
    assert (
        fetch_one(
            "SELECT state FROM finintel.tasks WHERE id = %s",
            (lost_task,),
        )["state"]
        == "QUEUED"
    )
    assert (
        fetch_one(
            "SELECT COUNT(*) AS n FROM procrastinate.procrastinate_jobs WHERE id = %s",
            (lost_job,),
        )["n"]
        == 0
    )

    new_generation = 2
    new_outbox_id = uuid.uuid4()
    with connect() as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE finintel.tasks
                SET dispatch_generation = %s, updated_at = clock_timestamp()
                WHERE id = %s
                """,
                (new_generation, lost_task),
            )
            conn.execute(
                """
                INSERT INTO finintel.outbox(id, dedup_key, topic, payload)
                VALUES (%s, %s, 'task.ready', %s)
                """,
                (
                    new_outbox_id,
                    f"{lost_task}:{new_generation}",
                    Jsonb(
                        {
                            "task_id": str(lost_task),
                            "dispatch_generation": new_generation,
                        }
                    ),
                ),
            )
    dispatch_outbox_sync(new_outbox_id, mark_published=True)
    run_worker_oneshot("lost-job-recovery", ["poc02_queue_a"])
    wait_until(
        lambda: (
            fetch_one(
                "SELECT state FROM finintel.tasks WHERE id = %s",
                (lost_task,),
            )["state"]
            == "SUCCESS"
        )
    )
    event_types = [row["event_type"] for row in _business_events(lost_task)]
    assert "published" in event_types

    # A stale execution message for generation 1 must not mutate the completed
    # generation-2 task.
    _defer_business(lost_task, 1, queueing_lock=False)
    run_worker_oneshot("stale-generation", ["poc02_queue_a"])
    assert (
        fetch_one(
            "SELECT dispatch_generation FROM finintel.tasks WHERE id = %s",
            (lost_task,),
        )["dispatch_generation"]
        == 2
    )
    stale_rejections = [
        row for row in _business_events(lost_task) if row["event_type"] == "claim_rejected"
    ]
    assert stale_rejections
    assert stale_rejections[-1]["detail"]["state"] == "SUCCESS"


def test_duplicate_delivery_and_idempotency() -> None:
    task_id, _ = create_queued_business_task(marker=unique_marker("duplicate"))
    first_job = _defer_business(task_id, 1, queueing_lock=False)
    second_job = _defer_business(task_id, 1, queueing_lock=False)
    run_worker_oneshot("duplicate-delivery", ["poc02_queue_a"])
    wait_until(
        lambda: (
            fetch_one(
                "SELECT state FROM finintel.tasks WHERE id = %s",
                (task_id,),
            )["state"]
            == "SUCCESS"
        )
    )

    jobs = fetch_all(
        """
        SELECT id, status
        FROM procrastinate.procrastinate_jobs
        WHERE id = ANY(%s)
        ORDER BY id
        """,
        ([first_job, second_job],),
    )
    assert jobs == [
        {"id": first_job, "status": "succeeded"},
        {"id": second_job, "status": "succeeded"},
    ]
    events = _business_events(task_id)
    assert [row["event_type"] for row in events].count("published") == 1
    assert [row["event_type"] for row in events].count("claim_rejected") == 1
    task = fetch_one(
        """
        SELECT state, revision, result_manifest
        FROM finintel.tasks
        WHERE id = %s
        """,
        (task_id,),
    )
    assert task["state"] == "SUCCESS"
    assert task["revision"] == 1
    assert task["result_manifest"]["published_by_fence"] == 1

    duplicate_id = uuid.uuid4()
    with connect() as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO finintel.tasks(id, kind, state, idempotency_key)
                VALUES (%s, 'idempotency.probe', 'PENDING', %s)
                """,
                (duplicate_id, f"idempotency-{uuid.uuid4()}"),
            )
    key = fetch_one(
        "SELECT idempotency_key FROM finintel.tasks WHERE id = %s",
        (duplicate_id,),
    )["idempotency_key"]
    with connect() as conn:
        with conn.transaction():
            try:
                conn.execute(
                    """
                    INSERT INTO finintel.tasks(kind, state, idempotency_key)
                    VALUES ('idempotency.probe', 'PENDING', %s)
                    """,
                    (key,),
                )
            except psycopg.Error as exc:
                assert exc.sqlstate == "23505"
            else:
                raise AssertionError("duplicate idempotency key was accepted")


def test_lease_heartbeat_fence_rejects_late_old_worker() -> None:
    task_id, _ = create_queued_business_task(
        marker=unique_marker("lease-race"),
        mode="lease_race",
        work_ms=1800,
    )
    first_job = _defer_business(task_id, 1)
    with run_worker("lease-race-worker", ["poc02_queue_a"], concurrency=2):
        wait_until(
            lambda: any(
                row["event_type"] == "claimed" and row["fence"] == 1
                for row in _business_events(task_id)
            ),
            message="first attempt did not claim fence 1",
        )
        attempt = fetch_one(
            """
            SELECT id, fence, state, heartbeat_at, lease_expires_at
            FROM finintel.task_attempts
            WHERE task_id = %s AND state = 'RUNNING'
            """,
            (task_id,),
        )
        assert attempt["fence"] == 1
        first_heartbeat = attempt["heartbeat_at"]
        wait_until(
            lambda: (
                fetch_one(
                    """
                SELECT COUNT(*) AS n
                FROM poc02_probe.task_events
                WHERE task_id = %s AND event_type = 'heartbeat'
                """,
                    (task_id,),
                )["n"]
                >= 1
            ),
            timeout=3,
        )
        assert first_heartbeat is not None
        updated_heartbeat = fetch_one(
            """
            SELECT heartbeat_at
            FROM finintel.task_attempts
            WHERE id = %s
            """,
            (attempt["id"],),
        )["heartbeat_at"]
        assert updated_heartbeat > first_heartbeat

        with connect() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    UPDATE finintel.task_attempts
                    SET state = 'LOST', ended_at = clock_timestamp()
                    WHERE id = %s
                    """,
                    (attempt["id"],),
                )
                conn.execute(
                    """
                    UPDATE finintel.tasks
                    SET state = 'QUEUED', updated_at = clock_timestamp()
                    WHERE id = %s
                    """,
                    (task_id,),
                )
        second_job = _defer_business(task_id, 1)
        assert second_job > first_job
        wait_until(
            lambda: (
                fetch_one(
                    "SELECT state FROM finintel.tasks WHERE id = %s",
                    (task_id,),
                )["state"]
                == "SUCCESS"
            ),
            timeout=10,
        )
        wait_until(
            lambda: any(
                row["event_type"] == "publish_rejected" and row["fence"] == 1
                for row in _business_events(task_id)
            ),
            timeout=10,
            message="late fence 1 result was not rejected",
        )

    task = fetch_one(
        """
        SELECT state, revision, result_manifest
        FROM finintel.tasks
        WHERE id = %s
        """,
        (task_id,),
    )
    assert task["state"] == "SUCCESS"
    assert task["revision"] == 1
    assert task["result_manifest"]["published_by_fence"] == 2
    attempts = fetch_all(
        """
        SELECT fence, state
        FROM finintel.task_attempts
        WHERE task_id = %s
        ORDER BY fence
        """,
        (task_id,),
    )
    assert attempts == [
        {"fence": 1, "state": "LOST"},
        {"fence": 2, "state": "SUCCEEDED"},
    ]
    events = _business_events(task_id)
    fences_published = [row["fence"] for row in events if row["event_type"] == "published"]
    fences_rejected = [row["fence"] for row in events if row["event_type"] == "publish_rejected"]
    assert fences_published == [2]
    assert fences_rejected == [1]
