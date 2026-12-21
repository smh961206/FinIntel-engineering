#!/bin/bash
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
backend_dir="$repo_root/backend"
python_bin="$backend_dir/.venv/bin/python"
docker_bin=${FININTEL_DOCKER:-docker}
port=${FININTEL_M003_HTTP_PORT:-18080}
fail_port=${FININTEL_M003_FAIL_PORT:-18081}
recover_fail_port=${FININTEL_M003_RECOVER_FAIL_PORT:-18082}
run_id=$(date +%Y%m%d%H%M%S)
project="finintel-m003-${run_id}"
fail_project="finintel-m003-fail-${run_id}"
recover_fail_project="finintel-m003-recover-fail-${run_id}"
tmp_root=$(mktemp -d "${TMPDIR:-/tmp}/finintel-m003-compose.XXXXXX")
secret_dir="$tmp_root/secrets"
data_dir="$tmp_root/data"
fail_secret_dir="$tmp_root/fail-secrets"
fail_data_dir="$tmp_root/fail-data"
recover_fail_secret_dir="$tmp_root/recover-fail-secrets"
recover_fail_data_dir="$tmp_root/recover-fail-data"
recover_fail_override="$tmp_root/recover-fail-compose.yaml"
evidence_dir="$repo_root/docs/development/M0-03/evidence"
m004_evidence_dir="$repo_root/docs/development/M0-04-integration/evidence"
cookie_file="$tmp_root/password-cookies.json"
password_file="$tmp_root/test-password"

mkdir -p \
  "$evidence_dir" \
  "$m004_evidence_dir" \
  "$data_dir/media" \
  "$data_dir/models" \
  "$data_dir/exports" \
  "$data_dir/backups"
export PYTHONPATH="$backend_dir/src${PYTHONPATH:+:$PYTHONPATH}"
exec > >(tee "$evidence_dir/compose-gate.txt") 2>&1
chmod 0700 "$tmp_root"

compose_main() {
  FININTEL_SECRET_DIR="$secret_dir" \
  FININTEL_DATA_DIR="$data_dir" \
  FININTEL_PORT="$port" \
  FININTEL_PASSWORD_REQUIRED="${FININTEL_PASSWORD_REQUIRED:-false}" \
    "$docker_bin" compose --project-name "$project" --env-file "$repo_root/.env.example" "$@"
}

compose_fail() {
  FININTEL_SECRET_DIR="$fail_secret_dir" \
  FININTEL_DATA_DIR="$fail_data_dir" \
  FININTEL_PORT="$fail_port" \
  FININTEL_PASSWORD_REQUIRED=false \
    "$docker_bin" compose --project-name "$fail_project" --env-file "$repo_root/.env.example" "$@"
}

compose_recover_fail() {
  FININTEL_SECRET_DIR="$recover_fail_secret_dir" \
  FININTEL_DATA_DIR="$recover_fail_data_dir" \
  FININTEL_PORT="$recover_fail_port" \
  FININTEL_PASSWORD_REQUIRED=false \
    "$docker_bin" compose \
      --project-name "$recover_fail_project" \
      --env-file "$repo_root/.env.example" \
      --file "$repo_root/compose.yaml" \
      --file "$recover_fail_override" \
      "$@"
}

write_manifest() {
  manifest_dir="$1"
  strip_prefix="$2"
  manifest_tmp="$manifest_dir/MANIFEST.sha256.tmp"
  (
    cd "$manifest_dir"
    find . -type f \
      ! -name 'MANIFEST.sha256' \
      ! -name 'MANIFEST.sha256.tmp' \
      -print |
      LC_ALL=C sort |
      xargs shasum -a 256
  ) |
    if [ "$strip_prefix" = "1" ]; then
      sed 's#  \./#  #'
    else
      cat
    fi >"$manifest_tmp"
  mv "$manifest_tmp" "$manifest_dir/MANIFEST.sha256"
}

