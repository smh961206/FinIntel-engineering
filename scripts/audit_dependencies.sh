#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
report_dir=${FININTEL_SUPPLY_CHAIN_REPORT_DIR:-"$repo_root/docs/development/supply-chain/reports"}

mkdir -p "$report_dir"

cd "$repo_root/backend"
requirements="$report_dir/python-audit-requirements.lock"
if [ "$report_dir" = "$repo_root/docs/development/supply-chain/reports" ]; then
  # uv 会把命令写入文件头，默认使用仓库相对路径保证各工作区证据一致。
  requirements=../docs/development/supply-chain/reports/python-audit-requirements.lock
fi
uv --quiet export --frozen --all-groups --all-extras --no-emit-project \
  --format requirements.txt --output-file "$requirements"
#
# POC-00 and M0-01 both observed CPython ensurepip SIGABRT when pip-audit
# materialized a temporary environment from a hashed requirements file.
# Audit the lock-derived local environment instead and retain the exported
# requirements as closure evidence.
uv run --quiet --frozen pip-audit \
  --local \
  --skip-editable \
  --format json \
  --output "$report_dir/python-audit.json"

cd "$repo_root/apps/web"
pnpm audit --audit-level high --json >"$report_dir/node-audit.json"
