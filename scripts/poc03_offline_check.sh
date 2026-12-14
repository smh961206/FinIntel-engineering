#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
poc_root="$repo_root/poc/POC-03"
image=${POC03_IMAGE:-finintel-poc03:stage-a}
platform=${POC03_PLATFORM:-linux/arm64}
output_dir=${1:-"$poc_root/artifacts/stage-a-$(date -u +%Y%m%dT%H%M%SZ)"}
container_name="finintel-poc03-$(date -u +%Y%m%d%H%M%S)-$$"

case "$platform" in
  linux/arm64|linux/amd64) ;;
  *)
    echo "BLOCKED: unsupported POC03_PLATFORM=$platform" >&2
    exit 2
    ;;
esac

command -v docker >/dev/null 2>&1 || {
  echo "BLOCKED: docker CLI is required" >&2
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
  docker rm --force "$container_name" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

docker build \
  --platform "$platform" \
  --pull=false \
  --file "$poc_root/container/Dockerfile" \
  --tag "$image" \
  "$poc_root"

container_id=$(docker create \
  --platform "$platform" \
  --name "$container_name" \
  --network none \
  --read-only \
  --tmpfs /tmp:rw,noexec,nosuid,size=256m \
  --mount "type=bind,source=$output_dir,target=/output" \
  --shm-size=1g \
  --cap-drop ALL \
  --security-opt no-new-privileges \
  --pids-limit 512 \
  --memory 2g \
  --cpus 2 \
  "$image" \
  python -m finintel_poc03.container_check --output /output)

docker start "$container_id" >/dev/null
set +e
exit_code=$(docker wait "$container_id")
set -e

docker logs "$container_name" >"$output_dir/container.stdout.log" 2>"$output_dir/container.stderr.log"

if [ "$exit_code" -ne 0 ]; then
  echo "FAIL: POC-03 container exit=$exit_code; evidence=$output_dir" >&2
  exit "$exit_code"
fi

echo "PASS: POC-03 Stage A offline checks; evidence=$output_dir"
