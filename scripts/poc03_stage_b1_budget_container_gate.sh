#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
poc_root="$repo_root/poc/POC-03"
output_dir=${1:-"$poc_root/artifacts/stage-b1-container"}
image=${POC03_IMAGE:-finintel-poc03:stage-b1}
suffix=$(date -u +%Y%m%d%H%M%S)-$$
network_name="poc03-budget-$suffix"
server_name="poc03-budget-server-$suffix"

command -v docker >/dev/null 2>&1 || {
  echo "BLOCKED: docker CLI is required" >&2
  exit 2
}
command -v jq >/dev/null 2>&1 || {
  echo "BLOCKED: jq is required" >&2
  exit 2
}

if [ -e "$output_dir" ]; then
  echo "refusing to overwrite existing output directory: $output_dir" >&2
  exit 2
fi
mkdir -p "$output_dir"
output_dir=$(CDPATH= cd -- "$output_dir" && pwd)
chmod 0777 "$output_dir"

cleanup() {
  docker rm --force "$server_name" >/dev/null 2>&1 || true
  docker network rm "$network_name" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

docker build \
  --platform linux/arm64 \
  --pull=false \
  --file "$poc_root/container/Dockerfile" \
  --tag "$image" \
  "$poc_root"

docker network create --internal "$network_name" >/dev/null
docker run --detach --name "$server_name" \
  --network "$network_name" \
  --network-alias server \
  --read-only \
  --tmpfs /tmp:rw,nosuid,size=64m \
  --mount "type=bind,source=$output_dir,target=/state" \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 128 \
  --memory 256m \
  --cpus 1 \
  "$image" \
  python -m finintel_poc03.budget_container_gate server \
  --state-dir /state \
  --port 18080 >/dev/null

attempt=0
while [ ! -f "$output_dir/server-ready" ]; do
  attempt=$((attempt + 1))
  if [ "$attempt" -gt 100 ]; then
    echo "FAIL: local budget test server did not become ready" >&2
    exit 1
  fi
  sleep 0.1
done

run_worker() {
  role=$1
  # shellcheck disable=SC2086
  docker run --rm \
    --network "$network_name" \
    --read-only \
    --tmpfs /tmp:rw,nosuid,size=64m \
    --mount "type=bind,source=$output_dir,target=/state" \
    --cap-drop ALL \
    --security-opt no-new-privileges \
    --pids-limit 128 \
    --memory 256m \
    --cpus 1 \
    "$image" \
    python -m finintel_poc03.budget_container_gate "$role" \
    --state-dir /state \
    --db /state/budget.sqlite3 \
    --origin http://server:18080
}

run_worker seed
run_worker final

test "$(jq -r '.allowed' "$output_dir/final-result.json")" -eq 1
test "$(jq -r '.denied' "$output_dir/final-result.json")" -eq 15
test "$(jq -r '.server_hits' "$output_dir/final-result.json")" -eq 300
test "$(jq -r '.budget.usage.total_requests' "$output_dir/final-result.json")" -eq 300

docker rm --force "$server_name" >/dev/null
echo "PASS: persistent request budget survived container restart; server hits=300"