cleanup() {
  if [ "${FININTEL_M003_KEEP:-0}" = "1" ]; then
    echo "FININTEL_M003_KEEP=1: leaving ${project}, ${fail_project} and ${recover_fail_project} for inspection"
    return
  fi
  compose_main logs --no-color >"$evidence_dir/compose-logs.txt" 2>&1 || true
  compose_main down --remove-orphans >/dev/null 2>&1 || true
  compose_fail down --remove-orphans >/dev/null 2>&1 || true
  compose_recover_fail down --remove-orphans >/dev/null 2>&1 || true
  "$docker_bin" volume rm \
    "${project}_pgdata" \
    "${fail_project}_pgdata" \
    "${recover_fail_project}_pgdata" \
    >/dev/null 2>&1 || true
  rm -rf "$tmp_root"
  write_manifest "$evidence_dir" 0
  write_manifest "$repo_root/docs/development/M0-05/evidence" 1
}
trap cleanup EXIT INT TERM

echo "STEP generating isolated secret and data directories"
"$python_bin" "$repo_root/scripts/init_local_secrets.py" \
  --directory "$secret_dir" --confirm-local-init
"$python_bin" -c 'import secrets; print(secrets.token_urlsafe(32))' >"$password_file"
chmod 0600 "$password_file"
rm -f "$secret_dir/password_hash"
cat "$password_file" | "$python_bin" "$repo_root/scripts/generate_password_hash.py" \
  --output "$secret_dir/password_hash" --from-stdin

echo "STEP validating host secret modes"
HOST_SECRET_DIR="$secret_dir" "$python_bin" - <<'PY'
import os
import stat
from pathlib import Path
root = Path(os.environ["HOST_SECRET_DIR"])
assert stat.S_IMODE(root.stat().st_mode) == 0o700
for name in (
    "db_admin", "db_owner", "db_app", "db_collector", "db_backup",
    "platform_key", "provider_key", "session_key", "password_hash",
):
    path = root / name
    mode = stat.S_IMODE(path.lstat().st_mode)
    assert mode == 0o400, (name, oct(mode))
    assert path.lstat().st_uid == os.geteuid(), name
print("PASS: host secret directory 0700 and files 0400/current UID")
PY

echo "STEP preparing writable data directories for UID/GID 10001"
"$docker_bin" run --rm --user 0 \
  -v "$data_dir:/data" \
  alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc \
  sh -c 'chown -R 10001:10001 /data && chmod 0750 /data /data/*'

echo "STEP building images"
if [ "${FININTEL_M003_SKIP_BUILD:-0}" != "1" ]; then
  compose_main build
fi

echo "STEP starting empty-volume Compose stack"
compose_main up --detach --wait --wait-timeout 240

running_services=$(compose_main ps --status running --services | sort)
expected_running=$(printf '%s\n' api collector db scheduler web worker | sort)
test "$running_services" = "$expected_running"
for service in migrate recover
do
  container_id=$(compose_main ps --all -q "$service")
  test -n "$container_id"
  exit_code=$("$docker_bin" inspect "$container_id" --format '{{.State.ExitCode}}')
  test "$exit_code" = "0"
done
echo "PASS: six resident services running and migrate/recover exited 0"

echo "STEP validating exposed ports and container security"
web_id=$(compose_main ps -q web)
web_bindings=$("$docker_bin" inspect "$web_id" --format '{{json .HostConfig.PortBindings}}')
echo "$web_bindings" | jq -e --arg port "$port" \
  '."8080/tcp" == [{"HostIp":"127.0.0.1","HostPort":$port}]' >/dev/null
db_bindings=$("$docker_bin" inspect "$(compose_main ps -q db)" --format '{{json .HostConfig.PortBindings}}')
test "$db_bindings" = "{}" -o "$db_bindings" = "null"
api_bindings=$("$docker_bin" inspect "$(compose_main ps -q api)" --format '{{json .HostConfig.PortBindings}}')
test "$api_bindings" = "{}" -o "$api_bindings" = "null"

