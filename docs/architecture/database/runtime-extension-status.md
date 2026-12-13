# V1.0 数据库扩展状态
ARCH-69 已确认，`runtime-extension-v0.5.sql` 原始字节保留，其 PROPOSAL 注释是历史编制状态。现已批准扩展设计，不代表 SQL 可直接生产执行。先在临时 PG17 安装扩展与基础 DDL，验证约束、并发、旧数据迁移和回滚，再按 Alembic revision 转写。禁止将 SQL 与 Alembic 双重执行。数据库安全权限及会话持久化（若采用）属于实施补充，需 ADR 审核；不能擅改既有 API/数据库契约。
