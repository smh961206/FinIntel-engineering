from __future__ import annotations

import os
import subprocess
import uuid

import psycopg
import pytest
from conftest import connect, fetch_all, fetch_one
from psycopg.types.json import Jsonb


def _expect_sqlstate(
    conn,
    sql: str,
    params: tuple = (),
    *,
    sqlstate: str,
) -> str:
    with pytest.raises(psycopg.Error) as exc_info:
        with conn.transaction():
            conn.execute(sql, params)
    assert exc_info.value.sqlstate == sqlstate
    return exc_info.value.sqlstate


def test_pg17_extension_and_schema_inventory() -> None:
    versions = fetch_all(
        """
        SELECT current_setting('server_version_num')::int AS server_version_num,
               current_setting('server_version') AS server_version
        """,
        role="owner",
    )
    assert versions[0]["server_version_num"] >= 170000
    assert versions[0]["server_version"].startswith("17.")

    extensions = {
        row["extname"]: row["extversion"]
        for row in fetch_all(
            """
            SELECT extname, extversion
            FROM pg_extension
            WHERE extname IN ('vector', 'pg_trgm')
            """,
            role="owner",
        )
    }
    assert set(extensions) == {"vector", "pg_trgm"}

    counts = {
        row["nspname"]: row["table_count"]
        for row in fetch_all(
            """
            SELECT n.nspname, COUNT(*)::int AS table_count
            FROM pg_class c
            JOIN pg_namespace n ON n.oid = c.relnamespace
            WHERE c.relkind = 'r'
              AND n.nspname IN ('finintel', 'procrastinate', 'poc02_probe')
            GROUP BY n.nspname
            """
        )
    }
    assert counts == {
        "finintel": 78,
        "poc02_probe": 1,
        "procrastinate": 4,
    }

    runtime_columns = {
        row["column_name"]
        for row in fetch_all(
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'finintel' AND table_name = 'tasks'
            """
        )
    }
    assert {
        "dispatch_generation",
        "control",
        "revision",
        "result_manifest",
        "workflow_run_id",
        "deadline_at",
    } <= runtime_columns

    queue_objects = fetch_one(
        """
        SELECT
            to_regclass('procrastinate.procrastinate_jobs') IS NOT NULL AS jobs,
            to_regclass('procrastinate.procrastinate_workers') IS NOT NULL AS workers,
            to_regclass('procrastinate.procrastinate_events') IS NOT NULL AS events,
            to_regclass('procrastinate.procrastinate_periodic_defers')
                IS NOT NULL AS periodic
        """
    )
    assert all(queue_objects.values())


def test_constraints_versions_and_partial_indexes() -> None:
    creator_a = uuid.uuid4()
    creator_b = uuid.uuid4()
    account_a = uuid.uuid4()
    account_b = uuid.uuid4()
    content_a = uuid.uuid4()
    external_uid = f"poc02-{uuid.uuid4()}"
    external_id = f"poc02-pub-{uuid.uuid4()}"

    with connect() as conn:
        with conn.transaction():
            conn.execute(
                "INSERT INTO finintel.creators(id, name) VALUES (%s, 'A'), (%s, 'B')",
                (creator_a, creator_b),
            )
            conn.execute(
                """
                INSERT INTO finintel.platform_accounts(
                    id, creator_id, platform, external_uid, live_enabled
                )
                VALUES (%s, %s, 'bilibili', %s, true)
                """,
                (account_a, creator_a, external_uid),
            )
            conn.execute(
                """
                INSERT INTO finintel.platform_accounts(
                    id, creator_id, platform, external_uid, live_enabled
                )
                VALUES (%s, %s, 'bilibili', %s, true)
                """,
                (account_b, creator_b, f"poc02-{uuid.uuid4()}"),
            )
            conn.execute(
                """
                INSERT INTO finintel.contents(id, creator_id, kind, title, state)
                VALUES (%s, %s, 'video', 'constraint target', 'ready')
                """,
                (content_a, creator_a),
            )

        _expect_sqlstate(
            conn,
            """
            INSERT INTO finintel.platform_accounts(
                creator_id, platform, external_uid, live_enabled
            )
            VALUES (%s, 'douyin', %s, true)
            """,
            (creator_a, f"poc02-{uuid.uuid4()}"),
            sqlstate="23505",
        )
        _expect_sqlstate(
            conn,
            """
            INSERT INTO finintel.platform_accounts(
                creator_id, platform, external_uid
            )
            VALUES (%s, 'bilibili', %s)
            """,
            (creator_b, external_uid),
            sqlstate="23505",
        )
        _expect_sqlstate(
            conn,
            """
            INSERT INTO finintel.publications(
                creator_id, content_id, account_id, platform,
                external_id, canonical_url
            )
            VALUES (%s, %s, %s, 'bilibili', %s, 'https://invalid.example')
            """,
            (creator_a, content_a, account_b, external_id),
            sqlstate="23503",
        )
        _expect_sqlstate(
            conn,
            "UPDATE finintel.contents SET merged_into_id = id WHERE id = %s",
            (content_a,),
            sqlstate="23514",
        )

        document_a = uuid.uuid4()
        document_b = uuid.uuid4()
        version_a1 = uuid.uuid4()
        version_a2 = uuid.uuid4()
        version_b1 = uuid.uuid4()
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO finintel.documents(id, content_id, kind)
                VALUES (%s, %s, 'report'), (%s, %s, 'report')
                """,
                (document_a, content_a, document_b, content_a),
            )
            conn.execute(
                """
                INSERT INTO finintel.document_versions(
                    id, document_id, revision, origin, body,
                    schema_version, input_hash
                )
                VALUES
                    (%s, %s, 1, 'system', 'a1', 'v1', 'hash-a1'),
                    (%s, %s, 1, 'system', 'b1', 'v1', 'hash-b1')
                """,
                (version_a1, document_a, version_b1, document_b),
            )
            conn.execute(
                """
                INSERT INTO finintel.document_versions(
                    id, document_id, revision, parent_version_id, origin, body,
                    schema_version, input_hash
                )
                VALUES (%s, %s, 2, %s, 'human', 'a2', 'v1', 'hash-a2')
                """,
                (version_a2, document_a, version_a1),
            )
            conn.execute(
                "UPDATE finintel.documents SET current_version_id = %s WHERE id = %s",
                (version_a2, document_a),
            )
        _expect_sqlstate(
            conn,
            "UPDATE finintel.documents SET current_version_id = %s WHERE id = %s",
            (version_a1, document_b),
            sqlstate="23503",
        )
        _expect_sqlstate(
            conn,
            """
            INSERT INTO finintel.document_versions(
                document_id, revision, parent_version_id, origin, body,
                schema_version, input_hash
            )
            VALUES (%s, 3, %s, 'human', 'bad-parent', 'v1', 'hash-bad')
            """,
            (document_a, version_b1),
            sqlstate="23503",
        )

        credential_a = uuid.uuid4()
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO finintel.platform_credentials(
                    id, platform, ciphertext, key_id, state
                )
                VALUES (%s, 'bilibili', %s, 'poc-key', 'active')
                """,
                (credential_a, b"ciphertext"),
            )
        _expect_sqlstate(
            conn,
            """
            INSERT INTO finintel.platform_credentials(
                platform, ciphertext, key_id, state
            )
            VALUES ('bilibili', %s, 'poc-key', 'active')
            """,
            (b"ciphertext-2",),
            sqlstate="23505",
        )

        ready_sha = "a" * 64
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO finintel.media_blobs(
                    sha256, relative_path, size_bytes, mime_type, state, sealed_at
                )
                VALUES (%s, %s, 1, 'video/x-matroska', 'ready', now())
                """,
                (ready_sha, f"poc02/{uuid.uuid4()}"),
            )
        _expect_sqlstate(
            conn,
            """
            INSERT INTO finintel.media_blobs(
                sha256, relative_path, size_bytes, mime_type, state, sealed_at
            )
            VALUES (%s, %s, 1, 'video/x-matroska', 'ready', now())
            """,
            (ready_sha, f"poc02/{uuid.uuid4()}"),
            sqlstate="23505",
        )


