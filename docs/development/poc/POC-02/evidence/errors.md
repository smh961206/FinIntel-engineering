# POC-02 实际错误记录

本文件保留探索与首次执行中出现的错误。最终从空库执行已全部修正；区分框架、
数据库设计和本地实现问题，避免把调试噪声伪装成通过。

## 数据库与迁移

### E-01 授权脚本假定 Alembic 版本表存在

- 命令阶段：原始 DDL 库执行 `90-post-migration-grants.sql`。
- 错误：`ERROR: relation "finintel.alembic_version" does not exist`。
- 分类：实现错误。原始 DDL 验证库没有 Alembic 表，授权脚本却无条件 REVOKE。
- 修复：用 `to_regclass('finintel.alembic_version') IS NOT NULL` 条件 REVOKE。

### E-02 Alembic 默认版本表落在 public

- 命令阶段：空 Alembic 数据库执行 `alembic upgrade head`。
- 错误：`permission denied for schema public`（SQLSTATE `42501`）。
- 分类：迁移实现错误，不是 Alembic/PostgreSQL 不兼容。
- 修复：由迁移 bootstrap 明确创建 `finintel` schema，并配置
  `version_table_schema="finintel"`。

## Procrastinate

### E-03 schema manager 未先打开 App

- 命令阶段：首次应用 Procrastinate schema。
- 错误：`AppNotOpen`。
- 分类：调用生命周期实现错误。
- 修复：使用 `async with app.open_async()` 包裹 schema apply。

### E-04 defer 未先打开 App

- 命令阶段：首次最小 job defer。
- 错误：`AppNotOpen`。
- 分类：调用生命周期实现错误。
- 修复：所有测试/派发 defer 均显式使用 `app.open()`。

## 测试实现

### E-05 平台唯一约束断言组合错误

- 现象：期望 external UID 重复冲突的测试未抛错，因为新记录用了不同 platform。
- 分类：测试断言错误；唯一键是 `(platform, external_uid)`。
- 修复：新记录改为相同 platform 后再断言 `23505`。

### E-06 psycopg transaction context 内显式 rollback

- 错误：`Explicit rollback() forbidden within a Transaction context`。
- 分类：测试实现错误。
- 修复：使用 `conn.transaction(force_rollback=True)`。

### E-07 固定预算时间窗口重复运行冲突

- 错误：`duplicate key ... budget_periods_kind_period_start_currency_key`。
- 分类：测试不幂等。
- 修复：每次运行生成唯一但合法的 aware UTC 时间窗口。

## 工具与宿主

### E-08 uv 默认缓存目录被宿主沙箱拒绝

- 错误：`/Users/shenminghui/.cache/uv/...: Operation not permitted`。
- 附带错误：一次带 `--seed` 的 `uv venv` 发生 system-configuration panic。
- 分类：宿主工具环境问题。
- 处理：使用 `/private/tmp/finintel-poc02-uv-cache`，最终 `uv lock`、
  `uv sync --locked` 和 `uv export` 均成功。

### E-09 pip-audit 默认临时 venv 的 ensurepip SIGABRT

- 错误：`ensurepip ... died with Signals.SIGABRT: 6`。
- 分类：宿主 Python/审计工具临时环境问题。
- 处理：`requirements.lock` 已全量固定并含哈希，使用
  `pip-audit --disable-pip --no-deps` 审计成功，0 个已知漏洞。

### E-10 探索性 shell/Python 路径与单行语法错误

- 包括从错误工作目录调用 `.venv-poc-02/bin/python`，以及一次把 `async def`
  写入 Python `-c` 单行表达式。
- 分类：本地探索命令错误，不涉及数据库状态。
- 处理：所有交付命令均固化到 `run.sh` 或 Python 模块并可重复执行。
