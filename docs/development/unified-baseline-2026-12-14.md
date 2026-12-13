# FinIntel 统一工程基线归档

- 日期：2026-12-14（Asia/Shanghai）
- 统一基线前 HEAD：`ae75219`
- ADR-015 正式归档提交：`20098f7`
- 统一基线提交：本文件所在提交
- 状态：M0-03、M0-04 与 POC-03 Stage B1 已进入同一条 master 历史
- POC-03 整体状态：`IN_PROGRESS`
- 真实平台访问：无
- 付费 AI 调用：无

## 1. Git 拓扑

| 节点 | 提交 |
|---|---|
| POC-03 Stage B1 | `a6ab275` |
| M0-03 | `56b3e30` |
| M0-04 Task Runtime | `b893b3a` |
| M0-04/M0-03 集成 merge | `fce656a` |
| M0-04 最终集成 | `a097806` |
| POC-03 Stage B2 证据 | `f9acc0b`、`5b6dc82` |
| master 合并 POC-03 与 M0-04 | `0df7081` |
| POC-03 B1 架构归档 | `ae75219` |

实际检查结果：

- `56b3e30` 的父提交是 `a6ab275`，M0-03 已包含 POC-03 Stage B1。
- `fce656a` 将 `56b3e30` 与 M0-04 `b893b3a` 合并为两条父历史。
- `0df7081` 将 POC-03 主线 `5b6dc82` 与 M0-04 最终集成 `a097806` 合并。
- `codex/m0-04-integration` 指向 `a097806`，且已是 `master` 的祖先。
- 本任务执行 `git merge --ff-only codex/m0-04-integration`，结果为
  `Already up to date`；无需新增合并提交。

## 2. ADR-015 正式归档

- 正式决策：`docs/adr/ADR-015.md`
- 状态：`accepted`
- 批准：用户，2026-12-14
- 历史提案：`docs/development/poc/POC-03/adr-015-proposal.md`，保留为归档背景

正式约束包括：平台采集不设请求准入预算、媒体字节配额或 CDN 主机白名单；POC-03
Stage B2/B3 共用一份授权信封；正式产品使用基于监控目标和平台凭证的持续授权。重试、
重定向、deadline、跨 origin 凭证隔离、公共地址、媒体安全和 FFmpeg 出口仍受保护。

历史真实预算 FAIL 永久保留：

- B站：`777/300`
- 抖音：`574/300`

ADR-015 不批准新的真实平台访问额度。Stage B2/B3 当前等待一份新的共同授权信封。

## 3. 回归结果

| 门禁 | 结果 |
|---|---|
| `make check` | PASS；Python 41 passed/21 skipped，web 1 passed，构建和 3 组契约通过 |
| `make test-db` | PASS；m003_0001、82 张业务表、Procrastinate schema、12 个不变量 |
| `make test-compose` | PASS；六常驻两一次性角色、Session/CSRF、Task/Outbox/SSE/恢复/持久卷 |
| M0-04 专项 | PASS；真实 PG17/Procrastinate `42 passed, 2 deselected` |
| POC-03 B1 Host | PASS；Ruff、format、mypy strict、`53 passed, 5 skipped, 15 subtests` |
| POC-03 B1 容器 | PASS；`network=none`、Chromium sandbox、`58 passed, 15 subtests` |
| POC-03 跨容器预算 | PASS；`allowed=1`、`denied=15`、`server_hits=300` |
| POC-03 共同授权信封离线门禁 | PASS；Ruff/format/mypy、`66 passed, 5 skipped, 15 subtests`、合成媒体 PASS |
| 三组离线契约 | PASS；AI、Runtime、Final Design 全部通过 |
| Compose 配置 | PASS；使用隔离临时密钥完成解析 |
| 四镜像构建 | PASS；linux/arm64 backend、collector、web、maintenance |
| Docker Scout Security Gate | PASS；4 镜像 0 Critical、0 High，0 例外、0 VEX |

ADR 检查已改为基于正式文件、索引链接、README 状态及 progress 引用自动发现，不依赖固定
ADR 数量。当前登记 15 个 ADR，ARCH-01～84 仍为 84 个 confirmed、0 proposed。

POC-03 的最终重跑原始摘要、隔离容器日志、跨容器预算结果及首次失败的保留证据位于
`docs/development/poc/POC-03/evidence/unified-baseline/`。M0-03/M0-04 的 Compose、
数据库、SSE 和故障注入原始证据已按本轮执行结果刷新并重建哈希清单。

## 4. 故障与处置记录

1. POC-03 首次容器回归中，撤销与在途媒体块检查存在合法分类竞争。测试原先只接受
   `guard_closed`，实际也可能得到更具体的 `authorization_revoked`。测试已允许两种合法
   终止原因，守卫逻辑未放宽；重跑后 `58 passed`。
2. 首次镜像扫描时，共享 Docker 守护进程中的 collector 标签被并行 Compose 任务替换，
   导致 Scout 引用的旧 image ID 消失。未停止或修改并行工作树；待其结束后重建四镜像并
   立即复扫，最终 Security Gate 通过。
3. 并行任务曾在共享 Docker 中运行独立 `finintel-m003-*` 栈。该资源不属于本任务，
   未强制停止或删除。

## 5. 遗留门禁

- POC-03 仍需一份共同授权下的 B2/B3 真实复测，包括 B站真实媒体、分 P、字幕、抖音
  图文/文章、增量游标和授权失效恢复；整体不得标记 PASSED。
- 不批准任何新的平台目标、请求额度、媒体字节、测试时长或授权复用。
- linux/amd64 构建、运行、浏览器 sandbox 和扫描仍未验证。
- 72 小时长跑、磁盘写满、Spool 容量与长期背压、linux/amd64 和真实平台协议兼容仍由
  M5-03/M5-04 及相关 POC 门禁承担。
- 官方 OpenAPI 外部验证、生成 TypeScript 客户端和浏览器 EventSource 自动化仍属 M0-05。
- 未运行远程 GitHub Actions，未实现 M1/M2，未自动 push。

## 6. 回滚

本次统一基线不新增数据库迁移或正式业务表。应用和文档可作为一个普通提交整体回退；
ADR-015 状态回退必须重新经过用户决策和 ADR 流程。不得通过 `reset --hard`、force push
或覆盖其他 worktree 改写历史。
