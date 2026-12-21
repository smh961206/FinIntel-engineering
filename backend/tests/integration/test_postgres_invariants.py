from __future__ import annotations

import asyncio
import os
import uuid
from collections.abc import Generator
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Any

import psycopg
import pytest
from sqlalchemy import text

from finintel.db.invariants import (
    append_domain_event,
    barrier_can_release,
    release_unsubmitted_reservation,
    reserve_budget,
    task_and_outbox,
)
from finintel.db.models import BudgetPeriod, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.db.unit_of_work import UnitOfWork

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        os.environ.get("M002_APP_DSN") is None,
        reason="real PostgreSQL integration DSNs are not configured",
    ),
]


def _dsn(role: str) -> str:
    value = os.environ.get(f"M002_{role.upper()}_DSN")
    if value is None:
        raise RuntimeError(f"missing M002_{role.upper()}_DSN")
    return value


@pytest.fixture
def app_conn() -> Generator[psycopg.Connection[Any]]:
    with psycopg.connect(_dsn("app"), autocommit=True) as connection:
        yield connection


def expect_sqlstate(
    connection: psycopg.Connection[Any],
    sql: str,
    params: tuple[object, ...] = (),
) -> str:
    with pytest.raises(psycopg.Error) as error, connection.transaction():
        connection.execute(sql, params)
    assert error.value.sqlstate is not None
    return error.value.sqlstate


def create_creator(connection: psycopg.Connection[Any], name: str) -> uuid.UUID:
    creator_id = uuid.uuid4()
    connection.execute(
        "INSERT INTO finintel.creators(id, name) VALUES (%s, %s)",
        (creator_id, name),
    )
    return creator_id


def create_account(
    connection: psycopg.Connection[Any],
    creator_id: uuid.UUID,
    *,
    platform: str = "bilibili",
    live_enabled: bool = False,
) -> uuid.UUID:
    account_id = uuid.uuid4()
    connection.execute(
        """
        INSERT INTO finintel.platform_accounts(
            id, creator_id, platform, external_uid, live_enabled
        )
        VALUES (%s, %s, %s, %s, %s)
        """,
        (account_id, creator_id, platform, f"uid-{uuid.uuid4()}", live_enabled),
    )
    return account_id


def create_content(
    connection: psycopg.Connection[Any],
    creator_id: uuid.UUID,
) -> uuid.UUID:
    content_id = uuid.uuid4()
    connection.execute(
        """
        INSERT INTO finintel.contents(id, creator_id, kind, title, state)
        VALUES (%s, %s, 'video', 'test content', 'ready')
        """,
        (content_id, creator_id),
    )
    return content_id


