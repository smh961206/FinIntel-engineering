# M0-03/M0-04 最终集成报告

## 1. 结论

M0-04 已在包含 M0-03 和 POC-03 Stage B1 的最新主线基础上完成正式集成，并将主线任务
状态更新为 `passed`。本次没有重新实现已通过的 Task/Attempt 或 M0-03 安全模块，也没有
进入 M0-05、M0-06 或 M1 业务实现。

范围限定为 linux/arm64、本地 Fake 模式、真实 PostgreSQL 17、真实 Procrastinate Worker、
真实 Nginx 与 Docker Compose；没有真实平台、AI 或金融数据调用。

## 2. Git 集成

| 节点 | 提交 |
|---|---|
| M0-02 | `4b56806` |
| POC-03 Stage B1 | `a6ab275` |
| M0-03 | `56b3e30` |
| M0-04 独立分支 | `b893b3a` |
| M0-04 merge commit | `fce656a` |
| 最终集成提交 | 本报告所在提交 |

M0-04 merge commit 保留两条父历史；原 `codex/m0-04-task-runtime` 分支未改写。主线原有
POC-03 未提交并行文件全程留在原工作树，未执行 stash、reset 或覆盖。

共享冲突处理：

- `progress.yaml` 人工合并 M0-03、POC-03 B1 与 M0-04 状态。
- M0-03 `runtime.py` 重命名为 `app_runtime.py`，并更新 main、healthcheck、entrypoints
  与测试导入，解决与 M0-04 `runtime/` 包的导入歧义。

## 3. 正式入口与运行时

- Task 查询、Attempts、Cancel、Rerun、Snapshot 与 Stream 已在正式 FastAPI App 中挂载。
- M0-03 Session/CSRF、Host、Origin、forwarding headers 校验覆盖 Task API 与 Fake E2E
  harness。
- Worker、Scheduler、Recovery 从 M0-03 Fake 心跳占位替换为真实业务进程。
- Recovery 生成持久 completion marker；API/Worker/Scheduler 在其之前不能启动。
- SSE 每秒读取持久事件、每 0.5 秒校验 Session；Logout/撤销/自然过期会关闭已建立流。
- Snapshot storage 明确标记 `not_available_in_m0_04`，未伪造磁盘数据。

## 4. 真实 Compose E2E

通过 isolated Compose project、一次性 secrets/data 和真实 loopback Nginx（最终补充
门禁使用空闲端口 `127.0.0.1:18180`）：

| 场景 | 结果 |
|---|---|
| 六常驻服务 + migrate/recover | PASS |
| 本地 Session/CSRF | PASS |
| CSRF-protected Fake Task 创建 | PASS，202 |
| Outbox → Procrastinate job | PASS |
| Worker 执行与 Domain Event | PASS，8 个事件 |
| Task 最终查询 | SUCCESS |
| 同请求幂等 | 同一 Task ID |
| 同键异请求 | 409 `IDEMPOTENCY_CONFLICT` |
| Pause/Resume | WAITING_DEPENDENCY/paused → SUCCESS |
| Cancel | CANCELLED |
| Rerun | 新 Task ID，原历史保留 |
| Worker 容器 kill | Attempt LOST，安全 retry 后 SUCCESS，attempt_no=2 |
| SSE Last-Event-ID replay | PASS，事件 ID 连续 |
| Nginx SSE buffering | `X-Accel-Buffering: no`，首事件约 1.0 秒 |
| Cursor prune | `stream.reset: cursor_expired` |
| Event epoch rotate | `stream.reset: epoch_changed` |
| Logout | 已建立 SSE 关闭 |
| Session 自然过期 | 已建立 SSE 关闭 |
| 非法 Host | 421 |
| 跨 Origin | 403 |
| 缺失 CSRF | 422 |
| Secret/密码日志泄漏 | 未发现 |

机器证据：[compose-e2e.json](evidence/compose-e2e.json) 和
[compose-gate.txt](../M0-03/evidence/compose-gate.txt)。

