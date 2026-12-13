#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
poc_root="$repo_root/poc/POC-01"
image=${POC01_IMAGE:-finintel-poc01:container-gate}
output_dir=${1:-"$poc_root/artifacts/container-gate-$(date -u +%Y%m%dT%H%M%SZ)"}

command -v docker >/dev/null 2>&1 || {
  echo "BLOCKED: docker CLI is required" >&2
  exit 2
}

if [ -e "$output_dir" ]; then
  echo "refusing to overwrite existing output directory: $output_dir" >&2
  exit 2
fi

docker build \
  --platform linux/arm64 \
  --pull=false \
  --file "$poc_root/container/Dockerfile" \
  --tag "$image" \
  "$poc_root"

PYTHONPATH="$poc_root${PYTHONPATH:+:$PYTHONPATH}" \
  python3 -m finintel_poc01.container_gate \
  --image "$image" \
  --output "$output_dir" \
  --main-segment-wait 65 \
  --audio-test-duration 48
