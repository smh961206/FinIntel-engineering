# M0-02 数据库扩展基线 V1.1

本页记录 M0-02 范围。后续业务表与修订见[数据库设计](design.md)。

ARCH-69 已确认。`runtime-extension-v0.5.sql` 原始字节保留，作为 POC-02 和
M0-02 可升级基线证据；它不是生产执行入口，也不能与 Alembic 双重应用。

M0-02 已把 V0.5 转为正式 Alembic `m002_0007`，随后由 `m002_0008` 修复五组 DDL
缺口并安装完整性触发器。最终设计版本为：

- `runtime-extension-v0.6.sql`
- `integrity-v0.6.sql`
- 73 张基础表 + 7 张 runtime/修复表 = 80 张业务表
- Procrastinate 3.12.0 的 4 张官方表位于独立 `procrastinate` schema

真实 PG17 空库、失败恢复、重复升级、Schema drift、角色权限和核心事务不变量已通过
linux/arm64 测试。linux/amd64、72 小时长跑、备份恢复和扩展升级仍为后续门禁，不得把
本次迁移通过解释为生产恢复能力已验证。
