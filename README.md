# FinIntel

本地单用户财经内容工作台。当前优先验收双平台直播录制、转写校对、时间轴、下播总结和回放。任务诊断、站内巡检、外部服务和提示词工程已有实现，正式验收按任务分别记录。作品、音画联合分析、知识库和原生移动端见[开发路线](docs/development/roadmap.md)。

## 从这里开始

- **接手开发**　[仓库规则](AGENTS.md) · [按任务查上下文](START-HERE.md) · [依赖](docs/development/backlog.yaml) · [进度与证据](docs/development/progress.yaml)
- **核对现状**　[页面和处理阶段](docs/design/web-current.md) · [接口和版本](docs/development/contract-status.md) · [验收映射](docs/development/traceability.md) · [POC 矩阵](docs/development/poc-matrix.md)
- **设计和规划**　[需求](docs/product/PRD.md) · [交互](docs/design/ui-ux.md) · [移动端](docs/product/mobile.md) · [架构修订](docs/architecture/decisions.md) · [ADR 索引](docs/adr/README.md)
- **运行与追溯**　[配置](docs/architecture/configuration.md) · [安全](docs/architecture/security.md) · [运行手册](docs/development/runbook.md) · [测试](docs/development/testing.md) · [历史证据](docs/history/README.md)

## 本地验证

用 `make bootstrap` 安装锁定依赖。常规 `make check` 包含 Python 与 Web 静态检查、测试、构建和契约检查。涉及本机浏览器时遵守[浏览器测试规则](AGENTS.md#macos-本机浏览器测试)。`make test-db` 单独使用 PostgreSQL 17。`make supply-chain`、`make security-gate` 和 `make release-check` 涉及额外工具、扫描或镜像资源，按[发布验收](docs/development/security-deployment-acceptance.md)分别执行。

若本机部署目录含 `secrets/` 或 `.env`，设计检查会拒绝该目录。保留本机文件，在独立目录检查 Git 已跟踪文件的工作区版本，避免 Vite 构建覆盖运行中的页面。以下示例适用于已将本轮新增、删除文件核对并纳入索引的工作区，包含已跟踪文件的未暂存修改。依赖本地 uv 缓存和已安装的前端依赖。

```bash
(
  set -euo pipefail
  test -z "$(git ls-files -- .env secrets data)"
  test -z "$(git ls-files --deleted)"
  snapshot=$(mktemp -d)
  git ls-files -z | tar -cf - --null -T - | tar -xf - -C "$snapshot"
  ln -s "$PWD/apps/web/node_modules" "$snapshot/apps/web/node_modules"
  cd "$snapshot"
  UV_OFFLINE=1 npm_config_offline=true make check
)
```

## 部署与运行
本地 Compose 包含 PG17、迁移与恢复入口、API、Collector、Worker、批处理 Worker、Scheduler
和 Web。录制独立于 AI；正式外部服务读取已发布配置。已有受控部署记录，实际运行版本以目标实例为准。
按 [部署规范](docs/architecture/deployment.md) 和 [录制保护门禁](AGENTS.md#开发测试部署保护强制)
先只读核对直播、监控、录制和租约，再按授权范围更新必要服务。不得整栈重建绕过保护。
离线验证默认使用 Fake、临时数据库与隔离目录；真实平台、付费调用及部署需要相应授权。
