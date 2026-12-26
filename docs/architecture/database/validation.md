# 数据库验证记录

- 73 张表名唯一；所有显式 FK 引用表存在；40 个显式索引名唯一且目标表存在。
- 42项架构决策（前28项确认，后14项提案）。设计令牌 JSON 解析通过。
- 未启动 PostgreSQL 17，未执行 DDL，未运行迁移、并发、查询或恢复测试。静态检查不保证语法、约束或性能正确。DB-01～12 是后续验证门槛。

V0.4 更新：ARCH-01～42 均已确认；上述静态检查为 V0.3 历史记录。

M0-02 更新（2026-12-13）：已在一次性 PostgreSQL 17.12 linux/arm64 容器完成
8 个正式 Revision 的空库升级、失败恢复、重复升级与 ORM drift 检查。

M0-03 更新（2026-12-13）：`m003_0001` 增加 `local_sessions` 与 `login_throttle`，
当时为 82 张业务表、83 张 `finintel` 表（含 Alembic 版本表）和 4 张 Procrastinate 表。
[M0-02 快照](../../development/M0-02/evidence/schema-inventory.json)只反映该阶段的表格、索引与权限，linux/amd64 未实际运行。

M1-09 的 `m109_0001` 增加两张业务表，详见[迁移链](../../../backend/alembic/versions/)和[当前应用要求](../../../backend/src/finintel/app_runtime.py)。本页不代表现有实例已迁移。
