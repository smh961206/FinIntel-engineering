#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
output_dir=${1:-"$repo_root/poc/POC-04/artifacts/stage-a-$(date -u +%Y%m%dT%H%M%SZ)"}

case "$output_dir" in
  /*) ;;
  *) output_dir="$repo_root/$output_dir" ;;
esac

if [ -e "$output_dir" ]; then
  echo "refusing to overwrite existing output directory: $output_dir" >&2
  exit 2
fi

cd "$repo_root/poc/POC-04"
uv run --offline python -m finintel_poc04.offline_gate --output "$output_dir"
echo "PASS(MOCK_ONLY): POC-04 Stage A evidence=$output_dir"
