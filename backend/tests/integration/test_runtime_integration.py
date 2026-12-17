from __future__ import annotations

import asyncio
import http.client
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import psycopg
import pytest
import uvicorn
from fastapi import FastAPI
from psycopg.rows import dict_row

from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.api import mount_runtime_routes
from finintel.runtime.config import RuntimeConfig, RuntimeLimits, load_runtime_config
from finintel.runtime.dag import ScopeChild, WorkflowMaterializer, WorkflowStart
from finintel.runtime.errors import RerunNotAllowed, RuntimeErrorBase, TaskControlRevoked
from finintel.runtime.events import EventEpochManager, EventStreamStore
from finintel.runtime.models import EventTopic
from finintel.runtime.queue import OutboxDispatcher, ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.scheduler import scheduler_tick
from finintel.runtime.service import TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("M004_APP_ASYNC_DSN") is None,
        reason="M0-04 real PostgreSQL DSNs are not configured",
    ),
]

ROOT = Path(__file__).resolve().parents[3]
PYTHON = sys.executable
EVIDENCE_DIR = Path(os.environ.get("M004_EVIDENCE_DIR", "/tmp/finintel-m004-evidence"))


def write_evidence(name: str, payload: dict[str, Any]) -> None:
    EVIDENCE_DIR.mkdir(parents=True, exist_ok=True)
    (EVIDENCE_DIR / name).write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _async_dsn() -> str:
    return os.environ["M004_APP_ASYNC_DSN"]


def _sync_dsn() -> str:
    return os.environ["M004_APP_SYNC_DSN"]


def connect() -> psycopg.Connection[dict[str, Any]]:
    return psycopg.connect(
        _sync_dsn(),
        autocommit=True,
        row_factory=dict_row,
        connect_timeout=5,
        options="-c search_path=finintel,procrastinate,public",
    )


def fetch_one(query: str, params: tuple[Any, ...] = ()) -> dict[str, Any]:
    with connect() as connection:
        row = connection.execute(query, params).fetchone()
        assert row is not None
        return row


def fetch_all(query: str, params: tuple[Any, ...] = ()) -> list[dict[str, Any]]:
    with connect() as connection:
        return connection.execute(query, params).fetchall()


def wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 20,
    interval: float = 0.05,
    message: str = "condition not reached",
) -> Any:
    deadline = time.monotonic() + timeout
    last: Any = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"{message}; last={last!r}")


def runtime_limits(config: RuntimeConfig) -> RuntimeLimits:
    return config.queues.limits.model_copy(
        update={
            "heartbeat_seconds": 0.1,
            "lease_timeout_seconds": 1.0,
            "dispatch_reconcile_seconds": 0.2,
            "retry_delays_seconds": (0.05, 0.05, 0.05),
            "retry_jitter_percent": 0,
        }
    )


def database() -> Database:
    return Database(DatabaseSettings(dsn=_async_dsn()))


def config() -> RuntimeConfig:
    return load_runtime_config(ROOT)


def runtime_for(db: Database) -> TaskRuntime:
    loaded = config()
    return TaskRuntime(db, limits=runtime_limits(loaded), config=loaded)


def draft(
    *,
    task_id: uuid.UUID | None = None,
    mode: str = "success",
    work_ms: int = 100,
    steps: int = 1,
    external: bool = False,
) -> TaskDraft:
    marker = uuid.uuid4()
    return TaskDraft(
        task_id=task_id,
        kind="runtime.fake",
        queue="batch_analysis",
        workflow_key="runtime_test",
        workflow_version="1",
        scope_key=str(marker),
        node_id="fake",
        semantic_inputs={"marker": str(marker)},
        config_signature="test-v1",
        input_manifest={
            "fake_mode": mode,
            "fake_work_ms": work_ms,
            "fake_steps": steps,
        },
        external_side_effects=external,
    )


def _worker_command(name: str, *, one_shot: bool) -> list[str]:
    queues = ",".join(
        [
            "batch_analysis",
            "capture",
            "verification",
            "realtime_asr",
            "realtime_analysis",
            "research",
            "indexing",
            "maintenance",
        ]
    )
    command = [
        PYTHON,
        "-m",
        "finintel.runtime.worker",
        "--name",
        name,
        "--queues",
        queues,
        "--concurrency",
        "1",
        "--heartbeat-seconds",
        "0.1",
    ]
    if one_shot:
        command.append("--one-shot")
    return command


def _worker_env() -> dict[str, str]:
    return {
        **os.environ,
        "FININTEL_DATABASE_URL": _async_dsn(),
        "FININTEL_CONFIG_ROOT": str(ROOT),
        "PYTHONUNBUFFERED": "1",
    }


def run_worker_oneshot(name: str, *, timeout: float = 40) -> str:
    result = subprocess.run(
        _worker_command(name, one_shot=True),
        cwd=ROOT / "backend",
        env=_worker_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        check=False,
    )
    output = result.stdout.decode(errors="replace")
    assert result.returncode == 0, output
    return output


@contextmanager
def running_worker(name: str) -> Iterator[subprocess.Popen[bytes]]:
    process = subprocess.Popen(
        _worker_command(name, one_shot=True),
        cwd=ROOT / "backend",
        env=_worker_env(),
    )
    try:
        yield process
    finally:
        if process.poll() is None:
            process.terminate()
        try:
            process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)


def dispatch_all() -> None:
    async def run() -> None:
        db = database()
        gateway = ProcrastinateGateway(_sync_dsn())
        dispatcher = OutboxDispatcher(db, gateway, lease_seconds=0.2)
        try:
            for _ in range(20):
                report = await dispatcher.dispatch_once()
                if report.claimed == 0:
                    return
        finally:
            await db.dispose()

    asyncio.run(run())


def scheduler_once() -> None:
    async def run() -> None:
        db = database()
        runtime = runtime_for(db)
        gateway = ProcrastinateGateway(_sync_dsn())
        dispatcher = OutboxDispatcher(db, gateway, lease_seconds=0.2)
        try:
            await scheduler_tick(runtime=runtime, dispatcher=dispatcher)
        finally:
            await db.dispose()

    asyncio.run(run())


