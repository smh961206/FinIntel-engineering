# FinIntel · 最终工程设计 V1.0

**这是已建立基础工程、但尚未实现完整产品的开发仓库。** PRD V1.2.8、UI/UX V1.1，
ARCH-01～84 全部确认。POC-00、POC-01 和 POC-02 已完成对应离线/容器门禁；
M0-01 已建立 `backend/`、`apps/web/`、锁文件、质量命令、SBOM、许可证清单、固定 SHA
的 CI 和独立镜像安全门禁；M0-02 已建立 80 张业务表 ORM、Alembic 迁移和真实 PG17
角色/不变量测试。当前四个 arm64 最终镜像为 0 Critical/0 High。业务 API、认证、真实平台、
AI 调用和产品 Worker 仍未实现，AMD64 仍未实际运行。

## 从这里开始
- [AGENTS.md](AGENTS.md)：Codex 持久开发规则。
- [START-HERE.md](START-HERE.md)：首个任务及操作顺序。
- [开发路线](docs/development/roadmap.md)、[任务清单](docs/development/backlog.yaml)、[POC矩阵](docs/development/poc-matrix.md)、[验收映射](docs/development/traceability.md)。
- [POC-00 环境与上游审计](docs/development/poc/POC-00/report.md)、[POC-01/02 执行计划](docs/development/poc/POC-01-POC-02-plan.md)。
- [POC-01 合成流录制与容器恢复](docs/development/poc/POC-01/report.md)、[POC-01 容器门禁](scripts/poc01_container_gate.sh)。
- [POC-03 阶段A/B真实平台结果](docs/development/poc/POC-03/report.md)、[ADR-015 平台采集无请求预算/白名单](docs/adr/ADR-015.md)、[ADR-016 直播房间绑定](docs/adr/ADR-016.md)、[ADR-023 抖音纯 HTTP 取流](docs/adr/ADR-023.md)、[直播房间绑定实施规格](docs/architecture/live-room-binding.md)、[Stage B1预算守卫历史证据](docs/development/poc/POC-03/stage-b1-report.md)、[阶段B能力矩阵](docs/development/poc/POC-03/evidence/stage-b/matrices/bilibili.capability-matrix.md)、[抖音矩阵](docs/development/poc/POC-03/evidence/stage-b/matrices/douyin.capability-matrix.md)。
- [M0-01 基础工程报告](docs/development/M0-01/report.md)、[供应链基线](docs/development/supply-chain/README.md)。
- [M0-02 数据库工程报告](docs/development/M0-02/report.md)、[DDL 逐项处置](docs/development/M0-02/ddl-remediation.md)。
- [PRD](docs/product/PRD.md)、[UI/UX](docs/design/ui-ux.md)、[架构决策](docs/architecture/decisions.md)、[ADR](docs/adr/README.md)。
- [B站多 P 视频与系列关系规格](docs/architecture/bilibili-video-parts.md)、[ADR-037](docs/adr/ADR-037.md)。
- [抖音跨视频 ID 的语义系列规格](docs/architecture/douyin-video-series.md)、[ADR-038](docs/adr/ADR-038.md)。
- [M2 多 P 与跨视频系列预实施包](docs/development/M2-preimplementation/README.md)：数据库迁移、OpenAPI/DTO、任务幂等与验收矩阵评审草案。
- [部署](docs/architecture/deployment.md)、[安全](docs/architecture/security.md)、[配置](docs/architecture/configuration.md)、[可观测性](docs/architecture/observability.md)、[测试](docs/development/testing.md)、[运行手册](docs/development/runbook.md)。
- `openapi.yaml`、`config/workflows/dags.yaml`、`config/runtime/`、`schemas/`、`prompts/` 是继承的接口与AI契约；`docs/architecture/database/` 保留 73 张基础表原始设计，并记录最终 80 张业务表、Runtime 修复与完整性触发器。

## 离线验证（不使用 API Key）
在仓库根目录使用锁定工具链：
```bash
make bootstrap
make check
make test-db
make supply-chain
make security-gate   # 使用当前完整扫描结果与策略
make release-check   # 构建、冒烟、完整扫描和最终门禁
```
`make check` 运行 Ruff、mypy strict、pytest、ESLint、Prettier、TypeScript、Vitest、
Python 构建、Vite 构建、OpenAPI、AI、运行时契约和设计检查。`make test-db` 另行执行真实 PostgreSQL 17
迁移、权限和数据库专项测试；两者不可互相替代。

若本机部署目录含 `secrets/` 或 `.env`，设计检查会拒绝该目录。保留本机文件，在独立目录检查 Git 已跟踪文件的工作区版本，避免 Vite 构建覆盖运行中的页面。以下命令使用已安装的前端依赖和本地 uv 缓存，不包含未跟踪的新文件。

```bash
(
  set -euo pipefail
  test -z "$(git ls-files -- .env secrets)"
  snapshot=$(mktemp -d)
  git ls-files -z | tar -cf - --null -T - | tar -xf - -C "$snapshot"
  ln -s "$PWD/apps/web/node_modules" "$snapshot/apps/web/node_modules"
  cd "$snapshot"
  UV_OFFLINE=1 npm_config_offline=true make check
)
```

另见 [契约批准状态](docs/development/contract-status.md) 与 [安全部署验收](docs/development/security-deployment-acceptance.md)。

## 部署模板
`compose.yaml`、`.env.example`、`deploy/`、`config/defaults.yaml` 仍包含后续任务入口；
backend/web/collector/maintenance 镜像已可在 arm64 构建和独立冒烟，但正式
migrate/recover 入口、正式 API、collector/worker/scheduler 与健康检查尚未完成，因此现在仍不能
`docker compose up` 启动完整产品。默认 Fake provider、采集关闭、无付费调用、仅绑定
127.0.0.1。

最终轮已获用户确认；保留历史契约版本号及内容，不因文档 V1.0 而自动升级 API wire version 或数据库迁移版本。