def test_live_platform_publication_and_cross_creator_constraints(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.transaction():
        creator_a = create_creator(app_conn, f"creator-a-{uuid.uuid4()}")
        creator_b = create_creator(app_conn, f"creator-b-{uuid.uuid4()}")
        account_a = create_account(app_conn, creator_a, live_enabled=True)
        account_b = create_account(app_conn, creator_b)
        content_a = create_content(app_conn, creator_a)
        content_b = create_content(app_conn, creator_b)

    with app_conn.transaction():
        create_account(app_conn, creator_a, platform="douyin", live_enabled=True)
        enabled = app_conn.execute(
            "SELECT count(*) FROM finintel.platform_accounts WHERE creator_id=%s AND live_enabled",
            (creator_a,),
        ).fetchone()
        assert enabled == (2,)
    assert (
        expect_sqlstate(
            app_conn,
            "INSERT INTO finintel.platform_accounts "
            "(creator_id, platform, external_uid, live_enabled) "
            "VALUES (%s, 'douyin', %s, true)",
            (creator_a, f"uid-{uuid.uuid4()}"),
        )
        == "23505"
    )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.publications(
                creator_id, content_id, account_id, platform,
                external_id, canonical_url
            )
            VALUES (%s, %s, %s, 'bilibili', %s, 'https://example.invalid/p')
            """,
            (creator_a, content_a, account_b, f"pub-{uuid.uuid4()}"),
        )
        == "23503"
    )
    with app_conn.transaction():
        app_conn.execute(
            """
            INSERT INTO finintel.publications(
                creator_id, content_id, account_id, platform,
                external_id, canonical_url
            )
            VALUES (%s, %s, %s, 'bilibili', %s, 'https://example.invalid/valid')
            """,
            (creator_a, content_a, account_a, f"pub-{uuid.uuid4()}"),
        )
    assert (
        expect_sqlstate(
            app_conn,
            "UPDATE finintel.contents SET merged_into_id = id WHERE id = %s",
            (content_a,),
        )
        == "23514"
    )
    assert (
        expect_sqlstate(
            app_conn,
            "UPDATE finintel.contents SET merged_into_id = %s WHERE id = %s",
            (content_b, content_a),
        )
        == "23503"
    )


def test_current_version_and_immutable_history_constraints(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.transaction():
        creator_id = create_creator(app_conn, f"version-{uuid.uuid4()}")
        content_id = create_content(app_conn, creator_id)
        document_a = uuid.uuid4()
        document_b = uuid.uuid4()
        version_a = uuid.uuid4()
        version_b = uuid.uuid4()
        app_conn.execute(
            """
            INSERT INTO finintel.documents(id, content_id, kind)
            VALUES (%s, %s, 'report'), (%s, %s, 'report')
            """,
            (document_a, content_id, document_b, content_id),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.document_versions(
                id, document_id, revision, origin, body, schema_version, input_hash
            )
            VALUES
                (%s, %s, 1, 'source', 'raw-a', '1', 'hash-a'),
                (%s, %s, 1, 'source', 'raw-b', '1', 'hash-b')
            """,
            (version_a, document_a, version_b, document_b),
        )
        app_conn.execute(
            "UPDATE finintel.documents SET current_version_id = %s WHERE id = %s",
            (version_a, document_a),
        )

    assert (
        expect_sqlstate(
            app_conn,
            "UPDATE finintel.documents SET current_version_id = %s WHERE id = %s",
            (version_a, document_b),
        )
        == "23503"
    )
    assert (
        expect_sqlstate(
            app_conn,
            "UPDATE finintel.document_versions SET body = 'overwritten' WHERE id = %s",
            (version_a,),
        )
        == "23000"
    )
    assert (
        expect_sqlstate(
            app_conn,
            "DELETE FROM finintel.document_versions WHERE id = %s",
            (version_a,),
        )
        == "23000"
    )


def test_shared_media_reference_and_cleanup_protection(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.transaction():
        creator_id = create_creator(app_conn, f"media-{uuid.uuid4()}")
        content_id = create_content(app_conn, creator_id)
        blob_id = uuid.uuid4()
        artifact_a = uuid.uuid4()
        artifact_b = uuid.uuid4()
        app_conn.execute(
            """
            INSERT INTO finintel.media_blobs(
                id, sha256, relative_path, size_bytes, mime_type, state, sealed_at
            )
            VALUES (%s, %s, %s, 10, 'video/x-matroska', 'ready', now())
            """,
            (blob_id, "a" * 64, f"media/{uuid.uuid4()}.mkv"),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.media_artifacts(
                id, content_id, blob_id, kind, retention_class
            )
            VALUES
                (%s, %s, %s, 'video', 'seven_days'),
                (%s, %s, %s, 'video', 'seven_days')
            """,
            (artifact_a, content_id, blob_id, artifact_b, content_id, blob_id),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.media_holds(artifact_id, reason)
            VALUES (%s, 'test export hold')
            """,
            (artifact_a,),
        )

    assert (
        expect_sqlstate(
            app_conn,
            "DELETE FROM finintel.media_blobs WHERE id = %s",
            (blob_id,),
        )
        == "23000"
    )
    assert (
        expect_sqlstate(
            app_conn,
            "DELETE FROM finintel.media_artifacts WHERE id = %s",
            (artifact_a,),
        )
        == "23503"
    )


def test_task_generation_lease_fence_and_idempotency(
    app_conn: psycopg.Connection[Any],
) -> None:
    task_id = uuid.uuid4()
    idempotency_key = f"task-{uuid.uuid4()}"
    with app_conn.transaction():
        app_conn.execute(
            """
            INSERT INTO finintel.tasks(id, kind, state, idempotency_key)
            VALUES (%s, 'index', 'PENDING', %s)
            """,
            (task_id, idempotency_key),
        )
        generation = app_conn.execute(
            """
            SELECT dispatch_generation
            FROM finintel.task_dispatch_generations
            WHERE task_id = %s
            """,
            (task_id,),
        ).fetchone()
        assert generation == (0,)

    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.tasks(kind, state, idempotency_key)
            VALUES ('index', 'PENDING', %s)
            """,
            (idempotency_key,),
        )
        == "23505"
    )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.task_attempts(task_id, attempt_no, fence, state)
            VALUES (%s, 1, 1, 'NOT_A_STATE')
            """,
            (task_id,),
        )
        == "23514"
    )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.task_attempts(task_id, attempt_no, fence, state)
            VALUES (%s, 1, 1, 'RUNNING')
            """,
            (task_id,),
        )
        == "23514"
    )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.task_attempts(
                task_id, attempt_no, fence, state,
                heartbeat_at, lease_expires_at, dispatch_generation
            )
            VALUES (%s, 1, 1, 'RUNNING', now(), now() + interval '60 seconds', 1)
            """,
            (task_id,),
        )
        == "23503"
    )

    with app_conn.transaction():
        app_conn.execute(
            "UPDATE finintel.tasks SET dispatch_generation = 1 WHERE id = %s",
            (task_id,),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.task_attempts(
                id, task_id, attempt_no, fence, state,
                heartbeat_at, lease_expires_at, dispatch_generation
            )
            VALUES (%s, %s, 1, 1, 'RUNNING', now(), now() + interval '60 seconds', 1)
            """,
            (uuid.uuid4(), task_id),
        )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.task_attempts(
                task_id, attempt_no, fence, state,
                heartbeat_at, lease_expires_at, dispatch_generation
            )
            VALUES (%s, 2, 2, 'RUNNING', now(), now() + interval '60 seconds', 1)
            """,
            (task_id,),
        )
        == "23505"
    )