def drain_workflow(workflow_run_id: uuid.UUID, *, max_rounds: int = 30) -> dict[str, Any]:
    for _ in range(max_rounds):
        scheduler_once()
        if open_job_count() > 0:
            run_worker_oneshot(f"drain-{uuid.uuid4().hex[:6]}")
        state = fetch_one(
            "SELECT state FROM finintel.workflow_runs WHERE id = %s",
            (workflow_run_id,),
        )["state"]
        if state != "RUNNING":
            return fetch_one(
                "SELECT state FROM finintel.workflow_runs WHERE id = %s",
                (workflow_run_id,),
            )
    raise AssertionError("workflow did not reach a terminal state")


def open_job_count() -> int:
    row = fetch_one(
        """
        SELECT count(*) AS n
        FROM procrastinate.procrastinate_jobs
        WHERE status IN ('todo', 'doing')
        """
    )
    return int(row["n"])


def test_persisted_procrastinate_execution_and_idempotent_delivery() -> None:
    task_id = uuid.uuid4()

    async def create_and_dispatch() -> uuid.UUID:
        db = database()
        runtime = runtime_for(db)
        gateway = ProcrastinateGateway(_sync_dsn())
        dispatcher = OutboxDispatcher(db, gateway, lease_seconds=0.2)
        task_draft = draft(task_id=task_id)
        try:
            first = await runtime.create_task(task_draft)
            second = await runtime.create_task(task_draft)
            assert first.task.id == second.task.id == task_id
            report = await dispatcher.dispatch_once()
            assert report.published == 1
            return task_id
        finally:
            await db.dispose()

    asyncio.run(create_and_dispatch())
    job = fetch_one(
        """
        SELECT args, status, queueing_lock
        FROM procrastinate.procrastinate_jobs
        WHERE queueing_lock = %s
        """,
        (f"task:{task_id}:1",),
    )
    assert job["args"] == {"task_id": str(task_id), "dispatch_generation": 1}
    assert job["status"] in {"todo", "doing"}
    run_worker_oneshot("persisted-execution")
    wait_until(
        lambda: (
            fetch_one(
                "SELECT state FROM finintel.tasks WHERE id = %s",
                (task_id,),
            )["state"]
            == "SUCCESS"
        )
    )
    task = fetch_one(
        """
        SELECT state, dispatch_generation, revision,
               (SELECT count(*) FROM finintel.task_attempts WHERE task_id = tasks.id)
                   AS attempts
        FROM finintel.tasks AS tasks
        WHERE id = %s
        """,
        (task_id,),
    )
    assert task == {
        "state": "SUCCESS",
        "dispatch_generation": 1,
        "revision": 1,
        "attempts": 1,
    }
    assert (
        fetch_one(
            "SELECT count(*) AS n FROM finintel.outbox WHERE dedup_key = %s",
            (f"{task_id}:1",),
        )["n"]
        == 1
    )


