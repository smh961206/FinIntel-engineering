# M0 最终整合与浏览器联合闭环报告

- 日期：2026-12-14，Asia/Shanghai
- 范围：linux/arm64 本地 Fake Compose、真实 PostgreSQL 17、Procrastinate 3.12.0、
  Nginx 与 Playwright Chromium
- 集成分支：`codex/m0-integration-closeout`
- 基线：`master` 的 `6256475`

## 1. 结论

M0 最终合并态通过离线、真实数据库、真实 Worker 和真实浏览器联合回归。本次没有合并
旧版 M0-06 或旧 M0-Final 的整棵历史树，而是：

1. 合并 `codex/m0-acceptance-closeout`，纳入 M0-02 角色与 SQL 注入证据、M0-03
   recover 失败阻断与强制容器重建持久化、M0-04 慢客户端/cursor/Snapshot 证据；
2. 从 `codex/m0-final-mainline-integration` 选择性移植 `f32e1ec` 的浏览器→Fake Agent
   闭环，并按当前 M0-05/M0-06 实现解决 Worker 与任务页冲突；
3. 在 Fake 模式使用固定模拟预算，正式模式继续使用配置预算；Worker 工厂仍允许测试
   显式注入 0 元预算验证等待行为；
4. 在当前合并态重新运行测试并生成证据，没有把旧分支的历史截图或日志当作本次通过。

## 2. 浏览器联合闭环

Fake-only `POST /api/v1/fake/ai-tasks` 仍要求正式 Session、CSRF 与 `Idempotency-Key`，
并通过正式 Task、Attempt、Outbox、Procrastinate、Worker、Lease/Fence、Prompt、Tool、
预算、Ledger、DocumentVersion 和 SSE 链路。

| 场景 | Task | Agent | 预算与结果 |
|---|---|---|---|
| `success` | `SUCCESS` | `VALIDATED` | 2 次预留、2 条 Ledger、3 个 Prompt 引用、1 次 ToolCall、1 个不可变 DocumentVersion；`real_supplier_spend=false` |
| `budget_exhausted` | `WAITING_BUDGET` | `WAITING_BUDGET` | 0 次预留、未越过预算闸门 |
| `unknown_cost` | `RETRY_WAITING` | `UNKNOWN_EXTERNAL` | 1 条 `unknown` 预留、0 条 Ledger，不自动释放或重试 |

机器结果见 `docs/development/M0-05/evidence/result.json`，过程日志见
`docs/development/M0-05/evidence/e2e.log`，截图见
`docs/development/M0-05/evidence/screenshots/06-agent-runtime-success.png` 和
`07-agent-budget-wait.png`。

## 3. 当前合并态验证

| 命令 | 退出码 | 实际结果 |
|---|---:|---|
| `make check` | 0 | 后端 67 passed、33 个真实 PG 用例按环境跳过；Web 11 passed；Ruff、格式、mypy strict、ESLint、Prettier、TypeScript、构建、4 组离线契约和生成类型漂移均通过 |
| `make test-db` | 0 | 真实 PG17，`m003_0001`、82 张业务表、13 项不变量通过 |
| `./scripts/test_m0_04.sh` | 0 | 69 passed、11 个 M0-06 预期跳过、2 deselected |
| `./scripts/m006_gate.sh` | 0 | Worker SIGKILL 1 passed；AI Runtime/PG17 11 passed |
| `make test-compose` | 0 | 六常驻服务、migrate/recover、Session/CSRF、任务/SSE、强制重建持久化、两类失败阻断及完整 Playwright 浏览器 E2E 通过 |

第一次联合 Compose 运行因 Fake 模式沿用 0 元配置预算而使成功场景停在
`WAITING_BUDGET`；修正 Fake/正式预算隔离后已完整重跑并通过。

## 4. 验收与限制

- M0-01～M0-06 保持 `passed`，范围仍为各自报告记录的 linux/arm64 本地 Fake/PG17 范围。
- POC-04 真实 DeepSeek 能力、质量、账单和限流，POC-07 真实搜索/金融数据，以及
  M1～M4 业务均未因本次集成通过。
- linux/amd64、远程 CI 和 72 小时运行未执行。
- 最终合并态已重跑供应链审计、许可证与 SBOM、四个 linux/arm64 镜像的 CycloneDX SBOM、
  完整 Docker Scout 扫描和 Security Gate；审计无已知漏洞，四镜像均为 0 Critical/0 High，
  未使用例外或 VEX 豁免。
- 无新增 Alembic Revision；回滚为撤销本次合并/移植提交，不涉及生产数据迁移。
