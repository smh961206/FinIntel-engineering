#!/bin/sh
set -eu

if [ "$#" -ne 1 ]; then
  echo "usage: $0 <output-directory>" >&2
  exit 2
fi

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
poc_dir="$repo_root/poc/POC-06"
output_dir=$1
model_dir=${POC06_MODEL_DIR:-"$poc_dir/models/bge-small-zh-v1.5"}
docker_bin=${POC06_DOCKER:-docker}
case "$output_dir" in
  /*) ;;
  *) output_dir="$repo_root/$output_dir" ;;
esac

if [ ! -f "$model_dir/config.json" ]; then
  echo "Pinned BGE model not found at $model_dir" >&2
  echo "Prepare it once with:" >&2
  echo "  cd $poc_dir && uv run python -m finintel_poc06.cli download-model" >&2
  exit 1
fi

cleanup() {
  if [ "${POC06_KEEP:-0}" = "1" ]; then
    echo "POC06_KEEP=1: leaving disposable poc06 database running"
  else
    "$docker_bin" compose --file "$poc_dir/compose.yaml" down
  fi
}
trap cleanup EXIT INT TERM

"$docker_bin" compose --file "$poc_dir/compose.yaml" up --detach --wait
mkdir -p "$output_dir"

cd "$poc_dir"
POC06_DSN="postgresql://postgres@127.0.0.1:55433/poc06" \
  uv run --no-sync pytest -q -m database

uv run --no-sync python -m finintel_poc06.cli run \
  --model-dir "$model_dir" \
  --dsn "postgresql://postgres@127.0.0.1:55433/poc06" \
  --output-dir "$output_dir" \
  --total-chunks "${POC06_TOTAL_CHUNKS:-10000}" \
  --threads "${POC06_THREADS:-4}" \
  --batch-size "${POC06_BATCH_SIZE:-64}" \
  --benchmark-repetitions "${POC06_BENCHMARK_REPETITIONS:-3}"

(cd "$output_dir" && shasum -a 256 -c MANIFEST.sha256)