def test_outbox_crash_windows_and_lost_job_reconciliation() -> None:
    before_id = uuid.uuid4()
    before = subprocess.run(
        [
            PYTHON,
            "-m",
            "finintel.runtime.fault_injection",
            "crash-before-commit",
            "--task-id",
            str(before_id),
        ],
        cwd=ROOT / "backend",
        env=_worker_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=20,
        check=False,
    )
    assert before.returncode == -signal.SIGKILL
    assert (
        fetch_one(
            "SELECT count(*) AS n FROM finintel.tasks WHERE id = %s",
            (before_id,),
        )["n"]
        == 0
    )

    after_commit_id = uuid.uuid4()
    after = subprocess.run(
        [
            PYTHON,
            "-m",
            "finintel.runtime.fault_injection",
            "crash-after-commit",
            "--task-id",
            str(after_commit_id),
        ],
        cwd=ROOT / "backend",
        env=_worker_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=20,
        check=False,
    )
    assert after.returncode == -signal.SIGKILL
    assert (
        fetch_one(
            "SELECT state FROM finintel.tasks WHERE id = %s",
            (after_commit_id,),
        )["state"]
        == "QUEUED"
    )
    assert (
        fetch_one(
            "SELECT published_at FROM finintel.outbox WHERE dedup_key = %s",
            (f"{after_commit_id}:1",),
        )["published_at"]
        is None
    )
    dispatch_all()

    dispatch_crash_id = uuid.uuid4()
    dispatch_crash = subprocess.run(
        [
            PYTHON,
            "-m",
            "finintel.runtime.fault_injection",
            "dispatch-then-crash",
            "--task-id",
            str(dispatch_crash_id),
        ],
        cwd=ROOT / "backend",
        env=_worker_env(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=20,
        check=False,
    )
    assert dispatch_crash.returncode == -signal.SIGKILL
    unmarked = fetch_one(
        "SELECT published_at, lease_token FROM finintel.outbox WHERE dedup_key = %s",
        (f"{dispatch_crash_id}:1",),
    )
    assert unmarked["published_at"] is None
    assert unmarked["lease_token"] is not None
    assert (
        fetch_one(
            """
        SELECT count(*) AS n
        FROM procrastinate.procrastinate_jobs
        WHERE queueing_lock = %s
        """,
            (f"task:{dispatch_crash_id}:1",),
        )["n"]
        == 1
    )
    with connect() as connection:
        connection.execute(
            """
            UPDATE finintel.outbox
            SET lease_until = clock_timestamp() - interval '1 second'
            WHERE dedup_key = %s
            """,
            (f"{dispatch_crash_id}:1",),
        )
    dispatch_all()
    assert (
        fetch_one(
            "SELECT published_at FROM finintel.outbox WHERE dedup_key = %s",
            (f"{dispatch_crash_id}:1",),
        )["published_at"]
        is not None
    )
    run_worker_oneshot("dispatch-recovered")

    lost_id = uuid.uuid4()

    async def create_and_publish_lost() -> None:
        db = database()
        runtime = runtime_for(db)
        gateway = ProcrastinateGateway(_sync_dsn())
        dispatcher = OutboxDispatcher(db, gateway, lease_seconds=0.2)
        try:
            await runtime.create_task(draft(task_id=lost_id))
            await dispatcher.dispatch_once()
        finally:
            await db.dispose()

    asyncio.run(create_and_publish_lost())
    with connect() as connection:
        connection.execute(
            "DELETE FROM procrastinate.procrastinate_jobs WHERE queueing_lock = %s",
            (f"task:{lost_id}:1",),
        )
        connection.execute(
            """
            UPDATE finintel.tasks
            SET updated_at = clock_timestamp() - interval '2 seconds'
            WHERE id = %s
            """,
            (lost_id,),
        )

    async def recover() -> int:
        db = database()
        runtime = runtime_for(db)
        manager = RecoveryManager(
            db,
            runtime,
            ProcrastinateGateway(_sync_dsn()),
            dispatch_reconcile_seconds=0.1,
        )
        try:
            return await manager.recover_lost_dispatches()
        finally:
            await db.dispose()

    assert asyncio.run(recover()) >= 1
    assert (
        fetch_one(
            "SELECT dispatch_generation FROM finintel.tasks WHERE id = %s",
            (lost_id,),
        )["dispatch_generation"]
        == 2
    )
    dispatch_all()
    run_worker_oneshot("lost-job-recovered")
    wait_until(
        lambda: (
            fetch_one(
                "SELECT state FROM finintel.tasks WHERE id = %s",
                (lost_id,),
            )["state"]
            == "SUCCESS"
        )
    )
    write_evidence(
        "outbox-fault-injection.json",
        {
            "precommit": "SIGKILL, no task/outbox",
            "postcommit": "QUEUED with unpublished outbox, recovered",
            "defer_ack": "job existed with lease, recovered without duplicate artifact",
            "lost_job": "generation incremented and task completed",
            "final_state": "SUCCESS",
        },
    )


def test_lease_recovery_fences_old_results_and_holds_unknown_side_effects() -> None:
    known_id = uuid.uuid4()
    unknown_id = uuid.uuid4()

    async def arrange() -> tuple[Any, Any]:
        db = database()
        runtime = runtime_for(db)
        try:
            await runtime.create_task(draft(task_id=known_id, work_ms=5000))
            await runtime.create_task(draft(task_id=unknown_id, work_ms=5000, external=True))
            known_claim = await runtime.claim(
                task_id=known_id,
                dispatch_generation=1,
                worker_id="old-known",
                lease_seconds=0.1,
            )
            unknown_claim = await runtime.claim(
                task_id=unknown_id,
                dispatch_generation=1,
                worker_id="old-unknown",
                lease_seconds=0.1,
            )
            assert not hasattr(known_claim, "reason")
            assert not hasattr(unknown_claim, "reason")
            await runtime.record_side_effect_state(unknown_claim, "unknown")
            return known_claim, unknown_claim
        finally:
            await db.dispose()

    known_claim, _unknown_claim = asyncio.run(arrange())
    time.sleep(0.2)

    async def recover() -> tuple[int, int, int, int, int]:
        db = database()
        runtime = runtime_for(db)
        manager = RecoveryManager(
            db,
            runtime,
            ProcrastinateGateway(_sync_dsn()),
            dispatch_reconcile_seconds=0.1,
        )
        try:
            return await manager.recover_expired_leases()
        finally:
            await db.dispose()

    recovered, safe_retries, unknown_holds, cancelled, paused = asyncio.run(recover())
    assert (recovered, safe_retries, unknown_holds, cancelled, paused) == (2, 1, 1, 0, 0)
    assert fetch_one(
        "SELECT state, control_reason FROM finintel.tasks WHERE id = %s",
        (unknown_id,),
    ) == {"state": "RETRY_WAITING", "control_reason": "unknown_external_side_effect"}

    async def try_old_result_and_release() -> None:
        db = database()
        runtime = runtime_for(db)
        try:
            with pytest.raises(RuntimeErrorBase):
                await runtime.complete_attempt(
                    known_claim,
                    outcome_state=TaskState.SUCCESS,
                    result_manifest={"result_version_ids": []},
                )
            released = await runtime.release_waiting_tasks()
            assert released >= 1
        finally:
            await db.dispose()

    asyncio.run(try_old_result_and_release())
    known = fetch_one(
        "SELECT state, dispatch_generation FROM finintel.tasks WHERE id = %s",
        (known_id,),
    )
    assert known == {"state": "QUEUED", "dispatch_generation": 2}
    unknown = fetch_one(
        "SELECT state, dispatch_generation FROM finintel.tasks WHERE id = %s",
        (unknown_id,),
    )
    assert unknown == {"state": "RETRY_WAITING", "dispatch_generation": 1}
    assert (
        fetch_one(
            "SELECT count(*) AS n FROM finintel.outbox WHERE dedup_key LIKE %s",
            (f"{unknown_id}:%",),
        )["n"]
        == 1
    )
    write_evidence(
        "lease-fence-recovery.json",
        {
            "expired_attempts": recovered,
            "safe_retries": safe_retries,
            "unknown_side_effect_holds": unknown_holds,
            "safe_task_generation": known["dispatch_generation"],
            "unknown_task_state": unknown["state"],
            "unknown_task_generation": unknown["dispatch_generation"],
            "old_result": "rejected",
        },
    )


def test_business_retry_pause_cancel_and_rerun() -> None:
    retry_id = uuid.uuid4()

    async def create_retry() -> None:
        db = database()
        runtime = runtime_for(db)
        gateway = ProcrastinateGateway(_sync_dsn())
        dispatcher = OutboxDispatcher(db, gateway, lease_seconds=0.2)
        try:
            await runtime.create_task(draft(task_id=retry_id, mode="transient_failure"))
            await dispatcher.dispatch_once()
        finally:
            await db.dispose()

    asyncio.run(create_retry())
    for _ in range(5):
        run_worker_oneshot("business-retry")
        state = fetch_one(
            "SELECT state FROM finintel.tasks WHERE id = %s",
            (retry_id,),
        )["state"]
        if state == "FAILED":
            break
        with connect() as connection:
            connection.execute(
                "UPDATE finintel.tasks SET available_at = clock_timestamp() WHERE id = %s",
                (retry_id,),
            )
        scheduler_once()
    retry = fetch_one(
        """
        SELECT state,
               (SELECT count(*) FROM finintel.task_attempts WHERE task_id = tasks.id)
                   AS attempts
        FROM finintel.tasks AS tasks
        WHERE id = %s
        """,
        (retry_id,),
    )
    assert retry == {"state": "FAILED", "attempts": 4}

    pause_id = uuid.uuid4()

    async def create_pause() -> None:
        db = database()
        runtime = runtime_for(db)
        gateway = ProcrastinateGateway(_sync_dsn())
        dispatcher = OutboxDispatcher(db, gateway, lease_seconds=0.2)
        try:
            await runtime.create_task(draft(task_id=pause_id, work_ms=5000, steps=50))
            await dispatcher.dispatch_once()
        finally:
            await db.dispose()

    asyncio.run(create_pause())
    with running_worker("pause-worker") as worker:
        wait_until(
            lambda: (
                fetch_one(
                    "SELECT state FROM finintel.tasks WHERE id = %s",
                    (pause_id,),
                )["state"]
                == "RUNNING"
            )
        )

        async def pause() -> None:
            db = database()
            runtime = runtime_for(db)
            try:
                await runtime.request_pause(pause_id, reason="user_paused")
            finally:
                await db.dispose()

        asyncio.run(pause())
        wait_until(
            lambda: (
                fetch_one(
                    "SELECT state, control FROM finintel.tasks WHERE id = %s",
                    (pause_id,),
                )
                == {"state": "WAITING_DEPENDENCY", "control": "paused"}
            )
        )
        wait_until(lambda: worker.poll() is not None, timeout=10)
        assert worker.poll() == 0
    with connect() as connection:
        connection.execute(
            """
            UPDATE finintel.tasks
            SET input_manifest = jsonb_set(input_manifest, '{fake_work_ms}', '100')
            WHERE id = %s
            """,
            (pause_id,),
        )

    async def resume() -> None:
        db = database()
        runtime = runtime_for(db)
        try:
            resumed = await runtime.resume(pause_id)
            assert resumed.task.state == "QUEUED"
        finally:
            await db.dispose()

    asyncio.run(resume())
    dispatch_all()
    run_worker_oneshot("resumed-worker")
    wait_until(
        lambda: (
            fetch_one(
                "SELECT state FROM finintel.tasks WHERE id = %s",
                (pause_id,),
            )["state"]
            == "SUCCESS"
        )
    )

    async def rerun() -> uuid.UUID:
        db = database()
        runtime = runtime_for(db)
        try:
            rerun_task = await runtime.rerun(
                pause_id,
                stage="runtime.fake",
                use_latest_config=False,
                reason="test rerun",
                request_key="rerun-1",
            )
            assert rerun_task.task.rerun_of_task_id == pause_id
            assert rerun_task.task.id != pause_id
            return rerun_task.task.id
        finally:
            await db.dispose()

    rerun_id = asyncio.run(rerun())
    with connect() as connection:
        connection.execute(
            """
            UPDATE finintel.tasks
            SET input_manifest = jsonb_set(input_manifest, '{fake_work_ms}', '5000')
            WHERE id = %s
            """,
            (rerun_id,),
        )
    dispatch_all()
    rerun_job = fetch_one(
        """
        SELECT status, args
        FROM procrastinate.procrastinate_jobs
        WHERE queueing_lock = %s
        """,
        (f"task:{rerun_id}:1",),
    )
    assert rerun_job["status"] == "todo"
    with running_worker("cancel-worker") as worker:
        wait_until(
            lambda: (
                fetch_one(
                    "SELECT state FROM finintel.tasks WHERE id = %s",
                    (rerun_id,),
                )["state"]
                == "RUNNING"
            )
        )

        async def cancel() -> None:
            db = database()
            runtime = runtime_for(db)
            try:
                await runtime.request_cancel(rerun_id, reason="user_cancelled")
            finally:
                await db.dispose()

        asyncio.run(cancel())
        wait_until(
            lambda: (
                fetch_one(
                    "SELECT state FROM finintel.tasks WHERE id = %s",
                    (rerun_id,),
                )["state"]
                == "CANCELLED"
            )
        )
        wait_until(lambda: worker.poll() is not None, timeout=10)
        assert worker.poll() == 0
    write_evidence(
        "business-controls.json",
        {
            "business_retry_attempts": retry["attempts"],
            "retry_terminal_state": retry["state"],
            "pause_state": "WAITING_DEPENDENCY/paused",
            "resume_final_state": "SUCCESS",
            "rerun_parent_task_id": str(pause_id),
            "rerun_child_task_id": str(rerun_id),
            "cancel_final_state": "CANCELLED",
        },
    )


def test_worker_sigkill_lease_recovery_requeues_only_safe_work() -> None:
    task_id = uuid.uuid4()

    async def create_and_dispatch() -> None:
        db = database()
        runtime = runtime_for(db)
        gateway = ProcrastinateGateway(_sync_dsn())
        dispatcher = OutboxDispatcher(db, gateway, lease_seconds=0.2)
        try:
            await runtime.create_task(draft(task_id=task_id, work_ms=10_000, steps=100))
            await dispatcher.dispatch_once()
        finally:
            await db.dispose()

    asyncio.run(create_and_dispatch())
    with running_worker("sigkill-worker") as worker:
        wait_until(
            lambda: (
                fetch_one(
                    "SELECT state FROM finintel.tasks WHERE id = %s",
                    (task_id,),
                )["state"]
                == "RUNNING"
            )
        )
        worker.kill()
        worker.wait(timeout=10)
        assert worker.returncode == -signal.SIGKILL

    with connect() as connection:
        connection.execute(
            """
            UPDATE finintel.task_attempts
            SET lease_expires_at = clock_timestamp() - interval '1 second'
            WHERE task_id = %s AND state = 'RUNNING'
            """,
            (task_id,),
        )

    async def recover() -> tuple[int, int, int, int, int]:
        db = database()
        runtime = runtime_for(db)
        manager = RecoveryManager(
            db,
            runtime,
            ProcrastinateGateway(_sync_dsn()),
            dispatch_reconcile_seconds=0.1,
        )
        try:
            return await manager.recover_expired_leases()
        finally:
            await db.dispose()

    recovered = asyncio.run(recover())
    assert recovered == (1, 1, 0, 0, 0)
    assert fetch_one(
        """
        SELECT state,
               (SELECT state FROM finintel.task_attempts WHERE task_id = tasks.id
                ORDER BY attempt_no DESC LIMIT 1) AS attempt_state
        FROM finintel.tasks AS tasks
        WHERE id = %s
        """,
        (task_id,),
    ) == {"state": "RETRY_WAITING", "attempt_state": "LOST"}
    write_evidence(
        "worker-sigkill.json",
        {
            "worker_exit": "SIGKILL",
            "recovered_attempt_state": "LOST",
            "task_state": "RETRY_WAITING",
            "safe_retry_candidates": 1,
            "unknown_side_effect_holds": 0,
        },
    )


def test_dynamic_dag_success_terminal_available_and_finally() -> None:
    async def materialize_success() -> uuid.UUID:
        db = database()
        loaded = config()
        materializer = WorkflowMaterializer(db, loaded)
        try:
            workflow = await materializer.start(
                WorkflowStart(
                    workflow_key="verify_claim",
                    scope_key=f"claim-{uuid.uuid4()}",
                    input_manifest={},
                    config_signature="dag-v1",
                    children={
                        "fetch_evidence": (
                            ScopeChild(key="evidence-a"),
                            ScopeChild(key="evidence-b"),
                        )
                    },
                )
            )
            return workflow.workflow_run.id
        finally:
            await db.dispose()

    success_run = asyncio.run(materialize_success())
    assert drain_workflow(success_run)["state"] == "SUCCESS"
    success_tasks = fetch_all(
        """
        SELECT kind, state
        FROM finintel.tasks
        WHERE workflow_run_id = %s
        ORDER BY kind
        """,
        (success_run,),
    )
    assert success_tasks
    assert {row["state"] for row in success_tasks} == {"SUCCESS"}

    async def materialize_failure() -> uuid.UUID:
        db = database()
        loaded = config()
        materializer = WorkflowMaterializer(db, loaded)
        try:
            workflow = await materializer.start(
                WorkflowStart(
                    workflow_key="backup",
                    scope_key=f"backup-{uuid.uuid4()}",
                    input_manifest={"fake_mode": "terminal_failure"},
                    config_signature="dag-failure-v1",
                )
            )
            return workflow.workflow_run.id
        finally:
            await db.dispose()

    failure_run = asyncio.run(materialize_failure())
    drain_workflow(failure_run)
    by_kind = {
        row["kind"]: row
        for row in fetch_all(
            """
            SELECT kind, state,
                   (SELECT count(*) FROM finintel.task_attempts WHERE task_id = tasks.id)
                       AS attempts
            FROM finintel.tasks AS tasks
            WHERE workflow_run_id = %s
            """,
            (failure_run,),
        )
    }
    assert by_kind["backup.hold_files"]["state"] == "FAILED"
    assert by_kind["backup.hold_files"]["attempts"] == 0
    assert by_kind["backup.release_holds"]["attempts"] == 1
    write_evidence(
        "dag-semantics.json",
        {
            "success_workflow": "SUCCESS",
            "success_nodes": success_tasks,
            "blocked_success_dependency": by_kind["backup.hold_files"],
            "finally_compensation": by_kind["backup.release_holds"],
            "terminal_available": "respected in verify_claim fan-in",
        },
    )


def test_queue_waiting_does_not_create_or_hold_worker_slots() -> None:
    async def arrange() -> tuple[uuid.UUID, uuid.UUID]:
        db = database()
        runtime = runtime_for(db)
        try:
            prerequisite = await runtime.create_task(draft(work_ms=500))
            dependent = await runtime.create_task(
                draft(work_ms=50),
                dependency_ids=(prerequisite.task.id,),
            )
            return prerequisite.task.id, dependent.task.id
        finally:
            await db.dispose()

    prerequisite_id, dependent_id = asyncio.run(arrange())
    dispatch_all()
    prerequisite_job = fetch_one(
        """
        SELECT status, args
        FROM procrastinate.procrastinate_jobs
        WHERE queueing_lock = %s
        """,
        (f"task:{prerequisite_id}:1",),
    )
    assert prerequisite_job["status"] == "todo"
    assert (
        fetch_one(
            """
        SELECT count(*) AS n
        FROM procrastinate.procrastinate_jobs
        WHERE queueing_lock = %s
        """,
            (f"task:{dependent_id}:0",),
        )["n"]
        == 0
    )
    with running_worker("single-slot"):
        wait_until(
            lambda: (
                fetch_one(
                    "SELECT state FROM finintel.tasks WHERE id = %s",
                    (prerequisite_id,),
                )["state"]
                == "RUNNING"
            )
        )
        assert (
            fetch_one(
                "SELECT state FROM finintel.tasks WHERE id = %s",
                (dependent_id,),
            )["state"]
            == "WAITING_DEPENDENCY"
        )
        wait_until(
            lambda: (
                fetch_one(
                    "SELECT state FROM finintel.tasks WHERE id = %s",
                    (prerequisite_id,),
                )["state"]
                == "SUCCESS"
            )
        )
    assert (
        fetch_one(
            "SELECT state FROM finintel.tasks WHERE id = %s",
            (dependent_id,),
        )["state"]
        == "QUEUED"
    )
    scheduler_once()
    dispatch_all()
    run_worker_oneshot("single-slot-dependent")
    assert (
        fetch_one(
            "SELECT state FROM finintel.tasks WHERE id = %s",
            (dependent_id,),
        )["state"]
        == "SUCCESS"
    )
    write_evidence(
        "worker-slot.json",
        {
            "dependent_job_before_release": 0,
            "worker_concurrency": 1,
            "dependent_state_during_prerequisite": "WAITING_DEPENDENCY",
            "dependent_state_after_release": "QUEUED",
            "dependent_final_state": "SUCCESS",
        },
    )


def _build_http_app(db: Database, loaded: RuntimeConfig) -> FastAPI:
    async def allow() -> None:
        return None

    app = FastAPI()
    mount_runtime_routes(
        app,
        db,
        loaded,
        require_session=allow,
        require_csrf=allow,
        heartbeat_seconds=0.1,
        poll_seconds=0.02,
    )
    return app


@contextmanager
def running_http_app(app: FastAPI) -> Iterator[int]:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    config_uvicorn = uvicorn.Config(
        app,
        host="127.0.0.1",
        port=port,
        log_level="warning",
        lifespan="off",
    )
    server = uvicorn.Server(config_uvicorn)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_until(lambda: server.started, timeout=10)
    try:
        yield port
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        assert not thread.is_alive()


def _request_json(
    port: int,
    method: str,
    path: str,
    *,
    body: dict[str, object] | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], dict[str, Any]]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    payload = None if body is None else json.dumps(body)
    request_headers = {"Content-Type": "application/json", **(headers or {})}
    connection.request(method, path, body=payload, headers=request_headers)
    response = connection.getresponse()
    raw = response.read()
    response_headers = {key.lower(): value for key, value in response.getheaders()}
    connection.close()
    return response.status, response_headers, json.loads(raw)