def test_alembic_baseline_matches_reference_schema() -> None:
    alembic_version = fetch_one(
        "SELECT version_num FROM finintel.alembic_version",
        role="alembic",
    )["version_num"]
    assert alembic_version == "poc02_0001"

    alembic_tables = fetch_one(
        """
        SELECT COUNT(*)::int AS n
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE c.relkind = 'r' AND n.nspname = 'finintel'
        """,
        role="alembic",
    )["n"]
    # Reference schema has 78 tables; Alembic adds its version table.
    assert alembic_tables == 79

    runtime_column = fetch_one(
        """
        SELECT COUNT(*)::int AS n
        FROM information_schema.columns
        WHERE table_schema = 'finintel'
          AND table_name = 'tasks'
          AND column_name = 'dispatch_generation'
        """,
        role="alembic",
    )["n"]
    assert runtime_column == 1


def test_migration_runtime_and_backup_role_permissions() -> None:
    role_attributes = fetch_one(
        """
        SELECT rolsuper, rolcreaterole, rolcreatedb
        FROM pg_roles
        WHERE rolname = 'finintel_owner'
        """,
        role="owner",
    )
    assert role_attributes == {
        "rolsuper": False,
        "rolcreaterole": False,
        "rolcreatedb": False,
    }

    marker = f"permission-{uuid.uuid4()}"
    with connect() as conn:
        with conn.transaction():
            conn.execute(
                """
                INSERT INTO finintel.tasks(kind, state, idempotency_key, input_manifest)
                VALUES ('permission.probe', 'PENDING', %s, %s)
                """,
                (marker, Jsonb({})),
            )
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM finintel.tasks WHERE idempotency_key = %s",
                (marker,),
            ).fetchone()["n"]
            == 1
        )

        _expect_sqlstate(
            conn,
            "CREATE TABLE finintel.forbidden_app_ddl(id integer)",
            sqlstate="42501",
        )
        _expect_sqlstate(
            conn,
            "CREATE EXTENSION hstore",
            sqlstate="42501",
        )
        _expect_sqlstate(conn, "CREATE ROLE forbidden_app_role", sqlstate="42501")

    with connect("backup") as conn:
        assert (
            conn.execute(
                "SELECT COUNT(*) AS n FROM finintel.tasks WHERE idempotency_key = %s",
                (marker,),
            ).fetchone()["n"]
            == 1
        )
        _expect_sqlstate(
            conn,
            """
            INSERT INTO finintel.tasks(kind, state, idempotency_key)
            VALUES ('forbidden.backup', 'PENDING', %s)
            """,
            (f"backup-{uuid.uuid4()}",),
            sqlstate="42501",
        )
        _expect_sqlstate(
            conn,
            "UPDATE finintel.tasks SET priority = 999 WHERE idempotency_key = %s",
            (marker,),
            sqlstate="42501",
        )

    dump = subprocess.run(
        [
            "pg_dump",
            "--schema-only",
            "--no-owner",
            "--no-privileges",
            "--schema=finintel",
            os.environ["POC02_BACKUP_DSN"],
        ],
        capture_output=True,
        timeout=60,
        check=False,
    )
    assert dump.returncode == 0, dump.stderr.decode()
    assert b"CREATE TABLE finintel.tasks" in dump.stdout


