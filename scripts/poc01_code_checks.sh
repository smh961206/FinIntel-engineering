#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo_root/poc/POC-01"

uv lock --offline
uv run --offline ruff check finintel_poc01 tests
uv run --offline ruff format --check finintel_poc01 tests
uv run --offline mypy
uv run --offline pytest -q
uv run --offline python -m unittest discover -s tests -v