api_id=$(compose_main ps -q api)
read -r api_user api_readonly api_caps api_nnp < <(
  "$docker_bin" inspect "$api_id" --format \
    '{{.Config.User}} {{.HostConfig.ReadonlyRootfs}} {{json .HostConfig.CapDrop}} {{json .HostConfig.SecurityOpt}}'
)
test "$api_user" = "10001:10001"
test "$api_readonly" = "true"
echo "$api_caps" | grep -q "ALL"
echo "$api_nnp" | grep -q "no-new-privileges:true"

api_secret_mode=$(compose_main exec -T api stat -c '%u:%g:%a' /tmp/finintel-secrets/session_key)
test "$api_secret_mode" = "10001:10001:400"
api_source_mode=$(compose_main exec -T api stat -c '%u:%g:%a' /run/secrets/session_key)
api_source_mode_value=${api_source_mode##*:}
test $((8#$api_source_mode_value & 8#222)) -eq 0
api_secret_rw=$(
  "$docker_bin" inspect "$api_id" --format \
    '{{range .Mounts}}{{if eq .Destination "/run/secrets/session_key"}}{{.RW}}{{end}}{{end}}'
)
test "$api_secret_rw" = "false"
echo "PASS: read-only non-root containers; Compose source has no write bits and app copy is 0400"

echo "STEP checking fail-closed runtime switches"
compose_main exec -T api sh -c '
  test "$FININTEL_MODE" = fake &&
  test "$FININTEL_CAPTURE_ENABLED" = false &&
  test "$FININTEL_PAID_CALLS_ENABLED" = false &&
  test "$FININTEL_REMOTE_ENABLED" = false
'

echo "STEP exercising Web gateway, local session, CSRF, Host and proxy-header protections"
"$python_bin" "$repo_root/scripts/m003_http_check.py" local \
  --base-url "http://127.0.0.1:${port}" \
  --origin "http://localhost:${port}"

echo "STEP running M0-04 task, SSE, recovery, control and session-invalidation E2E"
FININTEL_SECRET_DIR="$secret_dir" \
FININTEL_DATA_DIR="$data_dir" \
FININTEL_PORT="$port" \
FININTEL_PASSWORD_REQUIRED=false \
  "$python_bin" "$repo_root/scripts/m004_integration_check.py" \
  --base-url "http://127.0.0.1:${port}" \
  --origin "http://localhost:${port}" \
  --repo-root "$repo_root" \
  --project "$project" \
  --evidence-dir "$m004_evidence_dir" \
  --docker-bin "$docker_bin"

echo "STEP inserting persistence marker then ordinary stop/start"
db_container_before=$(compose_main ps -q db)
test -n "$db_container_before"
compose_main exec -T db psql -U postgres -d finintel -v ON_ERROR_STOP=1 -c \
  "INSERT INTO finintel.settings(key,value) VALUES ('m003.persistence', '{\"value\":\"preserved\"}'::jsonb) ON CONFLICT (key) DO UPDATE SET value=EXCLUDED.value"
volume_name="${project}_pgdata"
"$docker_bin" volume inspect "$volume_name" >/dev/null
compose_main stop >/dev/null
"$docker_bin" volume inspect "$volume_name" >/dev/null
compose_main up --detach --wait --wait-timeout 180
persisted=$(compose_main exec -T db psql -U postgres -d finintel -Atqc \
  "SELECT value->>'value' FROM finintel.settings WHERE key='m003.persistence'")
test "$persisted" = "preserved"
db_container_after_restart=$(compose_main ps -q db)
test "$db_container_after_restart" = "$db_container_before"
echo "PASS: ordinary stop/start retained the same container and persisted settings"

compose_main up --detach --force-recreate --wait --wait-timeout 240
db_container_after_recreate=$(compose_main ps -q db)
test -n "$db_container_after_recreate"
test "$db_container_after_recreate" != "$db_container_before"
"$docker_bin" volume inspect "$volume_name" >/dev/null
persisted_after_recreate=$(compose_main exec -T db psql -U postgres -d finintel -Atqc \
  "SELECT value->>'value' FROM finintel.settings WHERE key='m003.persistence'")
test "$persisted_after_recreate" = "preserved"
echo "PASS: forced container recreation replaced the DB container and retained persisted settings"

echo "STEP switching isolated stack to password mode"
FININTEL_PASSWORD_REQUIRED=true compose_main up --detach --wait --wait-timeout 180 api web
"$python_bin" "$repo_root/scripts/m003_http_check.py" password-login \
  --base-url "http://127.0.0.1:${port}" \
  --origin "http://localhost:${port}" \
  --password-file "$password_file" \
  --cookie-file "$cookie_file"

echo "STEP running M0-05 browser-native Session, SSE, task and responsive E2E"
(
  cd "$backend_dir"
  FININTEL_SECRET_DIR="$secret_dir" \
  FININTEL_DATA_DIR="$data_dir" \
  FININTEL_PORT="$port" \
    uv run --frozen --extra browser python "$repo_root/scripts/m005_e2e.py" \
      --base-url "http://127.0.0.1:${port}" \
      --origin "http://localhost:${port}" \
      --repo-root "$repo_root" \
      --project "$project" \
      --docker-bin "$docker_bin" \
      --secret-dir "$secret_dir" \
      --data-dir "$data_dir" \
      --password-file "$password_file" \
      --evidence-dir "$repo_root/docs/development/M0-05/evidence"
)

compose_main exec -T db psql -U postgres -d finintel -v ON_ERROR_STOP=1 -c \
  "UPDATE finintel.local_sessions SET idle_expires_at=now()-interval '1 second' WHERE revoked_at IS NULL"
"$python_bin" "$repo_root/scripts/m003_http_check.py" expired \
  --base-url "http://127.0.0.1:${port}" \
  --origin "http://localhost:${port}" \
  --cookie-file "$cookie_file"
"$python_bin" "$repo_root/scripts/m003_http_check.py" rate-limit \
  --base-url "http://127.0.0.1:${port}" \
  --origin "http://localhost:${port}"

echo "STEP validating missing and wrong-mode session keys fail closed"
set +e
FININTEL_PASSWORD_REQUIRED=true compose_main run --rm --no-deps \
  -e FININTEL_SESSION_KEY_FILE=/run/secrets/missing \
  api python -m finintel.healthcheck --role api \
  >"$evidence_dir/secret-missing.txt" 2>&1
missing_key_exit=$?
set -e
test "$missing_key_exit" -ne 0

bad_secret="$tmp_root/bad-session-key"
printf '%s\n' '{"version":"1.0","active_key_id":"v1","keys":[]}' >"$bad_secret"
chmod 0644 "$bad_secret"
set +e
FININTEL_PASSWORD_REQUIRED=true compose_main run --rm --no-deps \
  -v "$bad_secret:/run/secrets/bad_session:ro" \
  -e FININTEL_SESSION_KEY_FILE=/run/secrets/bad_session \
  api python -m finintel.healthcheck --role api \
  >"$evidence_dir/secret-wrong-mode.txt" 2>&1
bad_mode_exit=$?
set -e
test "$bad_mode_exit" -ne 0
echo "PASS: missing and unsafe secret files block startup"

echo "STEP proving migration failure prevents downstream services"
mkdir -p "$fail_data_dir/media" "$fail_data_dir/models" "$fail_data_dir/exports" "$fail_data_dir/backups"
"$python_bin" "$repo_root/scripts/init_local_secrets.py" \
  --directory "$fail_secret_dir" --confirm-local-init >/dev/null
"$docker_bin" run --rm --user 0 \
  -v "$fail_data_dir:/data" \
  alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc \
  sh -c 'chown -R 10001:10001 /data && chmod 0750 /data /data/*'
compose_fail up --detach --wait --wait-timeout 120 db
chmod 0600 "$fail_secret_dir/db_owner"
printf '%s\n' 'wrong-owner-password' >"$fail_secret_dir/db_owner"
chmod 0400 "$fail_secret_dir/db_owner"
set +e
compose_fail up --detach --wait --wait-timeout 120 \
  >"$evidence_dir/migration-failure.txt" 2>&1
migration_failure_exit=$?
set -e
test "$migration_failure_exit" -ne 0
if compose_fail ps --status running --services | grep -Eq '^(api|collector|worker|scheduler|web)$'; then
  echo "FAIL: downstream service started after migration failure" >&2
  exit 1
fi
echo "PASS: failed migration prevented downstream services"

echo "STEP proving recover failure prevents downstream services"
mkdir -p \
  "$recover_fail_data_dir/media" \
  "$recover_fail_data_dir/models" \
  "$recover_fail_data_dir/exports" \
  "$recover_fail_data_dir/backups"
"$python_bin" "$repo_root/scripts/init_local_secrets.py" \
  --directory "$recover_fail_secret_dir" --confirm-local-init >/dev/null
"$docker_bin" run --rm --user 0 \
  -v "$recover_fail_data_dir:/data" \
  alpine:3.25@sha256:69447917796609cfd4bc55d0e4989e311549510ca3c5ee4eb768e25dce5f78bc \
  sh -c 'chown -R 10001:10001 /data && chmod 0750 /data /data/*'
cat >"$recover_fail_override" <<'YAML'
services:
  recover:
    command: ["python", "-c", "raise SystemExit(23)"]
YAML
set +e
compose_recover_fail up --detach --wait --wait-timeout 180 \
  >"$evidence_dir/recover-failure.txt" 2>&1
recover_failure_exit=$?
set -e
test "$recover_failure_exit" -ne 0
if compose_recover_fail ps --status running --services | grep -Eq '^(api|collector|worker|scheduler|web)$'; then
  echo "FAIL: downstream service started after recover failure" >&2
  exit 1
fi
recover_container=$(compose_recover_fail ps --all -q recover)
test -n "$recover_container"
test "$("$docker_bin" inspect "$recover_container" --format '{{.State.ExitCode}}')" = "23"
echo "PASS: failed recover prevented downstream services"

compose_main logs --no-color >"$evidence_dir/compose-logs.txt"
SECRET_DIR="$secret_dir" PASSWORD_FILE="$password_file" \
COMPOSE_LOG="$evidence_dir/compose-logs.txt" "$python_bin" - <<'PY'
import os
from pathlib import Path
log = Path(os.environ["COMPOSE_LOG"]).read_text(encoding="utf-8")
values = [
    path.read_text(encoding="utf-8").strip()
    for path in Path(os.environ["SECRET_DIR"]).iterdir()
    if path.is_file()
]
values.append(Path(os.environ["PASSWORD_FILE"]).read_text(encoding="utf-8").strip())
assert all(value and value not in log for value in values)
print("PASS: Compose logs contain no secret-file or password values")
PY

timestamp=$(date -u +"%Y-%m-%dT%H:%M:%SZ")
cat >"$evidence_dir/compose-summary.json" <<EOF
{
  "version": "1.0",
  "generated_at": "$timestamp",
  "project": "$project",
  "platform": "linux/arm64",
  "web_bind": "127.0.0.1:$port",
  "status": "passed",
  "services": ["db", "migrate", "recover", "api", "collector", "worker", "scheduler", "web"],
  "migration": "m301_0001",
  "business_tables": 82,
  "session_modes": ["local_no_password", "argon2id_password"],
  "host_secret_files": "0400",
  "compose_secret_source": "read-only no-write-bits; Docker Compose non-Swarm ignores uid/gid/mode",
  "runtime_secret_copy": "10001:10001:0400",
  "business_runtime": "ready:fake",
  "m004_e2e": "passed",
  "sse_proxy_buffering": "off",
  "sse_first_event_latency_gate": "below_10_seconds",
  "worker_kill_recovery": "passed",
  "session_logout_closed_sse": true,
  "session_expiry_closed_sse": true,
  "event_epoch_reset": "passed",
  "missing_key_blocked": true,
  "wrong_key_mode_blocked": true,
  "migration_failure_blocked_downstream": true,
  "recover_failure_blocked_downstream": true,
  "ordinary_stop_preserved_volume": true,
  "forced_container_recreation_preserved_volume": true,
  "real_capture": false,
  "paid_calls": false,
  "remote_access": false
}
EOF

echo "PASS: full M0-03 Compose Fake deployment and security gate"
