# 契约批准状态与版本解释

- ARCH-01～84 全部获用户批准，所有 POC 保留。版本号 V1.0 是工程设计发布编号，不等于业务已经上线。
- 原 `openapi.yaml` 的 0.5.0-draft、`runtime-extension-v0.5.sql` 的 PROPOSAL、
  `config/ai/models.yaml` 的 proposal 等历史标记保留，表示当时实现状态。数据库设计现由
  M0-02 的 `runtime-extension-v0.6.sql`、`integrity-v0.6.sql` 和正式 Alembic
  `m002_0001`～`m002_0008` 表达；Procrastinate 已由 ADR-002 收敛为正式执行器。
- 业务接口、价格、性能、平台能力、Embedding、产品 Worker 与生产恢复仍保留 POC/
  实施 gate。数据库空库迁移、核心约束、角色隔离及 arm64 真实 PG17 已由 M0-02 执行；
  linux/amd64 与 72 小时长跑仍未通过。
- M0-04 已与 M0-03 完成正式集成：Task/Attempt、Procrastinate Worker、Recovery、
  动态 DAG 与 SSE Router 已挂载正式 FastAPI 入口，Session/CSRF/Host/Origin 和
  Compose 启动顺序已通过真实 Nginx/PG17 E2E。正式 OAS 校验和 TS 客户端生成属于 M0-05。
- M0-05 已使用 `openapi-spec-validator 0.9.0` 通过 OpenAPI 3.1.1 正式验证，使用
  `openapi-typescript 7.13.0` 生成前端类型；Task pause/resume 与 Fake Task 契约已同步，
  并通过正式子集契约测试和真实浏览器 E2E。
- 真正运行实现后更新契约版本、生成代码、迁移、兼容性及回归。未通过 OAS 官方规范检查及实际 HTTP 测试不能称API已实现。
