#!/bin/bash
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
python_bin="${FININTEL_PYTHON:-$repo_root/backend/.venv/bin/python}"
temporary=$(mktemp -d "${TMPDIR:-/tmp}/finintel-compose-config.XXXXXX")
secret_dir="$temporary/secrets"
data_dir="$temporary/data"

cleanup() {
  rm -rf "$temporary"
}
trap cleanup EXIT INT TERM

mkdir -p "$data_dir"
"$python_bin" "$repo_root/scripts/init_local_secrets.py" \
  --directory "$secret_dir" --confirm-local-init >/dev/null

cd "$repo_root"
FININTEL_SECRET_DIR="$secret_dir" \
FININTEL_DATA_DIR="$data_dir" \
  docker compose --env-file .env.example config --quiet
echo "PASS: Compose configuration parsed with isolated temporary secrets"