def test_known_runtime_ddl_gaps_are_detected() -> None:
    with connect() as conn:
        with conn.transaction(force_rollback=True):
            task_without_lease = uuid.uuid4()
            conn.execute(
                """
                INSERT INTO finintel.tasks(id, kind, state, idempotency_key)
                VALUES (%s, 'ddl-gap.lease', 'RUNNING', %s)
                """,
                (task_without_lease, f"ddl-gap-{uuid.uuid4()}"),
            )
            conn.execute(
                """
                INSERT INTO finintel.task_attempts(
                    task_id, attempt_no, fence, state,
                    heartbeat_at, lease_expires_at
                )
                VALUES (%s, 1, 1, 'RUNNING', NULL, NULL)
                """,
                (task_without_lease,),
            )

            invalid_state_task = uuid.uuid4()
            conn.execute(
                """
                INSERT INTO finintel.tasks(id, kind, state, idempotency_key)
                VALUES (%s, 'ddl-gap.state', 'PENDING', %s)
                """,
                (invalid_state_task, f"ddl-gap-{uuid.uuid4()}"),
            )
            conn.execute(
                """
                INSERT INTO finintel.task_attempts(
                    task_id, attempt_no, fence, state
                )
                VALUES (%s, 1, 1, 'NOT_A_RUNTIME_STATE')
                """,
                (invalid_state_task,),
            )

            workflow_run = conn.execute(
                """
                INSERT INTO finintel.workflow_runs(
                    workflow_key, workflow_version, scope_key, run_key, state
                )
                VALUES ('ddl-gap.workflow', '1', %s, %s, 'RUNNING')
                RETURNING id
                """,
                (str(uuid.uuid4()), f"ddl-gap-{uuid.uuid4()}"),
            ).fetchone()["id"]
            conn.execute(
                """
                INSERT INTO finintel.workflow_barriers(
                    workflow_run_id, barrier_key, sealed,
                    expected_task_ids, released_at
                )
                VALUES (%s, 'invalid', false, %s, clock_timestamp())
                """,
                (workflow_run, [uuid.uuid4(), uuid.uuid4()]),
            )

            gap = conn.execute(
                """
                SELECT
                    (SELECT COUNT(*) FROM finintel.task_attempts
                     WHERE task_id = %s AND state = 'RUNNING'
                       AND lease_expires_at IS NULL) AS active_without_lease,
                    (SELECT COUNT(*) FROM finintel.task_attempts
                     WHERE task_id = %s AND state = 'NOT_A_RUNTIME_STATE')
                        AS invalid_state_rows,
                    (SELECT COUNT(*) FROM finintel.workflow_barriers
                     WHERE workflow_run_id = %s AND released_at IS NOT NULL
                       AND sealed = false) AS released_unsealed,
                    (SELECT COUNT(*)
                     FROM finintel.workflow_barriers
                     WHERE workflow_run_id = %s
                       AND NOT EXISTS (
                           SELECT 1 FROM finintel.tasks
                           WHERE tasks.id = ANY(workflow_barriers.expected_task_ids)
                       )) AS barrier_with_missing_tasks
                """,
                (
                    task_without_lease,
                    invalid_state_task,
                    workflow_run,
                    workflow_run,
                ),
            ).fetchone()
            assert gap == {
                "active_without_lease": 1,
                "invalid_state_rows": 1,
                "released_unsealed": 1,
                "barrier_with_missing_tasks": 1,
            }
            print(
                "DDL_GAP active_attempt_without_lease=accepted "
                "invalid_attempt_state=accepted "
                "released_unsealed_barrier=accepted "
                "barrier_missing_task_ids=accepted"
            )
