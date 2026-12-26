# FinIntel · 最终工程设计 V1.0

**当前阶段（2026-12-25）：M1 直播链路开发与验收。** ARCH-01～84 已确认。
M0 基础工程、M1-01 博主与双平台授权、M3-00 提示词集中管理，以及 POC-00～07 已在各自范围通过。
直播录制、实时 ASR 与校对、工作台、外部服务管理、下播整场总结、任务诊断和 Prompt IDE
已有实现，仍在验收。M1-05 等待 M1-02 正式通过；POC-08 音画联合分析、M2 作品、
后续财经智能、研究、移动端及 M5 全量发布仍有独立门槛。

接手时先查 [任务依赖](docs/development/backlog.yaml) 和 [实际证据](docs/development/progress.yaml)，
再按 [ADR-168](docs/adr/ADR-168.md) 优先推进直播闭环。提交、部署、单项测试和正式验收分别记录。

[当前 Web 入口与处理阶段](docs/design/web-current.md)列出已接入页面、规划占位、直播阅读页签、提示词和任务筛选。涉及这些定义的改动按[回归说明](docs/development/testing.md#代码与现行文档一致性)同步。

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
- `openapi.yaml`、`config/workflows/dags.yaml`、`config/runtime/`、`schemas/`、`prompts/` 保存接口、工作流、运行时和 AI 契约。[数据库设计](docs/architecture/database/runtime-extension-status.md)记录 M0-02 从 73 张基础表扩展至 80 张业务表的历史基线。当前迁移链见 [Alembic 版本目录](backend/alembic/versions/)，应用要求的迁移版本和业务表数量见 [app_runtime.py](backend/src/finintel/app_runtime.py)。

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

## 部署与运行
本地 Compose 包含 PG17、迁移与恢复入口、API、Collector、Worker、批处理 Worker、Scheduler
和 Web。录制独立于 AI；正式外部服务读取已发布配置。已有受控部署记录，实际运行版本以目标实例为准。
按 [部署规范](docs/architecture/deployment.md) 和 [录制保护门禁](AGENTS.md#开发测试部署保护强制)
先只读核对直播、监控、录制和租约，再按授权范围更新必要服务。不得整栈重建绕过保护。
离线验证默认使用 Fake、临时数据库与隔离目录；真实平台、付费调用及部署需要相应授权。

最终轮已获用户确认；保留历史契约版本号及内容，不因文档 V1.0 而自动升级 API wire version 或数据库迁移版本。
