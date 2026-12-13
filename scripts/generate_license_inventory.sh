#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
report_dir=${FININTEL_SUPPLY_CHAIN_REPORT_DIR:-"$repo_root/docs/development/supply-chain/reports"}

mkdir -p "$report_dir"

cd "$repo_root/backend"
uv run --frozen pip-licenses \
  --format=csv \
  --with-system \
  --with-urls \
  --output-file "$report_dir/python-licenses.csv"

cd "$repo_root/apps/web"
temporary_licenses=$(mktemp "$report_dir/node-licenses.XXXXXX")
trap 'rm -f "$temporary_licenses"' EXIT INT TERM
pnpm licenses list --json >"$temporary_licenses"

cd "$repo_root/backend"
uv run --quiet --frozen python -m finintel.supply_chain.normalize_node_licenses \
  --lockfile ../apps/web/pnpm-lock.yaml \
  --licenses "$temporary_licenses" \
  --output "$report_dir/node-licenses.json"
uv run --quiet --frozen python -m finintel.supply_chain.check_licenses \
  --python-licenses "$report_dir/python-licenses.csv" \
  --node-licenses "$report_dir/node-licenses.json"
