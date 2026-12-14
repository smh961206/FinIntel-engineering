#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output_dir=${1:-"/tmp/finintel-poc05-run-$(date -u +%Y%m%dT%H%M%SZ)"}
docker_bin=${POC05_DOCKER:-docker}
compose_file="$repo_root/poc/POC-05/compose.yaml"
image="pgvector/pgvector:pg17@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061"

case "$output_dir" in
  /*) ;;
  *) output_dir="$repo_root/$output_dir" ;;
esac

if [ -e "$output_dir" ]; then
  echo "refusing to overwrite existing output directory: $output_dir" >&2
  exit 2
fi

"$docker_bin" image inspect "$image" >/dev/null

compose() {
  "$docker_bin" compose --file "$compose_file" "$@"
}

cleanup() {
  compose down --remove-orphans >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM

compose up --detach --wait

cd "$repo_root/poc/POC-05"
uv run --offline python -m finintel_poc05.gate \
  --output "$output_dir" \
  --dsn "postgresql://postgres@127.0.0.1:55435/poc05?connect_timeout=10"

echo "PASS: POC-05 evidence=$output_dir"
