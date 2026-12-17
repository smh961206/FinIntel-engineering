#!/bin/bash
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
backend_dir="$repo_root/backend"
compose_file="$repo_root/deploy/db/m004-test-compose.yaml"
evidence_dir="$repo_root/docs/development/M0-04/evidence"
port=${FININTEL_M004_PORT:-55434}
run_id=$(date +%Y%m%d%H%M%S)
project=${FININTEL_M004_PROJECT:-finintel-m004-${run_id}}
docker_bin=${FININTEL_DOCKER:-docker}
psql_bin=${FININTEL_PSQL:-psql}
python_bin="$backend_dir/.venv/bin/python"
alembic_bin="$backend_dir/.venv/bin/alembic"
write_evidence_manifest=0

mkdir -p "$evidence_dir"
export PYTHONPATH="$backend_dir/src${PYTHONPATH:+:$PYTHONPATH}"
exec > >(tee "$evidence_dir/runtime-integration.txt") 2>&1

compose() {
  "$docker_bin" compose --project-name "$project" --file "$compose_file" "$@"
}

cleanup() {
  if [ "${FININTEL_M004_KEEP:-0}" = "1" ]; then
    echo "FININTEL_M004_KEEP=1: leaving disposable database on port $port"
  else
    compose down
    if [ "$write_evidence_manifest" = "1" ]; then
      manifest_tmp="$evidence_dir/MANIFEST.sha256.tmp"
      (
        cd "$evidence_dir"
        find . -maxdepth 1 -type f \
          ! -name 'MANIFEST.sha256' \
          ! -name 'MANIFEST.sha256.tmp' \
          -print |
          LC_ALL=C sort |
          xargs shasum -a 256
      ) >"$manifest_tmp"
      mv "$manifest_tmp" "$evidence_dir/MANIFEST.sha256"
    fi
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
compose up --detach --wait

"$psql_bin" "$admin_dsn" -v ON_ERROR_STOP=1 \
  -c "CREATE ROLE finintel_owner LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "CREATE ROLE finintel_app LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "CREATE ROLE finintel_backup LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
  -c "CREATE ROLE finintel_collector LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT" \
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
  --expected-revision m101_0001 \
  --expected-business-tables 82

export M004_APP_ASYNC_DSN="$app_url"
export M004_APP_SYNC_DSN="$app_dsn"
export M002_APP_DSN="$app_dsn"
export M002_BACKUP_DSN="$backup_dsn"
export M002_ASYNC_DSN="$app_url"
export FININTEL_DATABASE_URL="$app_url"
export FININTEL_CONFIG_ROOT="$repo_root"
export M004_EVIDENCE_DIR="$evidence_dir"

test_target=${FININTEL_M004_TARGET:-}
if [ -n "$test_target" ]; then
  PYTHONPYCACHEPREFIX=/tmp/finintel-m004-pyc \
    "$python_bin" -m pytest -q -p no:cacheprovider $test_target
  echo "PASS: targeted M0-04 test: $test_target"
  exit 0
fi

PYTHONPYCACHEPREFIX=/tmp/finintel-m004-pyc \
  "$python_bin" -m pytest -q -p no:cacheprovider tests \
  --ignore tests/test_config.py \
  --ignore tests/test_secrets.py \
  --ignore tests/test_session_api.py \
  -k "not test_local_session_digest_constraints_and_login_throttle and not test_application_disables_public_docs_and_exposes_health_session_routes"

write_evidence_manifest=1
echo "PASS: M0-04 real PostgreSQL 17, Procrastinate 3.12.0 and fault-injection suite"