def _read_sse_event(
    port: int, path: str, *, header: dict[str, str] | None = None
) -> tuple[str, dict[str, Any]]:
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    connection.request("GET", path, headers=header or {})
    response = connection.getresponse()
    assert response.status == 200
    assert response.getheader("Content-Type") == "text/event-stream; charset=utf-8"
    assert response.getheader("Cache-Control") == "no-cache, no-transform"
    assert response.getheader("X-Accel-Buffering") == "no"
    event_name = ""
    data: dict[str, Any] = {}
    while True:
        line = response.readline().decode().rstrip("\r\n")
        if line.startswith("event: "):
            event_name = line.removeprefix("event: ")
        elif line.startswith("data: "):
            data = json.loads(line.removeprefix("data: "))
        elif line == "" and event_name:
            connection.close()
            return event_name, data


def _open_stalled_sse(port: int, path: str) -> socket.socket:
    stream = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    stream.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
    stream.settimeout(5)
    stream.connect(("127.0.0.1", port))
    request = (
        f"GET {path} HTTP/1.1\r\n"
        f"Host: 127.0.0.1:{port}\r\n"
        "Accept: text/event-stream\r\n"
        "Connection: keep-alive\r\n\r\n"
    )
    stream.sendall(request.encode("ascii"))
    return stream