## 5. 回归结果

| 门禁 | 结果 |
|---|---|
| `make check` | PASS；Python 67 passed/33 DB integration skipped，web 11 passed，构建与 4 组契约通过 |
| `make test-db` | PASS；m003_0001、82 表、13 个真实 PG17 不变量 |
| M0-04 原范围 | PASS；69 passed，11 expected M0-06 skip，2 deselected M0-03-only nodes |
| `make test-compose` | PASS；8 服务角色、Session、任务、SSE、恢复、强制重建持久化及 migrate/recover 失败阻断 |
| `make supply-chain` | PASS；pip-audit、许可证、SBOM |
| `make image-sbom` | PASS；四个 arm64 镜像 |
| `make smoke-images` | PASS |
| `make smoke-media` | PASS |
| `make scan-images` | PASS；完整未过滤 SARIF |
| `make security-gate` | PASS；四镜像 0 Critical/0 High |

最终安全门禁：`proposed_exceptions=0`、`approved_exceptions_used=0`、
`vex_statements_applied=0`。完整编号和哈希见
[安全门禁结果](../../supply-chain/reports/security-gate-result.json) 与
[扫描清单](../../supply-chain/reports/image-scans/current/scan-manifest.json)。

## 6. 验收映射

| ID | 结果 | 关键证据 |
|---|---|---|
| DB-06 | PASS | real PG17 outbox crash windows、lost job、Procrastinate succeeded |
| DB-07 | PASS | commit order、rollback、prune/disconnect、epoch reset |
| FLOW-02 | PASS | precommit/postcommit/defer-ack/lost-job |
| FLOW-03 | PASS | Worker container kill、LOST、fence、old result rejection |
| FLOW-11 | PASS | concurrent commit order、同事务多事件、rollback gap |
| FLOW-12 | PASS | Nginx SSE、Last-Event-ID、heartbeat、慢客户端、cursor ahead、unknown schema、cursor/epoch reset、Snapshot 水位 |
| DEP-02/03 | PASS | M0-03 Compose 全量回归继续通过 |
| SEC-01/02/09 | PASS | Session、CSRF、Host/Origin、SSE invalidation、日志脱敏 |

## 7. 迁移与回滚

- 本次集成没有新增数据库迁移；最新 revision 仍为 M0-03 `m003_0001`。
- M0-04 merge commit 和最终集成提交可独立回退。
- 未 push；推荐先评审后以普通 fast-forward 或 no-ff merge 合入 master。
- 若未来已发布后需要撤销，使用普通 `git revert` 回退集成提交；禁止 reset 他人主线历史。
- 原 M0-04 分支和 merge commit 均保留，可对照专项证据。

## 8. 未验证与风险

- linux/amd64 构建、运行、浏览器 sandbox 和扫描未验证。
- 远程 GitHub Actions 未运行。
- 72 小时 soak 未运行。
- 前端原生 EventSource/浏览器自动化属于 M0-05；本次使用真实 HTTP streaming client
  经 Nginx 验证协议。
- Snapshot Creator/LiveSession/storage 聚合仍等待后续业务模块。
- 未知外部副作用只做安全 hold，真实供应商对账仍属于 M0-06。

## 9. 统一 master 基线复验

`codex/m0-04-integration` 的最终提交 `a097806` 已经通过 `0df7081` 进入 master。
2026-12-14 在 `ae75219` 之后的统一基线上执行 `git merge --ff-only
codex/m0-04-integration`，结果为 `Already up to date`，没有重写或新增 M0-04 合并历史。

统一基线重新执行了 `make check`、`make test-db`、`make test-compose`、M0-04 专项、
POC-03 Stage B1 专项、三组离线契约、Compose 配置、四镜像构建和 Security Gate，全部
通过。M0-04 真实 PG17/Procrastinate 套件仍为 `42 passed, 2 deselected`，四镜像
linux/arm64 Security Gate 为 0 Critical、0 High。完整拓扑和结果见
`docs/development/unified-baseline-2026-12-14.md`。
