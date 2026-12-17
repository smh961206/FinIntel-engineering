#!/bin/bash
# 默认仅用于空库。旧库由管理员显式指定 --collector-only。
set -euo pipefail
# Do not enable shell tracing. Read secret file contents only in bootstrap process.
create_collector_role() {
  local collector_pw
  collector_pw=$(cat /run/secrets/db_collector)
  test -n "$collector_pw"
  FININTEL_COLLECTOR_PW="$collector_pw" psql -X -v ON_ERROR_STOP=1 \
    --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
BEGIN;
CREATE ROLE finintel_collector LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB NOINHERIT;
GRANT CONNECT ON DATABASE finintel TO finintel_collector;
\getenv collector_pw FININTEL_COLLECTOR_PW
ALTER ROLE finintel_collector PASSWORD :'collector_pw';
COMMIT;
SQL
}

if [[ ${1:-} == --collector-only ]]; then
  create_collector_role
  exit 0
fi
[[ $# -eq 0 ]] || exit 2

export FININTEL_OWNER_PW="$(cat /run/secrets/db_owner)"
export FININTEL_APP_PW="$(cat /run/secrets/db_app)"
export FININTEL_BACKUP_PW="$(cat /run/secrets/db_backup)"
psql -v ON_ERROR_STOP=1 --username "$POSTGRES_USER" --dbname "$POSTGRES_DB" <<'SQL'
\getenv owner_pw FININTEL_OWNER_PW
\getenv app_pw FININTEL_APP_PW
\getenv backup_pw FININTEL_BACKUP_PW
CREATE ROLE finintel_owner LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB PASSWORD :'owner_pw';
CREATE ROLE finintel_app LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB PASSWORD :'app_pw';
CREATE ROLE finintel_backup LOGIN NOSUPERUSER NOCREATEROLE NOCREATEDB PASSWORD :'backup_pw';
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON DATABASE finintel FROM PUBLIC;
GRANT CONNECT, CREATE ON DATABASE finintel TO finintel_owner;
GRANT CONNECT ON DATABASE finintel TO finintel_app, finintel_backup;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE SCHEMA IF NOT EXISTS finintel AUTHORIZATION finintel_owner;
GRANT USAGE ON SCHEMA finintel TO finintel_app, finintel_backup;
-- Migrations must explicitly grant table/sequence permissions by role (including queue schema).
-- No default grant of DDL or secret reads to the app role.
SQL
unset FININTEL_OWNER_PW FININTEL_APP_PW FININTEL_BACKUP_PW
create_collector_role