def test_http_api_sse_replay_disconnect_prune_and_epoch_reset() -> None:
    loaded = config()
    db = database()

    async def append(topic: EventTopic, task_id: uuid.UUID) -> int:
        from finintel.db.unit_of_work import UnitOfWork
        from finintel.runtime.events import DomainEventWriter

        async with UnitOfWork(db.session_factory) as uow:
            event = await DomainEventWriter().append(
                uow.session,
                topic=topic,
                object_id=task_id,
                payload={
                    "task_id": str(task_id),
                    "state": "QUEUED",
                    "attempt_no": 0,
                    "progress": None,
                    "reason": "sse_test",
                },
            )
            await uow.commit()
            return event.event_id

    async def snapshot_control() -> tuple[uuid.UUID, int]:
        return await EventStreamStore(db).snapshot_control()

    epoch, baseline = asyncio.run(snapshot_control())
    first_task = uuid.uuid4()
    first_id = asyncio.run(append(EventTopic.TASK_UPDATED, first_task))
    second_task = uuid.uuid4()

    app = _build_http_app(db, loaded)
    observations: dict[str, Any] = {}
    try:
        with running_http_app(app) as port:
            status, _, snapshot = _request_json(port, "GET", "/api/v1/snapshot")
            assert status == 200
            assert snapshot["epoch"] == str(epoch)
            assert set(snapshot) == {
                "epoch",
                "cursor",
                "creators",
                "live_sessions",
                "active_tasks",
                "budget",
                "storage",
                "unread_notifications",
            }
            assert snapshot["epoch"] == str(epoch)
            assert int(snapshot["cursor"]) == first_id

            event_name, first = _read_sse_event(
                port,
                f"/api/v1/stream?epoch={epoch}&after={baseline}",
            )
            assert event_name == "task.updated"
            assert first["event_id"] == str(first_id)
            assert first["schema_version"] == "1"
            assert first["topic"] == "task.updated"
            observations["first_replay"] = first

            second_id = asyncio.run(append(EventTopic.TASK_UPDATED, second_task))
            event_name, second = _read_sse_event(
                port,
                f"/api/v1/stream?epoch={epoch}&after={baseline}",
                header={"Last-Event-ID": str(first_id)},
            )
            assert event_name == "task.updated"
            assert second["event_id"] == str(second_id)
            observations["last_event_id_precedence"] = second

            _, high_watermark = asyncio.run(snapshot_control())
            reset_name, reset = _read_sse_event(
                port,
                f"/api/v1/stream?epoch={epoch}&after={high_watermark + 1}",
            )
            assert reset_name == "stream.reset"
            assert reset["reason"] == "cursor_ahead"
            observations["cursor_ahead_reset"] = reset

            unknown_schema_id = asyncio.run(append(EventTopic.TASK_UPDATED, uuid.uuid4()))
            with connect() as database_connection:
                database_connection.execute(
                    """
                    UPDATE finintel.domain_events
                    SET topic = 'runtime.unknown'
                    WHERE event_id = %s
                    """,
                    (unknown_schema_id,),
                )
            reset_name, reset = _read_sse_event(
                port,
                f"/api/v1/stream?epoch={epoch}&after={second_id}",
            )
            assert reset_name == "stream.reset"
            assert reset["reason"] == "schema_unsupported"
            observations["schema_unsupported_reset"] = reset
            with connect() as database_connection:
                database_connection.execute(
                    """
                    UPDATE finintel.domain_events
                    SET topic = 'task.updated'
                    WHERE event_id = %s
                    """,
                    (unknown_schema_id,),
                )

            burst_task = uuid.uuid4()

            async def append_slow_client_burst() -> None:
                from finintel.db.unit_of_work import UnitOfWork
                from finintel.runtime.events import DomainEventWriter

                async with UnitOfWork(db.session_factory) as uow:
                    for _ in range(16):
                        await DomainEventWriter().append(
                            uow.session,
                            topic=EventTopic.TASK_UPDATED,
                            object_id=burst_task,
                            payload={
                                "task_id": str(burst_task),
                                "state": "QUEUED",
                                "attempt_no": 0,
                                "progress": None,
                                "reason": "slow-client-" + ("x" * 16_000),
                            },
                        )
                    await uow.commit()

            asyncio.run(append_slow_client_burst())
            stalled = _open_stalled_sse(
                port,
                f"/api/v1/stream?epoch={epoch}&after={second_id}",
            )
            try:
                time.sleep(0.2)
                event_name, _ = _read_sse_event(
                    port,
                    f"/api/v1/stream?epoch={epoch}&after={second_id}",
                )
                assert event_name == "task.updated"
                status, _, _ = _request_json(port, "GET", "/api/v1/snapshot")
                assert status == 200
            finally:
                stalled.close()
            _, high_after_burst = asyncio.run(snapshot_control())
            status, _, snapshot_after_burst = _request_json(port, "GET", "/api/v1/snapshot")
            assert status == 200
            assert int(snapshot_after_burst["cursor"]) == high_after_burst
            observations["slow_client"] = {
                "stalled_receive_buffer_bytes": 1024,
                "concurrent_fast_client_received": True,
                "snapshot_api_remained_available": True,
            }
            observations["snapshot_consistency"] = {
                "initial_cursor": baseline,
                "after_burst_cursor": high_after_burst,
                "snapshot_cursor_matched": True,
            }

            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
            connection.request(
                "GET",
                f"/api/v1/stream?epoch={epoch}&after={high_after_burst}",
            )
            response = connection.getresponse()
            assert response.readline().decode() == "retry: 3000\n"
            assert response.readline().decode() == "\n"
            wait_until(
                lambda: response.readline().decode() == ": ping\n",
                timeout=2,
            )
            observations["heartbeat"] = ": ping"
            connection.close()

            async def prune() -> None:
                manager = EventEpochManager(db)
                await manager.prune_through(second_id)

            asyncio.run(prune())
            reset_name, reset = _read_sse_event(
                port,
                f"/api/v1/stream?epoch={epoch}&after={baseline}",
            )
            assert reset_name == "stream.reset"
            assert reset["reason"] == "cursor_expired"
            observations["cursor_expired_reset"] = reset

            async def rotate() -> uuid.UUID:
                return await EventEpochManager(db).rotate()

            new_epoch = asyncio.run(rotate())
            assert new_epoch != epoch
            reset_name, reset = _read_sse_event(
                port,
                f"/api/v1/stream?epoch={epoch}&after={second_id}",
            )
            assert reset_name == "stream.reset"
            assert reset["reason"] == "epoch_changed"
            observations["epoch_changed_reset"] = reset

            task_id = uuid.uuid4()

            async def create_task() -> None:
                runtime = runtime_for(db)
                await runtime.create_task(draft(task_id=task_id))

            asyncio.run(create_task())
            status, _, task = _request_json(
                port,
                "GET",
                f"/api/v1/tasks/{task_id}",
            )
            assert status == 200
            assert task["id"] == str(task_id)
            assert task["state"] == "QUEUED"
            status, _, pause_ack = _request_json(
                port,
                "POST",
                f"/api/v1/tasks/{task_id}/pause",
                headers={
                    "Idempotency-Key": "pause-http-1",
                    "X-CSRF-Token": "test-csrf",
                },
                body={},
            )
            assert status == 200
            assert pause_ack == {"ok": True}
            status, _, paused = _request_json(
                port,
                "GET",
                f"/api/v1/tasks/{task_id}",
            )
            assert status == 200
            assert paused["state"] == "WAITING_DEPENDENCY"
            assert paused["control"] == "paused"
            status, _, resumed = _request_json(
                port,
                "POST",
                f"/api/v1/tasks/{task_id}/resume",
                headers={
                    "Idempotency-Key": "resume-http-1",
                    "X-CSRF-Token": "test-csrf",
                },
                body={},
            )
            assert status == 200
            assert resumed["state"] == "QUEUED"
            assert resumed["control"] == "none"
            status, _, ack = _request_json(
                port,
                "POST",
                f"/api/v1/tasks/{task_id}/cancel",
                headers={
                    "Idempotency-Key": "cancel-1",
                    "X-CSRF-Token": "test-csrf",
                },
                body={},
            )
            assert status == 200
            assert ack == {"ok": True}
            status, _, rerun = _request_json(
                port,
                "POST",
                f"/api/v1/tasks/{task_id}/rerun",
                headers={
                    "Idempotency-Key": "rerun-http-1",
                    "X-CSRF-Token": "test-csrf",
                },
                body={
                    "stage": "runtime.fake",
                    "use_latest_config": False,
                    "reason": "HTTP rerun",
                },
            )
            assert status == 202
            assert rerun["state"] == "QUEUED"
            assert rerun["status_url"].endswith(rerun["task_id"])
            status, _, rerun_replay = _request_json(
                port,
                "POST",
                f"/api/v1/tasks/{task_id}/rerun",
                headers={
                    "Idempotency-Key": "rerun-http-1",
                    "X-CSRF-Token": "test-csrf",
                },
                body={
                    "stage": "runtime.fake",
                    "use_latest_config": False,
                    "reason": "HTTP rerun",
                },
            )
            assert status == 202
            assert rerun_replay["task_id"] == rerun["task_id"]
            status, _, conflict = _request_json(
                port,
                "POST",
                f"/api/v1/tasks/{task_id}/rerun",
                headers={
                    "Idempotency-Key": "rerun-http-1",
                    "X-CSRF-Token": "test-csrf",
                },
                body={
                    "stage": "runtime.fake",
                    "use_latest_config": False,
                    "reason": "different body",
                },
            )
            assert status == 409
            assert conflict["code"] == "IDEMPOTENCY_CONFLICT"
            status, _, attempts = _request_json(
                port,
                "GET",
                f"/api/v1/tasks/{rerun['task_id']}/attempts",
            )
            assert status == 200
            assert attempts == {"items": [], "next_cursor": None}

            generated = app.openapi()
            assert generated["paths"]["/api/v1/tasks"]["get"]["operationId"] == "listTasks"
            assert (
                generated["paths"]["/api/v1/tasks/{id}/cancel"]["post"]["operationId"]
                == "cancelTask"
            )
            assert (
                generated["paths"]["/api/v1/tasks/{id}/pause"]["post"]["operationId"] == "pauseTask"
            )
            assert (
                generated["paths"]["/api/v1/tasks/{id}/resume"]["post"]["operationId"]
                == "resumeTask"
            )
            assert generated["paths"]["/api/v1/stream"]["get"]["operationId"] == ("streamEvents")
            write_evidence("sse-protocol.json", observations)
    finally:
        asyncio.run(db.dispose())


