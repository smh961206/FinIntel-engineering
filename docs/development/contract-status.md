# 契约批准状态与版本解释

- ARCH-01～84 全部获用户批准，所有 POC 保留。版本号 V1.0 是工程设计发布编号，不等于业务已经上线。
- 原 `openapi.yaml` 的 0.5.0-draft、`schema.sql` 的 PROPOSAL、`runtime-extension-v0.5.sql` 的 PROPOSAL、`config/ai/models.yaml` 的 proposal、runtime YAML 的 candidate 等历史标记保留字节不变，表示具体接口/实现尚未验证；架构方向及扩展设计批准状态以 `docs/architecture/decisions.md` 为准。
- 所有具体接口、依赖版本、价格、性能、平台能力、数据库执行、Embedding、队列及阈值保持 POC gate。原设计历史记录中的“待确认”若对应 ARCH-01～84，按最新决策解释，不必重新确认；未获用户批准的新参数仍是候选。
- 真正运行实现后更新契约版本、生成代码、迁移、兼容性及回归。未通过 OAS 官方规范检查及实际 HTTP 测试不能称API已实现。
