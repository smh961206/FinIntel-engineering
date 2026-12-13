from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import psycopg
import pytest
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from poc02_runtime import app

POC_DIR = Path(__file__).resolve().parents[1]
PYTHON = sys.executable

APP_DSN = os.environ["POC02_APP_DSN"]
OWNER_DSN = os.environ["POC02_OWNER_DSN"]
BACKUP_DSN = os.environ["POC02_BACKUP_DSN"]
ALEMBIC_DSN = os.environ["POC02_ALEMBIC_DSN"]


def connect(role: str = "app", *, dsn: str | None = None):
    selected = {
        "app": APP_DSN,
        "owner": OWNER_DSN,
        "backup": BACKUP_DSN,
        "alembic": ALEMBIC_DSN,
    }[role]
    return psycopg.connect(
        dsn or selected,
        autocommit=False,
        row_factory=dict_row,
        connect_timeout=5,
    )


def fetch_one(
    query: str,
    params: tuple[Any, ...] = (),
    *,
    role: str = "app",
) -> dict[str, Any]:
    with connect(role) as conn:
        return conn.execute(query, params).fetchone()


def fetch_all(
    query: str,
    params: tuple[Any, ...] = (),
    *,
    role: str = "app",
) -> list[dict[str, Any]]:
    with connect(role) as conn:
        return conn.execute(query, params).fetchall()


def wait_until(
    predicate: Callable[[], Any],
    *,
    timeout: float = 20,
    interval: float = 0.1,
    message: str = "condition not reached",
) -> Any:
    deadline = time.monotonic() + timeout
    last_value: Any = None
    while time.monotonic() < deadline:
        last_value = predicate()
        if last_value:
            return last_value
        time.sleep(interval)
    raise AssertionError(f"{message}; last_value={last_value!r}")


def unique_marker(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex}"


@dataclass
class RunningWorker:
    name: str
    process: subprocess.Popen[bytes]
    log_path: Path

    def stop(self, *, force: bool = False) -> None:
        if self.process.poll() is not None:
            return
        if force:
            self.process.kill()
        else:
            self.process.terminate()
        try:
            self.process.wait(timeout=8)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait(timeout=5)

    def logs(self) -> str:
        return self.log_path.read_text(encoding="utf-8", errors="replace")


@contextmanager
def run_worker(
    name: str,
    queues: list[str],
    *,
    concurrency: int = 1,
) -> Iterator[RunningWorker]:
    baseline = fetch_one("SELECT COUNT(*) AS n FROM procrastinate.procrastinate_workers")["n"]
    log_fd, log_name = tempfile.mkstemp(prefix=f"poc02-{name}-", suffix=".log")
    os.close(log_fd)
    log_path = Path(log_name)
    env = os.environ.copy()
    env["PYTHONUNBUFFERED"] = "1"
    log_file = log_path.open("wb")
    try:
        process = subprocess.Popen(
            [
                PYTHON,
                "-m",
                "poc02_runtime",
                "worker",
                "--name",
                name,
                "--queues",
                ",".join(queues),
                "--concurrency",
                str(concurrency),
            ],
            cwd=POC_DIR,
            env=env,
            stdout=log_file,
            stderr=subprocess.STDOUT,
        )
    finally:
        log_file.close()
    worker = RunningWorker(name=name, process=process, log_path=log_path)
    try:
        wait_until(
            lambda: (
                fetch_one("SELECT COUNT(*) AS n FROM procrastinate.procrastinate_workers")["n"]
                > baseline
            ),
            message=f"worker {name} did not register",
        )
        yield worker
    finally:
        worker.stop()


def run_worker_oneshot(
    name: str,
    queues: list[str],
    *,
    concurrency: int = 1,
    timeout: float = 90,
) -> str:
    result = subprocess.run(
        [
            PYTHON,
            "-m",
            "poc02_runtime",
            "worker",
            "--name",
            name,
            "--queues",
            ",".join(queues),
            "--concurrency",
            str(concurrency),
            "--one-shot",
        ],
        cwd=POC_DIR,
        env=os.environ.copy(),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        timeout=timeout,
        check=False,
    )
    output = result.stdout.decode("utf-8", errors="replace")
    assert result.returncode == 0, output
    return output


def defer(
    task_name: str,
    *,
    queue: str,
    task_kwargs: dict[str, Any],
    lock: str | None = None,
    queueing_lock: str | None = None,
    priority: int = 0,
    schedule_in: dict[str, float] | None = None,
) -> int:
    with app.open():
        return app.configure_task(
            task_name,
            queue=queue,
            lock=lock,
            queueing_lock=queueing_lock,
            priority=priority,
            schedule_in=schedule_in,
        ).defer(**task_kwargs)


def create_queued_business_task(
    *,
    marker: str,
    mode: str = "normal",
    generation: int = 1,
    work_ms: int = 100,
) -> tuple[uuid.UUID, uuid.UUID]:
    task_id = uuid.uuid4()
    with connect("app") as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO finintel.tasks(
                    id, kind, state, idempotency_key, input_manifest,
                    priority, dispatch_generation
                )
                VALUES (%s, 'poc02.message', 'QUEUED', %s, %s, 0, %s)
                """,
                (
                    task_id,
                    f"poc02:{marker}:{task_id}:{generation}",
                    Jsonb({"mode": mode, "work_ms": work_ms}),
                    generation,
                ),
            )
            outbox_id = conn.execute(
                """
                INSERT INTO finintel.outbox(dedup_key, topic, payload)
                VALUES (%s, 'task.ready', %s)
                RETURNING id
                """,
                (
                    f"{task_id}:{generation}",
                    Jsonb(
                        {
                            "task_id": str(task_id),
                            "dispatch_generation": generation,
                        }
                    ),
                ),
            ).fetchone()["id"]
    return task_id, outbox_id


@pytest.fixture(scope="session")
def paths() -> dict[str, Path]:
    return {
        "repo": POC_DIR.parents[1],
        "poc": POC_DIR,
    }