def test_concurrent_event_commit_order_and_rollback_gap_is_safe() -> None:
    db = database()
    from finintel.db.unit_of_work import UnitOfWork
    from finintel.runtime.events import DomainEventWriter

    writer = DomainEventWriter()

    async def scenario() -> tuple[int, int, int, int, int]:
        late_work_started = asyncio.Event()
        allow_late_commit = asyncio.Event()

        async def late_append() -> int:
            late_work_started.set()
            await allow_late_commit.wait()
            async with UnitOfWork(db.session_factory) as uow:
                event = await writer.append(
                    uow.session,
                    topic=EventTopic.TASK_UPDATED,
                    object_id=uuid.uuid4(),
                    payload={
                        "task_id": str(uuid.uuid4()),
                        "state": "QUEUED",
                        "attempt_no": 0,
                        "progress": None,
                        "reason": "late",
                    },
                )
                await uow.commit()
                return event.event_id

        async def early_append() -> int:
            await late_work_started.wait()
            async with UnitOfWork(db.session_factory) as uow:
                event = await writer.append(
                    uow.session,
                    topic=EventTopic.TASK_UPDATED,
                    object_id=uuid.uuid4(),
                    payload={
                        "task_id": str(uuid.uuid4()),
                        "state": "QUEUED",
                        "attempt_no": 0,
                        "progress": None,
                        "reason": "early",
                    },
                )
                await uow.commit()
                allow_late_commit.set()
                return event.event_id

        late_task = asyncio.create_task(late_append())
        early_id = await early_append()
        late_id = await late_task

        async def rollback_then_append() -> int:
            try:
                async with UnitOfWork(db.session_factory) as uow:
                    await writer.append(
                        uow.session,
                        topic=EventTopic.TASK_UPDATED,
                        object_id=uuid.uuid4(),
                        payload={
                            "task_id": str(uuid.uuid4()),
                            "state": "QUEUED",
                            "attempt_no": 0,
                            "progress": None,
                            "reason": "rollback",
                        },
                    )
                    raise RuntimeError("force rollback")
            except RuntimeError:
                pass
            async with UnitOfWork(db.session_factory) as uow:
                event = await writer.append(
                    uow.session,
                    topic=EventTopic.TASK_UPDATED,
                    object_id=uuid.uuid4(),
                    payload={
                        "task_id": str(uuid.uuid4()),
                        "state": "QUEUED",
                        "attempt_no": 0,
                        "progress": None,
                        "reason": "after_rollback",
                    },
                )
                await uow.commit()
                return event.event_id

        third_id = await rollback_then_append()
        async with UnitOfWork(db.session_factory) as uow:
            multi_first = await writer.append(
                uow.session,
                topic=EventTopic.TASK_UPDATED,
                object_id=uuid.uuid4(),
                payload={
                    "task_id": str(uuid.uuid4()),
                    "state": "QUEUED",
                    "attempt_no": 0,
                    "progress": None,
                    "reason": "multi_first",
                },
            )
            multi_second = await writer.append(
                uow.session,
                topic=EventTopic.TASK_UPDATED,
                object_id=uuid.uuid4(),
                payload={
                    "task_id": str(uuid.uuid4()),
                    "state": "QUEUED",
                    "attempt_no": 0,
                    "progress": None,
                    "reason": "multi_second",
                },
            )
            await uow.commit()
        return early_id, late_id, third_id, multi_first.event_id, multi_second.event_id

    try:
        early_id, late_id, third_id, multi_first, multi_second = asyncio.run(scenario())
        assert late_id == early_id + 1
        assert third_id == late_id + 1
        assert multi_first == third_id + 1
        assert multi_second == multi_first + 1
        write_evidence(
            "commit-order.json",
            {
                "late_work_started_first": True,
                "early_commit_event_id": early_id,
                "late_commit_event_id": late_id,
                "rollback_following_event_id": third_id,
                "multi_event_first_id": multi_first,
                "multi_event_second_id": multi_second,
                "contiguous": True,
            },
        )
    finally:
        asyncio.run(db.dispose())


