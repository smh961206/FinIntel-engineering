# FinIntel Backend

Python 3.12 + FastAPI 基础工程，包含 M0-02 正式 SQLAlchemy 2 ORM、Alembic
迁移、AsyncSession/UnitOfWork、真实 PostgreSQL 17 测试与独立 PG17 维护客户端。
不包含业务 REST API、认证、采集、AI 调用或完整 Worker 运行时。

```bash
uv sync --locked --all-extras --dev
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy src tests
uv run --frozen pytest
uv build --locked
cd .. && make test-db
```

`procrastinate==3.12.0` 已由 ADR-002 收敛为正式执行器。M0-02 已实现 Task/Attempt、
Outbox、generation/fence、DAG/Barrier 和预算的数据库防线；Scheduler/Recovery/
Worker 产品实现及故障注入仍属于 M0-04，不能依赖队列框架自动提供。

数据库命令：

```bash
make db-migrate
make db-check
make test-db
```
