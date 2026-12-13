from __future__ import annotations

import datetime as dt
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

from conftest import app, connect, fetch_all, fetch_one, unique_marker
from psycopg.types.json import Jsonb


def test_direct_procrastinate_defer_can_join_business_transaction() -> None:
    marker = unique_marker("direct-tx")
    task_id = uuid.uuid4()
    with app.open():
        with connect() as conn:
            try:
                with conn.transaction():
                    conn.execute(
                        """
                        INSERT INTO finintel.tasks(
                            id, kind, state, idempotency_key, dispatch_generation
                        )
                        VALUES (%s, 'poc02.direct', 'QUEUED', %s, 1)
                        """,
                        (task_id, f"direct:{marker}"),
                    )
                    job_id = app.configure_task(
                        "poc02.execute",
                        queue="poc02_queue_a",
                        queueing_lock=f"task:{task_id}:1",
                        connection=conn,
                    ).defer(
                        task_id=str(task_id),
                        dispatch_generation=1,
                    )
                    visible = conn.execute(
                        """
                        SELECT COUNT(*) AS n
                        FROM procrastinate.procrastinate_jobs
                        WHERE id = %s
                        """,
                        (job_id,),
                    ).fetchone()["n"]
                    assert visible == 1
                    raise RuntimeError("rollback probe")
            except RuntimeError as exc:
                assert str(exc) == "rollback probe"

    assert (
        fetch_one(
            "SELECT COUNT(*) AS n FROM finintel.tasks WHERE id = %s",
            (task_id,),
        )["n"]
        == 0
    )
    assert (
        fetch_one(
            """
        SELECT COUNT(*) AS n
        FROM procrastinate.procrastinate_jobs
        WHERE queueing_lock = %s
        """,
            (f"task:{task_id}:1",),
        )["n"]
        == 0
    )


def _reserve_once(
    index: int,
    *,
    day_id: uuid.UUID,
    month_id: uuid.UUID,
    request_prefix: str,
) -> tuple[bool, float]:
    started = time.perf_counter()
    with connect() as conn:
        with conn.transaction():
            day = conn.execute(
                """
                SELECT *
                FROM finintel.budget_periods
                WHERE id = %s
                FOR UPDATE
                """,
                (day_id,),
            ).fetchone()
            month = conn.execute(
                """
                SELECT *
                FROM finintel.budget_periods
                WHERE id = %s
                FOR UPDATE
                """,
                (month_id,),
            ).fetchone()
            cost = 1
            day_available = day["limit_amount"] - day["reserved_amount"] - day["spent_amount"]
            month_available = (
                month["limit_amount"] - month["reserved_amount"] - month["spent_amount"]
            )
            if day_available < cost or month_available < cost:
                return False, time.perf_counter() - started
            conn.execute(
                """
                UPDATE finintel.budget_periods
                SET reserved_amount = reserved_amount + %s
                WHERE id = %s
                """,
                (cost, day_id),
            )
            conn.execute(
                """
                UPDATE finintel.budget_periods
                SET reserved_amount = reserved_amount + %s
                WHERE id = %s
                """,
                (cost, month_id),
            )
            conn.execute(
                """
                INSERT INTO finintel.usage_reservations(
                    request_key, day_budget_id, month_budget_id,
                    estimated_amount, state
                )
                VALUES (%s, %s, %s, %s, 'reserved')
                """,
                (
                    f"{request_prefix}:{index}",
                    day_id,
                    month_id,
                    cost,
                ),
            )
    return True, time.perf_counter() - started


