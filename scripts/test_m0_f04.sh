#!/bin/bash
# 只在本次创建的临时容器演练，拒绝外部库地址和备份路径。
set -euo pipefail
umask 077
cd "$(dirname "$0")/../backend"
export PATH="$PWD/.venv/bin:$PATH"
image=$(awk '/image:/{print $2;exit}' ../deploy/db/m002-test-compose.yaml)
POSTGRES_PASSWORD=$(python -c 'import secrets; print(secrets.token_hex(24))')
export POSTGRES_PASSWORD
container=$(docker run --pull=never --rm -d -p 127.0.0.1::5432 \
  --tmpfs /var/lib/postgresql/data --tmpfs /run/secrets \
  -e POSTGRES_DB=finintel -e POSTGRES_PASSWORD \
  -v "$PWD/../deploy/db/10-bootstrap.sh:/docker-entrypoint-initdb.d/10-bootstrap.sh:ro" \
  "$image" bash -ec '
    for role in owner app collector backup; do
      printf "%s" "$POSTGRES_PASSWORD-$role" >"/run/secrets/db_$role"
    done
    exec docker-entrypoint.sh postgres')
trap 'docker stop "$container" >/dev/null' EXIT
port=$(docker port "$container" 5432/tcp | cut -d: -f2)
[[ "$port" =~ ^[0-9]+$ ]]
# 不继承宿主机的连接配置、密钥路径、PGSERVICE 或已有应用配置。
drill() {
  env -i PATH="$PATH" PYTHONPATH="$PWD/src" PGHOST=127.0.0.1 PGPORT="$port" \
    PGDATABASE=finintel PGUSER=finintel_owner PGPASSWORD="$POSTGRES_PASSWORD-owner" \
    FININTEL_DATABASE_URL="postgresql+psycopg://finintel_owner@127.0.0.1:$port/finintel" \
    FININTEL_MAINTENANCE_DSN="postgresql://finintel_owner@127.0.0.1:$port/finintel" \
    "$@"
}
for i in {1..45}; do
  if drill pg_isready -q; then break; fi
  sleep 1
done
drill psql -XAtc "SHOW server_version" | grep '^17\.'
drill alembic upgrade head
drill python -m finintel.db.maintenance apply-queue-schema
drill python -m finintel.db.maintenance grant-runtime
drill python -m finintel.db.maintenance verify
docker exec -i "$container" psql -X -v ON_ERROR_STOP=1 -U postgres -d postgres <<'SQL'
COMMENT ON DATABASE finintel IS 'M0-F04 disposable source';
CREATE DATABASE f04_restore TEMPLATE template0 OWNER finintel_owner;
COMMENT ON DATABASE f04_restore IS 'M0-F04 disposable target';
REVOKE ALL ON DATABASE f04_restore FROM PUBLIC;
GRANT CONNECT ON DATABASE f04_restore TO finintel_app,finintel_backup,finintel_collector;
\connect f04_restore
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
CREATE EXTENSION vector;
CREATE EXTENSION pg_trgm;
SQL
drill python ../scripts/m0_f04_drill.py