def test_dynamic_dag_cycle_and_barrier_membership(
    app_conn: psycopg.Connection[Any],
) -> None:
    workflow_run_id = uuid.uuid4()
    barrier_id = uuid.uuid4()
    task_a = uuid.uuid4()
    task_b = uuid.uuid4()
    task_c = uuid.uuid4()
    other_run_id = uuid.uuid4()
    other_task_id = uuid.uuid4()
    with app_conn.transaction():
        app_conn.execute(
            """
            INSERT INTO finintel.workflow_runs(
                id, workflow_key, workflow_version, scope_key, run_key, state
            )
            VALUES (%s, 'test', '1', %s, %s, 'RUNNING')
            """,
            (workflow_run_id, str(uuid.uuid4()), f"run-{uuid.uuid4()}"),
        )
        for task_id in (task_a, task_b, task_c):
            app_conn.execute(
                """
                INSERT INTO finintel.tasks(
                    id, kind, state, idempotency_key, workflow_run_id
                )
                VALUES (%s, 'test', 'PENDING', %s, %s)
                """,
                (task_id, f"dag-{uuid.uuid4()}", workflow_run_id),
            )
        app_conn.execute(
            """
            INSERT INTO finintel.task_dependencies(task_id, depends_on_id, join_policy)
            VALUES (%s, %s, 'success'), (%s, %s, 'terminal_available')
            """,
            (task_a, task_b, task_b, task_c),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.workflow_barriers(
                id, workflow_run_id, barrier_key, sealed
            )
            VALUES (%s, %s, 'fanin', true)
            """,
            (barrier_id, workflow_run_id),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.workflow_barrier_members(
                barrier_id, workflow_run_id, task_id, position
            )
            VALUES (%s, %s, %s, 0)
            """,
            (barrier_id, workflow_run_id, task_a),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.workflow_runs(
                id, workflow_key, workflow_version, scope_key, run_key, state
            )
            VALUES (%s, 'other', '1', %s, %s, 'RUNNING')
            """,
            (other_run_id, str(uuid.uuid4()), f"run-{uuid.uuid4()}"),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.tasks(
                id, kind, state, idempotency_key, workflow_run_id
            )
            VALUES (%s, 'test', 'PENDING', %s, %s)
            """,
            (other_task_id, f"other-{uuid.uuid4()}", other_run_id),
        )

    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.task_dependencies(task_id, depends_on_id)
            VALUES (%s, %s)
            """,
            (task_c, task_a),
        )
        == "23514"
    )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.workflow_barriers(
                workflow_run_id, barrier_key, sealed, released_at
            )
            VALUES (%s, %s, false, now())
            """,
            (workflow_run_id, f"bad-{uuid.uuid4()}"),
        )
        == "23514"
    )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.workflow_barrier_members(
                barrier_id, workflow_run_id, task_id, position
            )
            VALUES (%s, %s, %s, 1)
            """,
            (barrier_id, workflow_run_id, uuid.uuid4()),
        )
        == "23503"
    )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.workflow_barrier_members(
                barrier_id, workflow_run_id, task_id, position
            )
            VALUES (%s, %s, %s, 1)
            """,
            (barrier_id, workflow_run_id, other_task_id),
        )
        == "23503"
    )


