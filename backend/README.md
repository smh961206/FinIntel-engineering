# FinIntel 后端

Python 3.12、FastAPI、SQLAlchemy 2 和 PostgreSQL 17。查阅 [API 入口](src/finintel/main.py)、[独立进程](src/finintel/entrypoints/)、[任务运行时](src/finintel/runtime/)、[数据库迁移](alembic/versions/)和[测试](tests/)。

在 `backend/` 下使用锁定依赖。

```bash
uv sync --locked --all-extras --dev
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen --extra browser mypy src tests
uv run --frozen --extra browser pytest
uv build --locked
```

跨模块检查、临时数据库测试和迁移命令见根目录的 [Makefile](../Makefile)。执行前查阅[任务入口](../START-HERE.md)与[测试说明](../docs/development/testing.md)。
