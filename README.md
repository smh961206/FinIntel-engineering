# FinIntel · 最终工程设计 V1.0

**这是已建立基础工程、但尚未实现完整产品的开发仓库。** PRD V1.2.7、UI/UX V1.0，
ARCH-01～84 全部确认。POC-00、POC-01 和 POC-02 已完成对应离线/容器门禁；
M0-01 已建立 `backend/`、`apps/web/`、锁文件、质量命令、SBOM、许可证清单、固定 SHA
的 CI 和独立镜像安全门禁；当前 arm64 最终镜像为 0 Critical/0 High。正式迁移、业务 API、
认证、真实平台与 AI 调用仍未实现，AMD64 仍未实际运行。

## 从这里开始
- [AGENTS.md](AGENTS.md)：Codex 持久开发规则。
- [START-HERE.md](START-HERE.md)：首个任务及操作顺序。
- [开发路线](docs/development/roadmap.md)、[任务清单](docs/development/backlog.yaml)、[POC矩阵](docs/development/poc-matrix.md)、[验收映射](docs/development/traceability.md)。
- [POC-00 环境与上游审计](docs/development/poc/POC-00/report.md)、[POC-01/02 执行计划](docs/development/poc/POC-01-POC-02-plan.md)。
- [POC-01 合成流录制与容器恢复](docs/development/poc/POC-01/report.md)、[POC-01 容器门禁](scripts/poc01_container_gate.sh)。
- [POC-03 阶段A/B真实平台结果](docs/development/poc/POC-03/report.md)、[阶段B能力矩阵](docs/development/poc/POC-03/evidence/stage-b/matrices/bilibili.capability-matrix.md)、[抖音矩阵](docs/development/poc/POC-03/evidence/stage-b/matrices/douyin.capability-matrix.md)。
- [M0-01 基础工程报告](docs/development/M0-01/report.md)、[供应链基线](docs/development/supply-chain/README.md)。
- [PRD](docs/product/PRD.md)、[UI/UX](docs/design/ui-ux.md)、[架构决策](docs/architecture/decisions.md)、[ADR](docs/adr/README.md)。
- [部署](docs/architecture/deployment.md)、[安全](docs/architecture/security.md)、[配置](docs/architecture/configuration.md)、[可观测性](docs/architecture/observability.md)、[测试](docs/development/testing.md)、[运行手册](docs/development/runbook.md)。
- `openapi.yaml`、`config/workflows/dags.yaml`、`config/runtime/`、`schemas/`、`prompts/` 是继承的接口与AI契约；`docs/architecture/database/` 为73表原始 DDL、字典、ER 与独立 runtime extension。

## 离线验证（不使用 API Key）
在仓库根目录使用锁定工具链：
```bash
make bootstrap
make check
make supply-chain
make security-gate   # 使用当前完整扫描结果与策略
make release-check   # 构建、冒烟、完整扫描和最终门禁
```
`make check` 运行 Ruff、mypy strict、pytest、ESLint、Prettier、TypeScript、Vitest、
Python 构建、Vite 构建和三组离线契约检查。完整 OAS validator、SQL 执行和运行时集成测试
不由这些 lint 替代。

另见 [契约批准状态](docs/development/contract-status.md) 与 [安全部署验收](docs/development/security-deployment-acceptance.md)。

## 部署模板
`compose.yaml`、`.env.example`、`deploy/`、`config/defaults.yaml` 仍包含后续任务入口；
基础 backend/web 镜像已可在 arm64 构建和独立冒烟，但 migrate/recover、正式 API、
collector/worker/scheduler、数据库角色与健康检查尚未完成，因此现在仍不能
`docker compose up` 启动完整产品。默认 Fake provider、采集关闭、无付费调用、仅绑定
127.0.0.1。

最终轮已获用户确认；保留历史契约版本号及内容，不因文档 V1.0 而自动升级 API wire version 或数据库迁移版本。
