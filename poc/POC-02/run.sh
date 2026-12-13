#!/bin/sh
set -eu

poc_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
repo_root=$(CDPATH= cd -- "$poc_dir/../.." && pwd)
python_bin=${POC02_PYTHON:-"$repo_root/.venv-poc-02/bin/python"}
alembic_bin=${POC02_ALEMBIC:-"$repo_root/.venv-poc-02/bin/alembic"}
psql_bin=${POC02_PSQL:-psql}
docker_bin=${POC02_DOCKER:-docker}
compose_file="$poc_dir/compose.yaml"

compose() {
  "$docker_bin" compose --file "$compose_file" "$@"
}

cleanup() {
  if [ "${POC02_KEEP:-0}" = "1" ]; then
    echo "POC02_KEEP=1: leaving disposable DB running"
  else
    compose down
  fi
}
trap cleanup EXIT INT TERM

admin_dsn="host=127.0.0.1 port=55432 dbname=poc02 user=postgres connect_timeout=5"
owner_dsn="host=127.0.0.1 port=55432 dbname=poc02 user=finintel_owner connect_timeout=5"
app_dsn="host=127.0.0.1 port=55432 dbname=poc02 user=finintel_app connect_timeout=5 options='-c search_path=procrastinate'"
backup_dsn="host=127.0.0.1 port=55432 dbname=poc02 user=finintel_backup connect_timeout=5"
alembic_dsn="host=127.0.0.1 port=55432 dbname=poc02_alembic user=finintel_owner connect_timeout=5"
migrate_queue_dsn="host=127.0.0.1 port=55432 dbname=poc02 user=finintel_owner connect_timeout=5 options='-c search_path=procrastinate'"

"$python_bin" -c 'import sys; assert sys.version_info[:2] == (3, 12), sys.version'

compose up --detach --wait

attempt=0
until "$psql_bin" "$admin_dsn" -Atqc "SELECT 1" >/dev/null 2>&1; do
  attempt=$((attempt + 1))
  if [ "$attempt" -ge 30 ]; then
    echo "PostgreSQL did not become ready" >&2
    exit 1
  fi
  sleep 1
done

"$psql_bin" "$admin_dsn" -v ON_ERROR_STOP=1 \
  -f "$poc_dir/sql/00-bootstrap-admin.sql"
"$psql_bin" "$admin_dsn" -v ON_ERROR_STOP=1 \
  -c "CREATE DATABASE poc02_alembic"
"$psql_bin" \
  "host=127.0.0.1 port=55432 dbname=poc02_alembic user=postgres connect_timeout=5" \
  -v ON_ERROR_STOP=1 -f "$poc_dir/sql/05-alembic-db-admin.sql"

"$psql_bin" "$owner_dsn" -v ON_ERROR_STOP=1 \
  -f "$repo_root/docs/architecture/database/schema.sql"
"$psql_bin" "$owner_dsn" -v ON_ERROR_STOP=1 \
  -f "$repo_root/docs/architecture/database/runtime-extension-v0.5.sql"
"$psql_bin" "$owner_dsn" -v ON_ERROR_STOP=1 \
  -f "$poc_dir/sql/10-owner-prequeue.sql"

POC02_MIGRATE_DSN="$migrate_queue_dsn" "$python_bin" \
  "$poc_dir/apply_queue_schema.py"

"$psql_bin" "$owner_dsn" -v ON_ERROR_STOP=1 \
  -f "$poc_dir/sql/90-post-migration-grants.sql"

POC02_ALEMBIC_DATABASE_URL="postgresql+psycopg://finintel_owner@127.0.0.1:55432/poc02_alembic" \
  "$alembic_bin" --config "$poc_dir/alembic.ini" upgrade head

POC02_APP_DSN="$app_dsn" \
POC02_OWNER_DSN="$owner_dsn" \
POC02_BACKUP_DSN="$backup_dsn" \
POC02_ALEMBIC_DSN="$alembic_dsn" \
  "$python_bin" -m pytest -q -s "$poc_dir/tests"
