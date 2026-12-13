from __future__ import annotations

import time

from conftest import app, fetch_all, run_worker, unique_marker, wait_until


def _percentile(values: list[float], fraction: float) -> float:
    ordered = sorted(values)
    index = max(0, min(len(ordered) - 1, int(len(ordered) * fraction) - 1))
    return ordered[index]


def test_queue_enqueue_and_worker_throughput() -> None:
    marker = unique_marker("throughput")
    job_kwargs = [{"marker": f"{marker}-{index}", "duration_ms": 30} for index in range(50)]

    started = time.perf_counter()
    with app.open():
        job_ids = app.configure_task(
            "poc02.concurrency_probe",
            queue="poc02_queue_a",
        ).batch_defer(*job_kwargs)
    enqueue_elapsed = time.perf_counter() - started

    def all_done() -> bool:
        rows = fetch_all(
            """
            SELECT id, status
            FROM procrastinate.procrastinate_jobs
            WHERE id = ANY(%s)
            """,
            (job_ids,),
        )
        return len(rows) == len(job_ids) and all(row["status"] == "succeeded" for row in rows)

    started = time.perf_counter()
    with run_worker("throughput-worker", ["poc02_queue_a"], concurrency=4):
        wait_until(all_done, timeout=30)
    worker_elapsed = time.perf_counter() - started

    events = fetch_all(
        """
        SELECT job_id, type, at
        FROM procrastinate.procrastinate_events
        WHERE job_id = ANY(%s)
          AND type IN ('started', 'succeeded')
        ORDER BY job_id, id
        """,
        (job_ids,),
    )
    by_job: dict[int, dict] = {}
    for event in events:
        row = by_job.setdefault(event["job_id"], {})
        row[event["type"]] = event["at"]
    durations = [
        (row["succeeded"] - row["started"]).total_seconds() * 1000 for row in by_job.values()
    ]

    print(f"PERF queue_enqueue n=50 elapsed_s={enqueue_elapsed:.4f} qps={50 / enqueue_elapsed:.1f}")
    print(
        f"PERF worker_concurrency4 n=50 elapsed_s={worker_elapsed:.4f} "
        f"qps={50 / worker_elapsed:.1f} "
        f"p50_ms={_percentile(durations, 0.50):.2f} "
        f"p95_ms={_percentile(durations, 0.95):.2f} "
        f"p99_ms={_percentile(durations, 0.99):.2f}"
    )
