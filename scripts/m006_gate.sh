#!/bin/bash
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
backend_dir="$repo_root/backend"
compose_file="$repo_root/deploy/db/m004-test-compose.yaml"
evidence_dir="$repo_root/docs/development/M0-06/evidence"
port=${FININTEL_M006_PORT:-55436}
docker_bin=${FININTEL_DOCKER:-docker}
psql_bin=${FININTEL_PSQL:-psql}
python_bin="$backend_dir/.venv/bin/python"
alembic_bin="$backend_dir/.venv/bin/alembic"

mkdir -p "$evidence_dir"
exec > >(tee "$evidence_dir/runtime-integration.txt") 2>&1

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

admin_dsn="host=127.0.0.1 port=$port dbname=m004_test user=postgres connect_timeout=5"
owner_dsn="host=127.0.0.1 port=$port dbname=m004_test user=finintel_owner connect_timeout=5"
owner_url="postgresql+psycopg://finintel_owner@127.0.0.1:$port/m004_test"
maintenance_url="postgresql://finintel_owner@127.0.0.1:$port/m004_test"
app_url="postgresql+psycopg://finintel_app@127.0.0.1:$port/m004_test"
app_dsn="postgresql://finintel_app@127.0.0.1:$port/m004_test"
backup_dsn="postgresql://finintel_backup@127.0.0.1:$port/m004_test"

"$python_bin" -c 'import sys; assert sys.version_info[:2] == (3, 12), sys.version'
"$psql_bin" --version | grep -Eq 'psql \(PostgreSQL\) 17\.'
FININTEL_M004_PORT="$port" compose up --detach --wait

"$psql_bin" "$admin_dsn" -v ON_ERROR_STOP=1 \
  -c "CREATE ROLE finintel_owner LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "CREATE ROLE finintel_app LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "CREATE ROLE finintel_backup LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "ALTER DATABASE m004_test OWNER TO finintel_owner" \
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
  --expected-revision m003_0001 \
  --expected-business-tables 82

export M002_APP_DSN="$app_dsn"
export M002_BACKUP_DSN="$backup_dsn"
export M002_ASYNC_DSN="$app_url"
export FININTEL_DATABASE_URL="$app_url"
export FININTEL_CONFIG_ROOT="$repo_root"

PYTHONPYCACHEPREFIX=/tmp/finintel-m006-pyc \
  "$python_bin" -m pytest -q -p no:cacheprovider \
  tests/test_ai_runtime.py \
  tests/integration/test_ai_runtime_integration.py \
  tests/integration/test_postgres_invariants.py

echo "PASS: M0-06 Fake Provider, prompt, validation and PostgreSQL budget gate"
