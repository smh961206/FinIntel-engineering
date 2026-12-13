#!/bin/sh
set -eu

repo_root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
venv_dir=${POC00_VENV_DIR:-"$repo_root/.venv-poc-00"}
python_bin=${PYTHON:-python3}

if [ ! -x "$venv_dir/bin/python" ]; then
  "$python_bin" -m venv "$venv_dir"
fi

"$venv_dir/bin/python" -c 'import sys; assert sys.version_info[:2] == (3, 12), sys.version'
"$venv_dir/bin/python" -m pip install --disable-pip-version-check \
  --requirement "$repo_root/poc/POC-00/requirements.lock"
"$venv_dir/bin/python" -m pip check

cd "$repo_root"
"$venv_dir/bin/python" scripts/validate_ai_contracts.py
"$venv_dir/bin/python" scripts/validate_runtime_contracts.py
"$venv_dir/bin/python" scripts/validate_final_design.py

command -v docker >/dev/null 2>&1 || {
  echo "BLOCKED: docker CLI is not available" >&2
  exit 2
}

docker compose version
docker info --format 'Docker daemon: {{.ServerVersion}} {{.OSType}}/{{.Architecture}} CPUs={{.NCPU}} Memory={{.MemTotal}}'

export FININTEL_PORT=8080
export FININTEL_DATA_DIR=./data
export FININTEL_SECRET_DIR=./secrets
export FININTEL_DB_IMAGE=pgvector/pgvector:pg17
export FININTEL_PYTHON_IMAGE=python:3.12-slim-trixie
export FININTEL_UV_IMAGE=ghcr.io/astral-sh/uv:0.9.18
export FININTEL_NODE_IMAGE=node:22-bookworm-slim
export FININTEL_NGINX_IMAGE=nginxinc/nginx-unprivileged:stable-alpine

docker compose config --quiet
echo "PASS: offline contracts and Compose syntax; no service or external platform call executed"
