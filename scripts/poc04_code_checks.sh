#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo_root/poc/POC-04"

uv lock --check
uv run --offline ruff check finintel_poc04 tests
uv run --offline ruff format --check finintel_poc04 tests
uv run --offline mypy
uv run --offline pytest -q
