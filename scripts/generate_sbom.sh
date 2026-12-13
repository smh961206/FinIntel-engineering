#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
report_dir=${FININTEL_SUPPLY_CHAIN_REPORT_DIR:-"$repo_root/docs/development/supply-chain/reports"}

mkdir -p "$report_dir"

cd "$repo_root/backend"
uv --quiet export --frozen --all-groups --all-extras --no-emit-project \
  --preview-features sbom-export \
  --format cyclonedx1.5 --output-file "$report_dir/backend.cdx.json"
uv run --quiet --frozen python -m finintel.supply_chain.normalize_python_sbom \
  --input "$report_dir/backend.cdx.json" \
  --output "$report_dir/backend.cdx.json"

cd "$repo_root/backend"
uv run --quiet --frozen python -m finintel.supply_chain.pnpm_sbom \
  --lockfile ../apps/web/pnpm-lock.yaml \
  --licenses "$report_dir/node-licenses.json" \
  --output "$report_dir/web.cdx.json"
