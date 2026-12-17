#!/bin/bash
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
backend_dir="$repo_root/backend"
compose_file="$repo_root/deploy/db/m003-test-compose.yaml"
evidence_dir="$repo_root/docs/development/M0-06/evidence"
port=${FININTEL_M006_PORT:-55436}
docker_bin=${FININTEL_DOCKER:-docker}
psql_bin=${FININTEL_PSQL:-psql}
python_bin="$backend_dir/.venv/bin/python"
alembic_bin="$backend_dir/.venv/bin/alembic"
export FININTEL_M003_PORT="$port"

mkdir -p "$evidence_dir"
exec > >(tee "$evidence_dir/ai-runtime-integration.txt") 2>&1

compose() {
  "$docker_bin" compose --file "$compose_file" "$@"
}

cleanup() {
  if [ "${FININTEL_M006_KEEP:-0}" = "1" ]; then
    echo "FININTEL_M006_KEEP=1: leaving disposable database on port $port"
  else
    compose down
  fi
}
trap cleanup EXIT INT TERM

admin_dsn="host=127.0.0.1 port=$port dbname=m003_test user=postgres connect_timeout=5"
owner_dsn="host=127.0.0.1 port=$port dbname=m003_test user=finintel_owner connect_timeout=5"
owner_url="postgresql+psycopg://finintel_owner@127.0.0.1:$port/m003_test"
maintenance_url="postgresql://finintel_owner@127.0.0.1:$port/m003_test"
app_url="postgresql+psycopg://finintel_app@127.0.0.1:$port/m003_test"
app_dsn="postgresql://finintel_app@127.0.0.1:$port/m003_test"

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
FININTEL_DATABASE_URL="$owner_url" "$alembic_bin" -c alembic.ini upgrade head
FININTEL_DATABASE_URL="$owner_url" "$alembic_bin" -c alembic.ini check

FININTEL_MAINTENANCE_DSN="$maintenance_url" \
  "$python_bin" -m finintel.db.maintenance apply-queue-schema
FININTEL_MAINTENANCE_DSN="$maintenance_url" \
  "$python_bin" -m finintel.db.maintenance grant-runtime
FININTEL_MAINTENANCE_DSN="$maintenance_url" \
  "$python_bin" -m finintel.db.maintenance verify \
  --expected-revision m101_0003 \
  --expected-business-tables 82

export M006_APP_ASYNC_DSN="$app_url"
export M006_APP_SYNC_DSN="$app_dsn"
export FININTEL_DATABASE_URL="$app_url"
export FININTEL_CONFIG_ROOT="$repo_root"

export M004_APP_ASYNC_DSN="$app_url"
export M004_APP_SYNC_DSN="$app_dsn"
export M004_EVIDENCE_DIR="$evidence_dir/worker-sigkill"
PYTHONPYCACHEPREFIX=/tmp/finintel-m006-pyc \
  "$python_bin" -m pytest -q -p no:cacheprovider \
  tests/integration/test_runtime_integration.py::test_worker_sigkill_lease_recovery_requeues_only_safe_work

PYTHONPYCACHEPREFIX=/tmp/finintel-m006-pyc \
  "$python_bin" -m pytest -q -p no:cacheprovider \
  tests/integration/test_ai_runtime_integration.py

echo "PASS: M0-06 real PostgreSQL 17, Procrastinate and AI runtime integration suite"
