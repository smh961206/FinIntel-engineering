# FinIntel Backend

Python 3.12 + FastAPI 基础工程。本阶段只验证依赖、类型、测试、构建和供应链流程，
不包含正式数据库迁移、业务 API、认证、采集、AI 调用或 Worker 运行时。

```bash
uv sync --locked --all-extras --dev
uv run --frozen ruff check .
uv run --frozen ruff format --check .
uv run --frozen mypy src tests
uv run --frozen pytest
uv build --locked
```

正式依赖中的 `procrastinate==3.12.0` 是 POC-02 验证后的候选执行器。业务 Task、
Outbox、恢复和 fence 必须由后续 M0-02/M0-04 实现，不能依赖队列框架自动提供。