def test_full_text_generated_column_and_vector_dimensions(
    app_conn: psycopg.Connection[Any],
) -> None:
    with app_conn.transaction():
        creator_id = create_creator(app_conn, f"vector-{uuid.uuid4()}")
        content_id = create_content(app_conn, creator_id)
        document_id = uuid.uuid4()
        version_id = uuid.uuid4()
        chunk_id = uuid.uuid4()
        model_id = uuid.uuid4()
        app_conn.execute(
            """
            INSERT INTO finintel.documents(id, content_id, kind)
            VALUES (%s, %s, 'report')
            """,
            (document_id, content_id),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.document_versions(
                id, document_id, revision, origin, body, schema_version, input_hash
            )
            VALUES (%s, %s, 1, 'source', '科创板 588000', '1', %s)
            """,
            (version_id, document_id, f"hash-{uuid.uuid4()}"),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.search_chunks(
                id, version_id, chunk_no, body, segmented_text, index_revision
            )
            VALUES (%s, %s, 0, '科创板 588000', '科创板 588000', '1')
            """,
            (chunk_id, version_id),
        )
        app_conn.execute(
            """
            INSERT INTO finintel.embedding_models(id, model_key, dimensions)
            VALUES (%s, %s, 3)
            """,
            (model_id, f"model-{uuid.uuid4()}"),
        )
        vector = app_conn.execute(
            "SELECT search_vector IS NOT NULL FROM finintel.search_chunks WHERE id = %s",
            (chunk_id,),
        ).fetchone()
        assert vector == (True,)

    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.chunk_embeddings(
                chunk_id, model_id, dimensions, embedding
            )
            VALUES (%s, %s, 3, '[1,2]'::vector)
            """,
            (chunk_id, model_id),
        )
        == "23514"
    )
    with app_conn.transaction():
        dimensions = app_conn.execute(
            """
            INSERT INTO finintel.chunk_embeddings(
                chunk_id, model_id, dimensions, embedding
            )
            VALUES (%s, %s, 3, '[1,2,3]'::vector)
            RETURNING vector_dims(embedding)
            """,
            (chunk_id, model_id),
        ).fetchone()
        assert dimensions == (3,)


async def _budget_world(*, limit: Decimal) -> tuple[uuid.UUID, uuid.UUID]:
    database = Database(DatabaseSettings(dsn=_dsn("async")))
    try:
        now = datetime.now(UTC)
        day_id = uuid.uuid4()
        month_id = uuid.uuid4()
        async with UnitOfWork(database.session_factory) as uow:
            uow.session.add_all(
                [
                    BudgetPeriod(
                        id=day_id,
                        kind="day",
                        period_start=now,
                        period_end=now + timedelta(days=1),
                        currency="CNY",
                        limit_amount=limit,
                    ),
                    BudgetPeriod(
                        id=month_id,
                        kind="month",
                        period_start=now,
                        period_end=now + timedelta(days=30),
                        currency="CNY",
                        limit_amount=limit,
                    ),
                ]
            )
            await uow.commit()
        return day_id, month_id
    finally:
        await database.dispose()


def test_budget_reservation_is_atomic_and_unknown_is_not_released() -> None:
    asyncio.run(_check_budget_reservation())


async def _check_budget_reservation() -> None:
    day_id, month_id = await _budget_world(limit=Decimal("3"))
    database = Database(DatabaseSettings(dsn=_dsn("async")))

    async def reserve_once() -> uuid.UUID | None:
        async with UnitOfWork(database.session_factory) as uow:
            reservation = await reserve_budget(
                uow.session,
                request_key=f"budget-{uuid.uuid4()}",
                day_budget_id=day_id,
                month_budget_id=month_id,
                amount=Decimal("1"),
                currency="CNY",
            )
            await uow.commit()
            return None if reservation is None else reservation.id

    try:
        results = await asyncio.gather(*(reserve_once() for _ in range(20)))
        admitted = [result for result in results if result is not None]
        assert len(admitted) == 3

        async with UnitOfWork(database.session_factory) as uow:
            budgets = (
                (
                    await uow.session.execute(
                        text(
                            "SELECT reserved_amount FROM finintel.budget_periods "
                            "WHERE id IN (:day_id, :month_id)"
                        ),
                        {"day_id": day_id, "month_id": month_id},
                    )
                )
                .scalars()
                .all()
            )
            assert budgets == [Decimal("3.00000000"), Decimal("3.00000000")]

        async with UnitOfWork(database.session_factory) as uow:
            await uow.session.execute(
                text(
                    """
                    UPDATE finintel.usage_reservations
                    SET state = 'unknown', expires_at = now() - interval '1 day'
                    WHERE id = :reservation_id
                    """
                ),
                {"reservation_id": admitted[0]},
            )
            await uow.commit()

        async def attempt_unknown_release() -> None:
            async with UnitOfWork(database.session_factory) as uow:
                await release_unsubmitted_reservation(uow.session, admitted[0])
                await uow.commit()

        with pytest.raises(ValueError, match="only an unsubmitted"):
            await attempt_unknown_release()

        async with UnitOfWork(database.session_factory) as uow:
            state = await uow.session.scalar(
                text("SELECT state FROM finintel.usage_reservations WHERE id = :id"),
                {"id": admitted[0]},
            )
            assert state == "unknown"
            await uow.rollback()
    finally:
        await database.dispose()


def test_task_outbox_atomicity_and_sse_rollback_order() -> None:
    asyncio.run(_check_task_outbox_atomicity())


async def _check_task_outbox_atomicity() -> None:
    database = Database(DatabaseSettings(dsn=_dsn("async")))
    task_id = uuid.uuid4()
    rollback_task_id = uuid.uuid4()
    try:
        async with UnitOfWork(database.session_factory) as uow:
            task = Task(
                id=task_id,
                kind="test.outbox",
                state="QUEUED",
                idempotency_key=f"outbox-{uuid.uuid4()}",
                dispatch_generation=0,
            )
            await task_and_outbox(
                uow.session,
                task=task,
                topic="task.dispatch",
                outbox_payload={"task_id": str(task_id)},
            )
            await uow.commit()

        async def insert_task_then_rollback() -> None:
            async with UnitOfWork(database.session_factory) as uow:
                task = Task(
                    id=rollback_task_id,
                    kind="test.outbox.rollback",
                    state="QUEUED",
                    idempotency_key=f"outbox-rollback-{uuid.uuid4()}",
                    dispatch_generation=0,
                )
                await task_and_outbox(
                    uow.session,
                    task=task,
                    topic="task.dispatch",
                    outbox_payload={"task_id": str(rollback_task_id)},
                )
                raise RuntimeError("rollback task and outbox")

        with pytest.raises(RuntimeError, match="rollback task and outbox"):
            await insert_task_then_rollback()

        async with UnitOfWork(database.session_factory) as early_transaction:
            async with UnitOfWork(database.session_factory) as first_commit:
                first = await append_domain_event(
                    first_commit.session,
                    topic="task.first_commit",
                    object_id=task_id,
                    payload={},
                )
                await first_commit.commit()
            second = await append_domain_event(
                early_transaction.session,
                topic="task.later_commit",
                object_id=task_id,
                payload={},
            )
            await early_transaction.commit()
        assert second.event_id == first.event_id + 1

        async def append_then_rollback() -> None:
            async with UnitOfWork(database.session_factory) as uow:
                await append_domain_event(
                    uow.session,
                    topic="task.rollback",
                    object_id=task_id,
                    payload={},
                )
                raise RuntimeError("force rollback")

        with pytest.raises(RuntimeError, match="force rollback"):
            await append_then_rollback()

        async with UnitOfWork(database.session_factory) as uow:
            count = await uow.session.scalar(
                text("SELECT count(*) FROM finintel.outbox WHERE payload->>'task_id' = :task_id"),
                {"task_id": str(task_id)},
            )
            rolled_back = await uow.session.scalar(
                text("SELECT count(*) FROM finintel.domain_events WHERE topic = 'task.rollback'")
            )
            rolled_back_task = await uow.session.scalar(
                text("SELECT count(*) FROM finintel.tasks WHERE id = :id"),
                {"id": rollback_task_id},
            )
            rolled_back_outbox = await uow.session.scalar(
                text("SELECT count(*) FROM finintel.outbox WHERE payload->>'task_id' = :task_id"),
                {"task_id": str(rollback_task_id)},
            )
            assert count == 1
            assert rolled_back == 0
            assert rolled_back_task == 0
            assert rolled_back_outbox == 0
            await uow.rollback()
    finally:
        await database.dispose()


def test_barrier_success_terminal_and_finally_semantics() -> None:
    asyncio.run(_check_barrier_semantics())


async def _check_barrier_semantics() -> None:
    database = Database(DatabaseSettings(dsn=_dsn("async")))
    workflow_run_id = uuid.uuid4()
    barrier_id = uuid.uuid4()
    child_id = uuid.uuid4()
    try:
        async with UnitOfWork(database.session_factory) as uow:
            await uow.session.execute(
                text(
                    """
                    INSERT INTO finintel.workflow_runs(
                        id, workflow_key, workflow_version, scope_key, run_key, state
                    )
                    VALUES (:id, 'barrier', '1', :scope, :run, 'RUNNING')
                    """
                ),
                {
                    "id": workflow_run_id,
                    "scope": str(uuid.uuid4()),
                    "run": f"barrier-{uuid.uuid4()}",
                },
            )
            await uow.session.execute(
                text(
                    """
                    INSERT INTO finintel.tasks(
                        id, kind, state, idempotency_key, workflow_run_id
                    )
                    VALUES (:id, 'child', 'PARTIAL_SUCCESS', :key, :run)
                    """
                ),
                {
                    "id": child_id,
                    "key": f"barrier-{uuid.uuid4()}",
                    "run": workflow_run_id,
                },
            )
            await uow.session.execute(
                text(
                    """
                    INSERT INTO finintel.workflow_barriers(
                        id, workflow_run_id, barrier_key, sealed
                    )
                    VALUES (:id, :run, 'fanin', true)
                    """
                ),
                {"id": barrier_id, "run": workflow_run_id},
            )
            await uow.session.execute(
                text(
                    """
                    INSERT INTO finintel.workflow_barrier_members(
                        barrier_id, workflow_run_id, task_id, position
                    )
                    VALUES (:barrier, :run, :task, 0)
                    """
                ),
                {"barrier": barrier_id, "run": workflow_run_id, "task": child_id},
            )
            await uow.commit()

        async with UnitOfWork(database.session_factory) as uow:
            success = await barrier_can_release(uow.session, barrier_id, join_policy="success")
            terminal = await barrier_can_release(
                uow.session, barrier_id, join_policy="terminal_available"
            )
            finally_result = await barrier_can_release(
                uow.session, barrier_id, join_policy="finally"
            )
            await uow.rollback()
        assert success[0] is False
        assert terminal[0] is True
        assert finally_result[0] is True
    finally:
        await database.dispose()


def test_runtime_role_permissions_and_secret_column_boundary() -> None:
    app = _dsn("app")
    with psycopg.connect(app, autocommit=True) as connection:
        expect_sqlstate(connection, "CREATE TABLE finintel.app_ddl(id integer)")
        expect_sqlstate(connection, "CREATE EXTENSION hstore")
        expect_sqlstate(connection, "CREATE ROLE app_forbidden_role")
        expect_sqlstate(
            connection,
            "SELECT ciphertext FROM finintel.platform_credentials LIMIT 1",
        )
        expects = connection.execute(
            "SELECT id, platform, key_id, state FROM finintel.platform_credentials LIMIT 1"
        ).fetchall()
        assert expects == []

    with psycopg.connect(_dsn("backup"), autocommit=True) as backup:
        assert backup.execute("SELECT count(*) FROM finintel.tasks").fetchone() is not None
        expect_sqlstate(
            backup,
            """
            INSERT INTO finintel.tasks(kind, state, idempotency_key)
            VALUES ('backup.forbidden', 'PENDING', %s)
            """,
            (f"backup-{uuid.uuid4()}",),
        )


def test_sql_injection_payload_is_stored_and_queried_as_literal(
    app_conn: psycopg.Connection[Any],
) -> None:
    task_id = uuid.uuid4()
    payload = "injection-' OR 1=1; DROP TABLE finintel.tasks; --"

    with app_conn.transaction():
        app_conn.execute(
            """
            INSERT INTO finintel.tasks(id, kind, state, idempotency_key)
            VALUES (%s, 'security.injection', 'PENDING', %s)
            """,
            (task_id, payload),
        )

    row = app_conn.execute(
        """
        SELECT id, idempotency_key
        FROM finintel.tasks
        WHERE idempotency_key = %s
        """,
        (payload,),
    ).fetchone()
    assert row == (task_id, payload)
    assert app_conn.execute(
        "SELECT count(*) FROM finintel.tasks WHERE id = %s",
        (task_id,),
    ).fetchone() == (1,)


def test_queue_schema_and_extension_inventory() -> None:
    with psycopg.connect(_dsn("app")) as connection:
        queue_tables = connection.execute(
            """
            SELECT count(*)
            FROM pg_class AS c
            JOIN pg_namespace AS n ON n.oid = c.relnamespace
            WHERE n.nspname = 'procrastinate' AND c.relkind = 'r'
            """
        ).fetchone()
        extensions = connection.execute(
            """
            SELECT extname, extversion
            FROM pg_extension
            WHERE extname IN ('vector', 'pg_trgm')
            ORDER BY extname
            """
        ).fetchall()
    assert queue_tables is not None
    assert queue_tables[0] >= 4
    assert extensions == [("pg_trgm", "1.6"), ("vector", "1.0.0")]


def test_local_session_digest_constraints_and_login_throttle(
    app_conn: psycopg.Connection[Any],
) -> None:
    token_hash = uuid.uuid4().bytes * 2
    session_id = uuid.uuid4()
    now = datetime.now(UTC)
    with app_conn.transaction():
        app_conn.execute(
            """
            INSERT INTO finintel.local_sessions(
                id, token_key_id, token_hash, csrf_hash,
                authenticated, password_authenticated,
                last_seen_at, idle_expires_at, absolute_expires_at
            )
            VALUES (%s, 'v1', %s, %s, true, false, %s, %s, %s)
            """,
            (
                session_id,
                token_hash,
                b"csrf-digest",
                now,
                now + timedelta(minutes=30),
                now + timedelta(hours=12),
            ),
        )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.local_sessions(
                token_key_id, token_hash, csrf_hash,
                last_seen_at, idle_expires_at, absolute_expires_at
            )
            VALUES ('v1', %s, %s, %s, %s, %s)
            """,
            (
                token_hash,
                b"other",
                now,
                now + timedelta(minutes=30),
                now + timedelta(hours=12),
            ),
        )
        == "23505"
    )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.local_sessions(
                token_key_id, token_hash, csrf_hash,
                last_seen_at, idle_expires_at, absolute_expires_at
            )
            VALUES ('v1', %s, %s, %s, %s, %s)
            """,
            (
                uuid.uuid4().bytes * 2,
                b"other",
                now,
                now + timedelta(hours=13),
                now + timedelta(hours=12),
            ),
        )
        == "23514"
    )
    with app_conn.transaction():
        app_conn.execute(
            """
            INSERT INTO finintel.login_throttle(
                scope, failure_count, window_started_at, blocked_until, updated_at
            )
            VALUES ('local', 5, %s, %s, %s)
            ON CONFLICT (scope) DO UPDATE SET failure_count=EXCLUDED.failure_count
            """,
            (now, now + timedelta(minutes=5), now),
        )
    assert (
        expect_sqlstate(
            app_conn,
            """
            INSERT INTO finintel.login_throttle(scope, failure_count)
            VALUES ('remote', 0)
            """,
        )
        == "23514"
    )
