#!/bin/bash
# 仅运行离线回归，不运行真实接口探针。
set -euo pipefail
cd "$(dirname "$0")/.."
backend/.venv/bin/ruff check poc/POC-07
backend/.venv/bin/ruff format --check poc/POC-07
backend/.venv/bin/python scripts/validate_ai_contracts.py
backend/.venv/bin/python scripts/validate_runtime_contracts.py
(
  cd backend
  .venv/bin/mypy ../poc/POC-07/*.py
  .venv/bin/python -m pytest -q ../poc/POC-07 tests/test_ai_*.py --tb=short
)
# 设计检查针对可交付源码。保留工作区的未提交源码，不包含 Git 忽略的本地配置。
backend/.venv/bin/python - <<'PY'
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

paths = subprocess.check_output(
    ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"]
).split(b"\0")
with tempfile.TemporaryDirectory(prefix="finintel-poc07-") as tmp:
    for raw in paths:
        if not raw:
            continue
        path = Path(os.fsdecode(raw))
        if path.parts[0] in {"secrets", ".env"}:
            raise SystemExit("源码清单包含本地配置，停止检查")
        if path.is_symlink() or not path.is_file():
            continue
        dest = Path(tmp) / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(path, dest)
    subprocess.run([sys.executable, "scripts/validate_final_design.py"], cwd=tmp, check=True)
PY