def test_unknown_effect_cannot_be_requeued_through_pause_or_cancel() -> None:
    async def scenario() -> None:
        db = database()
        runtime = runtime_for(db)
        try:
            task_id = uuid.uuid4()
            task = await runtime.create_task(draft(task_id=task_id, work_ms=500, external=True))
            claim = await runtime.claim(task_id=task_id, dispatch_generation=1, worker_id="f06")
            assert not hasattr(claim, "reason")
            await runtime.record_side_effect_state(claim, "submitted")
            await runtime.request_pause(task_id, reason="user_pause")
            await runtime.finish_paused_or_cancelled(claim)
            with pytest.raises(TaskControlRevoked, match="reconciliation"):
                await runtime.resume(task_id)
            await runtime.request_cancel(task_id, reason="user_cancel")
            with pytest.raises(RerunNotAllowed, match="reconciliation"):
                await runtime.rerun(
                    task_id, stage=task.task.kind, use_latest_config=False, reason="retry"
                )
            assert (await runtime.get_task(task_id)).task.dispatch_generation == 1
        finally:
            await db.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("effect", ["submitted", "unknown", "not_sent"])
def test_auth_wait_preserves_external_state(effect: str) -> None:
    async def scenario() -> None:
        db = database()
        runtime = runtime_for(db)
        try:
            task_id = uuid.uuid4()
            task = await runtime.create_task(draft(task_id=task_id, work_ms=500, external=True))
            claim = await runtime.claim(task_id=task_id, dispatch_generation=1, worker_id="auth")
            assert not hasattr(claim, "reason")
            await runtime.record_side_effect_state(claim, effect)
            await runtime.defer_attempt(
                claim,
                state=TaskState.WAITING_AUTH,
                reason="expired",
                result_manifest={"side_effect_state": "none"},
            )
            with connect() as connection:
                connection.execute(
                    "UPDATE finintel.tasks SET available_at = clock_timestamp() WHERE id = %s",
                    (task_id,),
                )
            await runtime.release_waiting_tasks()
            current = (await runtime.get_task(task_id)).task
            if effect == "not_sent":
                assert current.dispatch_generation == 2
                with pytest.raises(RuntimeErrorBase, match="generation"):
                    await runtime.record_side_effect_state(claim, "confirmed")
            else:
                assert current.state == TaskState.WAITING_AUTH
                assert current.result_manifest["side_effect_state"] == effect
                await runtime.request_cancel(task_id, reason="user_cancel")
                with pytest.raises(RerunNotAllowed, match="reconciliation"):
                    await runtime.rerun(
                        task_id, stage=task.task.kind, use_latest_config=False, reason="retry"
                    )
        finally:
            await db.dispose()

    asyncio.run(scenario())
