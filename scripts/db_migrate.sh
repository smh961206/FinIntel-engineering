#!/bin/bash
set -euo pipefail

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
backend_dir="$repo_root/backend"

if [ -z "${FININTEL_DATABASE_URL:-}" ]; then
  echo "FININTEL_DATABASE_URL is required" >&2
  exit 1
fi
if [ -z "${FININTEL_MAINTENANCE_DSN:-}" ]; then
  echo "FININTEL_MAINTENANCE_DSN is required" >&2
  exit 1
fi

cd "$backend_dir"
uv run --frozen alembic -c alembic.ini upgrade head
uv run --frozen python -m finintel.db.maintenance apply-queue-schema
uv run --frozen python -m finintel.db.maintenance grant-runtime
uv run --frozen python -m finintel.db.maintenance verify \
  --expected-revision m101_0003 \
  --expected-business-tables 82
