#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
poc_dir="$repo_root/poc/POC-06"

cd "$poc_dir"
uv lock --check
UV_OFFLINE=1 uv sync --locked --all-groups
uv run --no-sync ruff check .
uv run --no-sync ruff format --check .
uv run --no-sync mypy finintel_poc06 tests
uv run --no-sync pytest -q -m "not model and not database"
