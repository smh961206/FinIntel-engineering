# FinIntel · 最终工程设计 V1.0

**这是开发设计仓库，不是已完成的应用。** PRD V1.2.7、UI/UX V1.0，ARCH-01～84 全部确认。POC-00、POC-01 和 POC-02 已完成对应离线/容器门禁；真实平台、AI/金融接口和完整产品 Compose 仍未运行。

## 从这里开始
- [AGENTS.md](AGENTS.md)：Codex 持久开发规则。
- [START-HERE.md](START-HERE.md)：首个任务及操作顺序。
- [开发路线](docs/development/roadmap.md)、[任务清单](docs/development/backlog.yaml)、[POC矩阵](docs/development/poc-matrix.md)、[验收映射](docs/development/traceability.md)。
- [POC-00 环境与上游审计](docs/development/poc/POC-00/report.md)、[POC-01/02 执行计划](docs/development/poc/POC-01-POC-02-plan.md)。
- [POC-01 合成流录制与容器恢复](docs/development/poc/POC-01/report.md)、[POC-01 容器门禁](scripts/poc01_container_gate.sh)。
- [PRD](docs/product/PRD.md)、[UI/UX](docs/design/ui-ux.md)、[架构决策](docs/architecture/decisions.md)、[ADR](docs/adr/README.md)。
- [部署](docs/architecture/deployment.md)、[安全](docs/architecture/security.md)、[配置](docs/architecture/configuration.md)、[可观测性](docs/architecture/observability.md)、[测试](docs/development/testing.md)、[运行手册](docs/development/runbook.md)。
- `openapi.yaml`、`config/workflows/dags.yaml`、`config/runtime/`、`schemas/`、`prompts/` 是继承的接口与AI契约；`docs/architecture/database/` 为73表原始 DDL、字典、ER 与独立 runtime extension。

## 离线验证（不使用 API Key）
在仓库根目录使用 Python 环境：
```bash
python -m pip install -r requirements-contracts.txt
python scripts/validate_ai_contracts.py
python scripts/validate_runtime_contracts.py
python scripts/validate_final_design.py
```
`docs/development/validation.txt` 记录本轮实际运行结果。完整 OAS validator、SQL 执行和运行时集成测试不由这些 lint 替代。

另见 [契约批准状态](docs/development/contract-status.md) 与 [安全部署验收](docs/development/security-deployment-acceptance.md)。

## 部署模板
`compose.yaml`、`.env.example`、`deploy/`、`config/defaults.yaml` 是开发目标模板，依赖尚未实现的 backend 与 web 代码、lockfiles、迁移、角色授权及健康检查；现在不能 `docker compose up` 启动完整产品。默认 Fake provider、采集关闭、无付费调用、仅绑定 127.0.0.1。先完成 POC 与 foundation，再由 Codex 构建实际镜像。

最终轮已获用户确认；保留历史契约版本号及内容，不因文档 V1.0 而自动升级 API wire version 或数据库迁移版本。
