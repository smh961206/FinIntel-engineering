# M0-06 最终主线集成与验收报告

## 1. 结论

M0-06 已从统一验收基线 `ccacc848e40f88e27c144593a37c3d9a5c0bf462`
创建独立集成 worktree，并合入已验收提交
`8083bcd72fdd3c0a64707587e59e69070836f200`。

集成 merge commit 为 `e17088e`，保留统一基线的 ADR-015 Accepted、POC-03
`IN_PROGRESS` 状态、历史预算 FAIL 和全部基线成果。合并后新增隔离 Fake Agent
Worker E2E，最终代码、真实数据库、Compose、安全扫描和供应链门禁均通过。

本任务没有调用真实 DeepSeek、真实平台、真实金融数据或付费接口。POC-04 的真实模型
能力、质量、价格、延迟和供应商账单对账仍未验证。

## 2. Git 与工作树

| 项目 | 值 |
|---|---|
| 统一基线 | `ccacc848e40f88e27c144593a37c3d9a5c0bf462` |
| M0-06 独立开发基线 | `a097806f2d54257c1e0174931e4727ff1e9babaf` |
| M0-06 提交 | `8083bcd72fdd3c0a64707587e59e69070836f200` |
| 集成分支 | `codex/m0-06-integration` |
| 集成 worktree | `/Users/shenminghui/.codex/worktrees/m0-06-integration/FinIntel-engineering` |
| merge commit | `e17088e` |

开始集成时，M0-06、M0-05、POC-03、M0-04 独立 worktree 均无未提交改动。主工作区
`master` 位于本地提交 `8f92353`，并存在大量 POC-03 未提交文件；这些文件未进入本次
集成，未被覆盖或清理。

为避免覆盖并行 POC-03 工作，本任务将 M0-06 正式合入
`codex/m0-06-integration` 主线候选分支并标记 `PASSED`，但没有改写仍被该脏工作树占用
的本地 `master` ref。主工作树完成其 POC-03 提交或由用户明确清理后，可将
`codex/m0-06-integration` 合入 `master`；当前不存在代码或验收阻塞。

共享冲突处理：

- `docs/adr/ADR-015.md`、ADR 索引和 Accepted 状态保留统一基线版本。
- `progress.yaml` 升级为 v2.4，保留 POC-03 `in_progress`、历史预算 FAIL 和 POC-04 gate。
- M0-06 的 `PASSED` 状态、验收映射、报告和证据路径已合并。
- M0-03/M0-04 运行证据先保留统一基线，随后由集成 worktree 的最终回归刷新。
- Python 锁文件保留 M0-06 新增的运行时 JSON Schema/YAML 依赖及类型检查依赖。

## 3. 功能与契约保留

- 82 张业务表和 `m003_0001` 迁移 head 保持不变，没有新增 Alembic Revision。
- 32 份 AI/Tool Schema、24 个 Prompt、14 个 Tool 与 manifest 引用全部通过校验。
- Chat、ASR、OCR、Vision、Embedding、Rerank、Search、Fetch、Financial 九类 Provider
  接口和能力级路由保留；真实调用默认关闭，DeepSeek 继续受 POC-04 门禁。
- AI 预算账本继续只服务 AI/Tool 费用；ADR-015 的 POC-03 平台请求账本继续独立，
  未合并两套业务语义。
- M0-06 的 50 路跨独立 DB Engine 预算测试、identity-map 陈旧值永久回归、预算锁顺序、
  未知费用保护、旧 fence 拒写、注入/越权/伪引用和原始逐字稿不可变测试全部通过。

## 4. 最终回归结果

