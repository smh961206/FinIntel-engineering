# 契约批准状态与版本解释

- ARCH-01～84 全部获用户批准，所有 POC 保留。版本号 V1.0 是工程设计发布编号，不等于业务已经上线。
- 原 `openapi.yaml` 的 0.5.0-draft、`runtime-extension-v0.5.sql` 的 PROPOSAL、
  `config/ai/models.yaml` 的 proposal 等历史标记保留，表示当时实现状态。数据库设计现由
  M0-02 的 `runtime-extension-v0.6.sql`、`integrity-v0.6.sql` 和正式 Alembic
  `m002_0001`～`m002_0008` 表达；Procrastinate 已由 ADR-002 收敛为正式执行器。
- 业务接口、价格、性能、平台能力、Embedding、产品 Worker 与生产恢复仍保留 POC/
  实施 gate。数据库空库迁移、核心约束、角色隔离及 arm64 真实 PG17 已由 M0-02 执行；
  linux/amd64 与 72 小时长跑仍未通过。
- 真正运行实现后更新契约版本、生成代码、迁移、兼容性及回归。未通过 OAS 官方规范检查及实际 HTTP 测试不能称API已实现。