def test_concurrent_day_month_budget_and_unknown_reconciliation() -> None:
    day_id = uuid.uuid4()
    month_id = uuid.uuid4()
    period_seed = uuid.uuid4().int
    day_start = dt.datetime(
        2200 + period_seed % 700,
        1,
        1,
        tzinfo=dt.UTC,
    ) + dt.timedelta(days=period_seed % 300)
    with connect() as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO finintel.budget_periods(
                    id, kind, period_start, period_end, currency, limit_amount
                )
                VALUES
                    (%s, 'day', %s, %s, 'CNY', 7),
                    (%s, 'month', %s, %s, 'CNY', 9)
                """,
                (
                    day_id,
                    day_start,
                    day_start + dt.timedelta(days=1),
                    month_id,
                    day_start,
                    day_start + dt.timedelta(days=31),
                ),
            )

    request_prefix = unique_marker("budget")
    started = time.perf_counter()
    with ThreadPoolExecutor(max_workers=25) as executor:
        outcomes = list(
            executor.map(
                lambda index: _reserve_once(
                    index,
                    day_id=day_id,
                    month_id=month_id,
                    request_prefix=request_prefix,
                ),
                range(50),
            )
        )
    elapsed = time.perf_counter() - started
    successes = [duration for accepted, duration in outcomes if accepted]
    assert len(successes) == 7
    print(
        f"PERF budget_reserve n=50 accepted=7 elapsed_s={elapsed:.4f} "
        f"p95_ms={sorted(successes)[int(len(successes) * 0.95) - 1] * 1000:.2f}"
    )

    budgets = {
        row["kind"]: row
        for row in fetch_all(
            """
            SELECT kind, reserved_amount, spent_amount
            FROM finintel.budget_periods
            WHERE id = ANY(%s)
            """,
            ([day_id, month_id],),
        )
    }
    assert budgets["day"]["reserved_amount"] == 7
    assert budgets["month"]["reserved_amount"] == 7
    assert budgets["day"]["spent_amount"] == 0
    assert budgets["month"]["spent_amount"] == 0

    reservation = fetch_one(
        """
        SELECT *
        FROM finintel.usage_reservations
        WHERE request_key LIKE %s
        ORDER BY request_key
        LIMIT 1
        """,
        (f"{request_prefix}:%",),
    )
    with connect() as conn:
        with conn.transaction():
            conn.execute(
                """
                UPDATE finintel.usage_reservations
                SET state = 'submitted'
                WHERE id = %s
                """,
                (reservation["id"],),
            )
        with conn.transaction():
            conn.execute(
                """
                UPDATE finintel.usage_reservations
                SET state = 'unknown'
                WHERE id = %s
                """,
                (reservation["id"],),
            )
    unchanged = fetch_one(
        """
        SELECT reserved_amount
        FROM finintel.budget_periods
        WHERE id = %s
        """,
        (day_id,),
    )["reserved_amount"]
    assert unchanged == 7

    eighth_accepted, _ = _reserve_once(
        999,
        day_id=day_id,
        month_id=month_id,
        request_prefix=request_prefix,
    )
    assert eighth_accepted is False

    with connect() as conn:
        with conn.transaction():
            day_locked = conn.execute(
                "SELECT * FROM finintel.budget_periods WHERE id = %s FOR UPDATE",
                (day_id,),
            ).fetchone()
            month_locked = conn.execute(
                "SELECT * FROM finintel.budget_periods WHERE id = %s FOR UPDATE",
                (month_id,),
            ).fetchone()
            unknown = conn.execute(
                """
                SELECT *
                FROM finintel.usage_reservations
                WHERE id = %s
                FOR UPDATE
                """,
                (reservation["id"],),
            ).fetchone()
            assert day_locked["reserved_amount"] == 7
            assert month_locked["reserved_amount"] == 7
            assert unknown["state"] == "unknown"
            actual = unknown["estimated_amount"]
            conn.execute(
                """
                UPDATE finintel.budget_periods
                SET reserved_amount = reserved_amount - %s,
                    spent_amount = spent_amount + %s
                WHERE id = ANY(%s)
                """,
                (actual, actual, [day_id, month_id]),
            )
            conn.execute(
                """
                UPDATE finintel.usage_reservations
                SET state = 'settled'
                WHERE id = %s
                """,
                (reservation["id"],),
            )
            conn.execute(
                """
                INSERT INTO finintel.usage_ledger(
                    reservation_id, entry_key, provider, native_amount,
                    native_currency, budget_amount, budget_currency, fx_rate,
                    pricing_snapshot, usage, quality
                )
                VALUES (
                    %s, %s, 'fake-provider', %s, 'CNY', %s, 'CNY', 1,
                    %s, %s, 'reconciled'
                )
                """,
                (
                    reservation["id"],
                    f"reconcile:{reservation['id']}",
                    actual,
                    actual,
                    Jsonb({"source": "poc02"}),
                    Jsonb({"calls": 1}),
                ),
            )
    settled_budgets = fetch_all(
        """
        SELECT kind, reserved_amount, spent_amount
        FROM finintel.budget_periods
        WHERE id = ANY(%s)
        """,
        ([day_id, month_id],),
    )
    assert {(row["reserved_amount"], row["spent_amount"]) for row in settled_budgets} == {(6, 1)}


def test_sse_cursor_commit_order_rollback_and_multi_event() -> None:
    baseline = fetch_one("SELECT last_id FROM finintel.event_cursor WHERE singleton")["last_id"]
    topic_prefix = unique_marker("sse")
    t1_ready = threading.Event()
    t2_committed = threading.Event()
    assigned: dict[str, int] = {}

    def transaction_one() -> None:
        with connect() as conn:
            conn.execute(
                """
                INSERT INTO finintel.audit_log(actor, operation, changes)
                VALUES ('t1', 'sse-order-probe', %s)
                """,
                (Jsonb({"phase": "before-cursor"}),),
            )
            t1_ready.set()
            assert t2_committed.wait(timeout=10)
            event_id = conn.execute(
                """
                UPDATE finintel.event_cursor
                SET last_id = last_id + 1
                WHERE singleton
                RETURNING last_id
                """
            ).fetchone()["last_id"]
            conn.execute(
                """
                INSERT INTO finintel.domain_events(event_id, topic, payload)
                VALUES (%s, %s, %s)
                """,
                (
                    event_id,
                    f"{topic_prefix}:t1",
                    Jsonb({"commit": "t1"}),
                ),
            )
            conn.commit()
            assigned["t1"] = event_id

    def transaction_two() -> None:
        assert t1_ready.wait(timeout=10)
        with connect() as conn:
            event_id = conn.execute(
                """
                UPDATE finintel.event_cursor
                SET last_id = last_id + 1
                WHERE singleton
                RETURNING last_id
                """
            ).fetchone()["last_id"]
            conn.execute(
                """
                INSERT INTO finintel.domain_events(event_id, topic, payload)
                VALUES (%s, %s, %s)
                """,
                (
                    event_id,
                    f"{topic_prefix}:t2",
                    Jsonb({"commit": "t2"}),
                ),
            )
            conn.commit()
            assigned["t2"] = event_id
            t2_committed.set()

    first = threading.Thread(target=transaction_one)
    second = threading.Thread(target=transaction_two)
    first.start()
    second.start()
    first.join(timeout=15)
    second.join(timeout=15)
    assert not first.is_alive() and not second.is_alive()
    assert assigned["t2"] == baseline + 1
    assert assigned["t1"] == baseline + 2

    with connect() as conn:
        with conn.transaction(force_rollback=True):
            rolled_back = conn.execute(
                """
                UPDATE finintel.event_cursor
                SET last_id = last_id + 1
                WHERE singleton
                RETURNING last_id
                """
            ).fetchone()["last_id"]
            conn.execute(
                """
                INSERT INTO finintel.domain_events(event_id, topic, payload)
                VALUES (%s, %s, %s)
                """,
                (
                    rolled_back,
                    f"{topic_prefix}:rollback",
                    Jsonb({"rolled_back": True}),
                ),
            )

    with connect() as conn:
        with conn.transaction():
            last = conn.execute(
                """
                UPDATE finintel.event_cursor
                SET last_id = last_id + 2
                WHERE singleton
                RETURNING last_id
                """
            ).fetchone()["last_id"]
            first_id, second_id = last - 1, last
            conn.execute(
                """
                INSERT INTO finintel.domain_events(event_id, topic, payload)
                VALUES
                    (%s, %s, %s),
                    (%s, %s, %s)
                """,
                (
                    first_id,
                    f"{topic_prefix}:multi-1",
                    Jsonb({"batch": 1}),
                    second_id,
                    f"{topic_prefix}:multi-2",
                    Jsonb({"batch": 2}),
                ),
            )
    assert first_id == baseline + 3
    assert second_id == baseline + 4

    committed = fetch_all(
        """
        SELECT event_id, topic
        FROM finintel.domain_events
        WHERE event_id > %s
        ORDER BY event_id
        """,
        (baseline,),
    )
    assert [row["event_id"] for row in committed] == [
        baseline + 1,
        baseline + 2,
        baseline + 3,
        baseline + 4,
    ]
    assert not any("rollback" in row["topic"] for row in committed)


def _insert_dag_task(
    conn,
    *,
    name: str,
    state: str = "PENDING",
    workflow_run_id: uuid.UUID | None = None,
) -> uuid.UUID:
    task_id = uuid.uuid4()
    conn.execute(
        """
        INSERT INTO finintel.tasks(
            id, kind, state, idempotency_key, workflow_run_id, input_manifest
        )
        VALUES (%s, %s, %s, %s, %s, %s)
        """,
        (
            task_id,
            name,
            state,
            f"dag:{uuid.uuid4()}",
            workflow_run_id,
            Jsonb({"node": name}),
        ),
    )
    return task_id


def test_dynamic_dag_cycles_barrier_and_fan_in_transaction_rules() -> None:
    with connect() as conn:
        with conn.transaction():
            run_id = conn.execute(
                """
                INSERT INTO finintel.workflow_runs(
                    workflow_key, workflow_version, scope_key, run_key, state
                )
                VALUES (
                    'poc02.dynamic', '1', %s, %s, 'RUNNING'
                )
                RETURNING id
                """,
                (str(uuid.uuid4()), f"poc02-run-{uuid.uuid4()}"),
            ).fetchone()["id"]
            task_a = _insert_dag_task(conn, name="A", state="SUCCESS", workflow_run_id=run_id)
            task_b = _insert_dag_task(conn, name="B", state="SUCCESS", workflow_run_id=run_id)
            task_c = _insert_dag_task(conn, name="C", state="PENDING", workflow_run_id=run_id)
            conn.execute(
                """
                INSERT INTO finintel.task_dependencies(task_id, depends_on_id)
                VALUES (%s, %s), (%s, %s)
                """,
                (task_b, task_a, task_c, task_b),
            )
            would_cycle = conn.execute(
                """
                WITH RECURSIVE reach(node) AS (
                    SELECT %s::uuid
                    UNION
                    SELECT d.depends_on_id
                    FROM finintel.task_dependencies d
                    JOIN reach r ON d.task_id = r.node
                )
                SELECT EXISTS(
                    SELECT 1 FROM reach WHERE node = %s
                ) AS would_cycle
                """,
                (task_c, task_a),
            ).fetchone()["would_cycle"]
            assert would_cycle is True

            barrier_id = uuid.uuid4()
            expected = [task_a, task_b]
            conn.execute(
                """
                INSERT INTO finintel.workflow_barriers(
                    id, workflow_run_id, barrier_key, sealed,
                    expected_task_ids, coverage_manifest
                )
                VALUES (%s, %s, 'fanin.core', true, %s, %s)
                """,
                (
                    barrier_id,
                    run_id,
                    expected,
                    Jsonb({"required": ["A", "B"]}),
                ),
            )
            barrier = conn.execute(
                """
                SELECT sealed, expected_task_ids
                FROM finintel.workflow_barriers
                WHERE id = %s
                FOR UPDATE
                """,
                (barrier_id,),
            ).fetchone()
            assert barrier["sealed"] is True

            # PARTIAL_SUCCESS is deliberately not promoted to SUCCESS.
            conn.execute(
                "UPDATE finintel.tasks SET state = 'PARTIAL_SUCCESS' WHERE id = %s",
                (task_b,),
            )
            not_all_success = conn.execute(
                """
                SELECT COUNT(*) AS n
                FROM finintel.tasks
                WHERE id = ANY(%s) AND state = 'SUCCESS'
                """,
                (expected,),
            ).fetchone()["n"]
            assert not_all_success == 1
            released_before = conn.execute(
                """
                SELECT released_at
                FROM finintel.workflow_barriers
                WHERE id = %s
                """,
                (barrier_id,),
            ).fetchone()["released_at"]
            assert released_before is None

            conn.execute(
                "UPDATE finintel.tasks SET state = 'SUCCESS' WHERE id = %s",
                (task_b,),
            )
            all_success = conn.execute(
                """
                SELECT COUNT(*) AS n
                FROM finintel.tasks
                WHERE id = ANY(%s) AND state = 'SUCCESS'
                """,
                (expected,),
            ).fetchone()["n"]
            assert all_success == len(expected)
            downstream_id = _insert_dag_task(
                conn,
                name="FAN_IN",
                state="QUEUED",
                workflow_run_id=run_id,
            )
            conn.execute(
                """
                INSERT INTO finintel.outbox(dedup_key, topic, payload)
                VALUES (%s, 'task.ready', %s)
                """,
                (
                    f"{downstream_id}:1",
                    Jsonb(
                        {
                            "task_id": str(downstream_id),
                            "dispatch_generation": 1,
                        }
                    ),
                ),
            )
            conn.execute(
                """
                UPDATE finintel.workflow_barriers
                SET released_at = clock_timestamp()
                WHERE id = %s
                """,
                (barrier_id,),
            )
            assert (
                conn.execute(
                    """
                SELECT COUNT(*) AS n
                FROM finintel.outbox
                WHERE dedup_key = %s
                """,
                    (f"{downstream_id}:1",),
                ).fetchone()["n"]
                == 1
            )

            empty_barrier = uuid.uuid4()
            conn.execute(
                """
                INSERT INTO finintel.workflow_barriers(
                    id, workflow_run_id, barrier_key, sealed,
                    expected_task_ids, coverage_manifest, released_at
                )
                VALUES (
                    %s, %s, 'fanin.empty', true, '{}', %s, clock_timestamp()
                )
                """,
                (
                    empty_barrier,
                    run_id,
                    Jsonb({"optional_children": 0, "no_op": True}),
                ),
            )
            empty = conn.execute(
                """
                SELECT expected_task_ids, released_at, coverage_manifest
                FROM finintel.workflow_barriers
                WHERE id = %s
                """,
                (empty_barrier,),
            ).fetchone()
            assert empty["expected_task_ids"] == []
            assert empty["released_at"] is not None
            assert empty["coverage_manifest"]["no_op"] is True