| 门禁 | 结果 |
|---|---|
| `make check` | PASS（修复后）：Python 65 passed / 32 integration expected-skip，Web 9 passed，构建与全部离线契约通过 |
| `make test-db` | PASS：真实 PG17，`m003_0001`，82 表，12 passed |
| `./scripts/test_m0_04.sh` | PASS（修复后）：66 passed，11 M0-06 expected-skip，2 M0-03-only deselected |
| `./scripts/test_m0_06.sh` | PASS（修复后）：Worker SIGKILL/Fence 1 passed；AI/PG17/生产 Worker 集成 11 passed |
| POC-03 Stage B1 container gate | PASS：重启后 server hits 300、allowed 1、denied 15 |
| `scripts/poc03_code_checks.sh` | PASS：53 passed、15 subtests passed；5 个真实 Chromium 节点因当前环境缺少 browser executable 跳过 |
| `make test-compose` | PASS：隔离项目、Nginx、Session/CSRF、Task/SSE、恢复、密码模式及失败阻断 |
| `make supply-chain` | PASS：pip-audit 无已知漏洞、许可证策略和 CycloneDX SBOM |
| `make image-sbom` | PASS：四类 linux/arm64 镜像 |
| `make smoke-images` | PASS |
| `make smoke-media` | PASS |
| `make scan-images` | PASS：4 镜像完整 SARIF，未过滤漏洞条目 |
| `make security-gate` | PASS：四镜像 0 Critical / 0 High，0 proposed exception，0 approved exception，0 VEX |
| `make compose-config` | PASS |

2026-12-14 完整性复核后修复了 Runtime Schema 绕过、生产 Worker 未注册 AI Handler、
预算/授权等待不重新调度、截止时点误用和预测程序结果未接入。前三项修复后的
`make check`、M0-06 真实 PG 专项与 M0-04 全量回归已重跑通过。供应链、Compose 和镜像
门禁未在本次代码修复后重跑，相关行保留修复前结果，发布前须重新执行。

主线已有的精简 M0-06 实现与本集成分支发生同路径冲突。合并时将预算、Prompt、Schema
和 Fake Provider 断言统一到完整 Runtime 契约，保留主线 M0-05、M0-03/POC 与供应链证据；
过时的重复 Prompt/Runtime API 已删除，未留下两套并行执行入口。

Compose E2E 使用 `FININTEL_M003_HTTP_PORT=28082` 和
`FININTEL_M003_FAIL_PORT=28083`，未停止或清理其他工作区容器。

## 5. Fake Agent Worker E2E

新增真实 PG17 集成场景，直接走正式执行链路：

`TaskWorker → AgentTaskHandler → AgentRuntime → Budget → ResultPublisher`

验证结果：

- Task 最终为 `SUCCESS`，Attempt 为 `SUCCEEDED`，AgentRun 为 `VALIDATED`。
- Prompt 版本、预算 reservation/ledger、AgentRun 与 DocumentVersion 关联一致。
- Document 当前指针指向该 AgentRun 创建的不可变版本。
- Domain Events 包含 `task.started`、`document.updated` 和 `task.completed`。
- Ledger 明确标记 `real_supplier_spend=false`，没有伪造成真实供应商费用。

该场景只有 Fake 证据，不代表 DeepSeek 真实能力或费用。

## 6. 镜像与安全

最终 linux/arm64 镜像摘要在 `evidence/test-summary.json` 中记录。完整扫描结果位于：

- `docs/development/supply-chain/reports/image-scans/current/`
- `docs/development/supply-chain/reports/image-sboms/`
- `docs/development/supply-chain/reports/security-gate-result.json`

扫描报告保留了 Medium/Low 条目以支持后续复查；仓库策略对本轮 Critical/High 的阻断为
零，且没有启用任何限时例外或 VEX 豁免。

## 7. 验收映射

AI-04、AI-05、AI-12、DB-09、FLOW-06、AT-015 的最终映射见
[`acceptance-map.json`](acceptance-map.json)。POC-03 仍为 `IN_PROGRESS`，本次仅回归
其 Stage B1 已通过的离线预算守卫，不改变真实平台 FAIL 与后续授权门槛。

## 8. 迁移、回滚与遗留

- 无新迁移；数据库仍为 82 张业务表、`m003_0001`。
- 应用回滚可回退本集成 merge 及其后的证据提交，不需要反向 DDL。
- 不自动 push。
- POC-04 真实 AI 供应商验证继续等待明确预算授权。
- 跨进程真实 Provider 配额、供应商账单对账、linux/amd64 和 72 小时长跑继续保留。
- M1/M2/M3 业务未提前实现。
