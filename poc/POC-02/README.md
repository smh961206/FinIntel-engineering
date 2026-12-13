# POC-02：PostgreSQL 17、Procrastinate 与事务一致性

状态：PASSED（2026-12-13，基线 `89c0579`）。

本目录只包含可丢弃的真实 PG17 集成测试。业务表来自仓库既有
`schema.sql` 与 `runtime-extension-v0.5.sql`；测试专用表位于
`poc02_probe`，不会进入正式产品 schema。Procrastinate 只作为执行器，
Task/Attempt、Outbox、lease、fence、预算、SSE 与 DAG 规则由测试事务守护。

执行：

```sh
./poc/POC-02/run.sh
```

依赖：

```sh
UV_CACHE_DIR=/private/tmp/finintel-poc02-uv-cache uv sync --locked --all-groups
```

验证命令：

```sh
uv lock --check
uv export --locked --all-groups --no-emit-project \
  --format requirements.txt --output-file requirements.lock
ruff check .
ruff format --check .
mypy poc02_runtime.py apply_queue_schema.py alembic/env.py
python -m pytest -q -s tests
```

报告与证据：

- `docs/development/poc/POC-02/report.md`
- `docs/development/poc/POC-02/fault-injection.md`
- `docs/development/poc/POC-02/ddl-remediation.md`
- `docs/development/poc/POC-02/evidence/runtime.txt`
- `docs/development/poc/POC-02/evidence/performance.json`
