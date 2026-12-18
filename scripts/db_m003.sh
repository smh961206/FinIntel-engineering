#!/bin/bash
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
backend_dir="$repo_root/backend"
compose_file="$repo_root/deploy/db/m003-test-compose.yaml"
port=${FININTEL_M003_PORT:-55434}
docker_bin=${FININTEL_DOCKER:-docker}
psql_bin=${FININTEL_PSQL:-psql}
python_bin="$backend_dir/.venv/bin/python"
alembic_bin="$backend_dir/.venv/bin/alembic"
evidence_dir="$repo_root/docs/development/M0-03/evidence"

mkdir -p "$evidence_dir"
export PYTHONPATH="$backend_dir/src${PYTHONPATH:+:$PYTHONPATH}"
exec > >(tee "$evidence_dir/database-integration.txt") 2>&1

compose() {
  "$docker_bin" compose --file "$compose_file" "$@"
}

cleanup() {
  if [ "${FININTEL_M003_KEEP:-0}" = "1" ]; then
    echo "FININTEL_M003_KEEP=1: leaving disposable database running on port $port"
  else
    compose down
  fi
}
trap cleanup EXIT INT TERM

admin_dsn="host=127.0.0.1 port=$port dbname=m003_test user=postgres connect_timeout=5"
owner_dsn="host=127.0.0.1 port=$port dbname=m003_test user=finintel_owner connect_timeout=5"
app_dsn="host=127.0.0.1 port=$port dbname=m003_test user=finintel_app connect_timeout=5"
backup_dsn="host=127.0.0.1 port=$port dbname=m003_test user=finintel_backup connect_timeout=5"
owner_url="postgresql+psycopg://finintel_owner@127.0.0.1:$port/m003_test"
maintenance_url="postgresql://finintel_owner@127.0.0.1:$port/m003_test"

"$python_bin" -c 'import sys; assert sys.version_info[:2] == (3, 12), sys.version'
"$psql_bin" --version | grep -Eq 'psql \(PostgreSQL\) 17\.'

compose up --detach --wait

"$psql_bin" "$admin_dsn" -v ON_ERROR_STOP=1 \
  -c "CREATE ROLE finintel_owner LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "CREATE ROLE finintel_app LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "CREATE ROLE finintel_backup LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "CREATE ROLE finintel_collector LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "ALTER DATABASE m003_test OWNER TO finintel_owner" \
  -c "CREATE EXTENSION IF NOT EXISTS vector" \
  -c "CREATE EXTENSION IF NOT EXISTS pg_trgm"

cd "$backend_dir"

echo "STEP migrating to upgradeable runtime baseline m002_0007"
FININTEL_DATABASE_URL="$owner_url" "$alembic_bin" -c alembic.ini upgrade m002_0007

echo "STEP proving dirty-v0.7 upgrade rejection is atomic"
"$psql_bin" "$owner_dsn" -v ON_ERROR_STOP=1 <<'SQL'
WITH new_task AS (
    INSERT INTO finintel.tasks(kind, state, idempotency_key)
    VALUES ('m002.preflight', 'PENDING', 'm002-preflight-' || gen_random_uuid())
    RETURNING id
)
INSERT INTO finintel.task_attempts(task_id, attempt_no, fence, state)
SELECT id, 1, 1, 'NOT_A_RUNTIME_STATE' FROM new_task;
SQL

if FININTEL_DATABASE_URL="$owner_url" "$alembic_bin" -c alembic.ini upgrade head; then
  echo "FAIL: dirty m002_0007 database unexpectedly upgraded" >&2
  exit 1
else
  echo "PASS: dirty data blocked DDL remediation"
fi

"$psql_bin" "$owner_dsn" -v ON_ERROR_STOP=1 <<'SQL'
DELETE FROM finintel.task_attempts
WHERE state = 'NOT_A_RUNTIME_STATE';
DELETE FROM finintel.tasks
WHERE kind = 'm002.preflight';
SQL

echo "STEP seeding a valid V0.5 barrier for member backfill"
"$psql_bin" "$owner_dsn" -v ON_ERROR_STOP=1 <<'SQL'
WITH workflow AS (
    INSERT INTO finintel.workflow_runs(
        workflow_key, workflow_version, scope_key, run_key, state
    )
    VALUES (
        'm002.backfill', '1', gen_random_uuid()::text,
        'm002-backfill-' || gen_random_uuid(), 'RUNNING'
    )
    RETURNING id
),
child AS (
    INSERT INTO finintel.tasks(
        kind, state, idempotency_key, workflow_run_id
    )
    SELECT 'm002.backfill.child', 'PENDING',
           'm002-backfill-' || gen_random_uuid(), workflow.id
    FROM workflow
    RETURNING id, workflow_run_id
)
INSERT INTO finintel.workflow_barriers(
    workflow_run_id, barrier_key, sealed, expected_task_ids
)
SELECT workflow.id, 'm002-valid-backfill', true, ARRAY[child.id]
FROM workflow, child;
SQL

echo "STEP applying clean migration head"
FININTEL_DATABASE_URL="$owner_url" "$alembic_bin" -c alembic.ini upgrade head
FININTEL_DATABASE_URL="$owner_url" "$alembic_bin" -c alembic.ini upgrade head
FININTEL_DATABASE_URL="$owner_url" "$alembic_bin" -c alembic.ini check

backfilled_members=$(
  "$psql_bin" "$owner_dsn" -Atqc "
    SELECT count(*)
    FROM finintel.workflow_barrier_members AS member
    JOIN finintel.workflow_barriers AS barrier
      ON barrier.id = member.barrier_id
    WHERE barrier.barrier_key = 'm002-valid-backfill'
  "
)
test "$backfilled_members" = "1"
echo "PASS: V0.5 expected_task_ids backfilled to normalized member"

echo "STEP applying Procrastinate and role grants"
FININTEL_MAINTENANCE_DSN="$maintenance_url" \
  "$python_bin" -m finintel.db.maintenance apply-queue-schema
FININTEL_MAINTENANCE_DSN="$maintenance_url" \
  "$python_bin" -m finintel.db.maintenance grant-runtime
FININTEL_MAINTENANCE_DSN="$maintenance_url" \
  "$python_bin" -m finintel.db.maintenance verify \
  --expected-revision m101_0004 \
  --expected-business-tables 82

echo "STEP running real PostgreSQL 17 invariants"
M002_APP_DSN="postgresql://finintel_app@127.0.0.1:$port/m003_test" \
M002_BACKUP_DSN="postgresql://finintel_backup@127.0.0.1:$port/m003_test" \
M002_ASYNC_DSN="postgresql+psycopg://finintel_app@127.0.0.1:$port/m003_test" \
  "$python_bin" -m pytest -q tests/integration/test_postgres_invariants.py

FININTEL_MAINTENANCE_DSN="$maintenance_url" \
  "$python_bin" -m finintel.db.schema_report \
  --output "$evidence_dir/schema-inventory.json"

echo "PASS: M0-03 real PostgreSQL migration, role and invariant suite"
