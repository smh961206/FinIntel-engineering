# FLOW 专项验证 V0.6

以下为验收要求。原始 FLOW 清单保留，已执行范围按[任务进度与证据](../development/progress.yaml)核对。继承 CAP-01～12、DB-01～12、AI-01～14 及队列与检索 POC。离线结构检查不能代替真实验收。

| ID | 场景 | 通过条件 |
|---|---|---|
| FLOW-01 | 空库 + 迁移/Procrastinate | PG17+pgvector、业务扩展、队列迁移均成功；版本回滚策略明确 |
| FLOW-02 | outbox 崩溃三窗口 | T1 前、defer 后标记前、标记后 job 丢失；最终可执行，无重复产物 |
| FLOW-03 | attempt lease/fence | kill worker、旧 heartbeat/迟到结果；旧 worker 不能发布 |
| FLOW-04 | 5路实时录制/ASR | 录制独立、队列资源隔离、P95 目标90s条件可测；故障无静默丢稿 |
| FLOW-05 | DAG fanout/fanin | 多P、空可选、迟到分片、缺口、依赖失败；不无限等待，不伪装完成 |
| FLOW-06 | 并发预算/unknown | 日月原子预留、请求可能已发不盲目重试，恢复对账 |
| FLOW-07 | cancel/pause/rerun | 控制与写入竞态，历史保留，已发费用结算，录制不受影响 |
| FLOW-08 | occurrence | 双 Scheduler、重启、错过日报周报、改时区/配置，唯一 occurrence |
| FLOW-09 | REST contract | OpenAPI正式校验、代码生成、前端 mock、实际 FastAPI schema/DTO 兼容 |
| FLOW-10 | 幂等与版本冲突 | 同键重放同响应、异请求409、并发人工修订412、按账号独立启停直播监控及兼容切换 |
| FLOW-11 | SSE commit ordering | 两事务反序提交、rollback、多个事件同事务；无跳过已提交事件 |
| FLOW-12 | SSE replay/reset | 断网、慢客户端、prune、恢复 epoch、unknown schema，快照一致 |
| FLOW-13 | 媒体访问与清理 | Range/HLS、reader hold、共享引用、路径校验、410 |
| FLOW-14 | 安全 | cookie/CSRF/Host/Origin、凭证脱敏、API 访问权限、prompt injection |
| FLOW-15 | 限流/公平/背压 | provider quota跨进程、研究不饿死、批任务老化、Retry-After |
| FLOW-16 | 72小时与恢复演练 | 容器重启、备份恢复、任务/事件/未知费用一致性，运行指标记录 |
| FLOW-17 | 直播房间绑定与取流 | 按[绑定与取流规格](live-room-binding-v2.md)分别验证 B站房间归属和播放探测、抖音 UID 初次发现与换绑、已核验房间每轮优先 enter 和慢响应并行 UID。检查异常不得清空绑定，单场标识不得长期复用，未核验的手填值不能直接录制。授权浏览器与受控直连分别验收 |

故障注入记录故障时点、外部副作用、业务事实、恢复动作与验收断言。运行 `backend/.venv/bin/python scripts/validate_runtime_contracts.py` 校验契约内部引用、操作 ID、路径参数、DAG、状态、事件等静态规则。正式 OpenAPI 验证、数据库迁移、并发、浏览器及真实供应商验收另行记录。场景见 [runtime-scenarios.yaml](../../tests/contracts/runtime-scenarios.yaml)。

## M0-04 实际结果

在一次性 PostgreSQL 17、Procrastinate 3.12.0 和真实独立 Worker 进程中：

- FLOW-02：T1 前、T1 后、defer 后标记前、已标记 job 丢失四个故障窗均恢复，最终业务结果不重复。
- FLOW-03：Worker SIGKILL 后 Attempt 转 LOST；lease/fence 验证拒绝旧结果；未知外部副作用不自动重试。
- DB-06：Outbox、队列 job 与业务 Task 一致性通过。
- DB-07 / FLOW-11：并发事务提交序、rollback 游标和重连 replay 通过。
- FLOW-12：HTTP SSE 断线、Last-Event-ID、心跳、慢客户端隔离、prune 后 cursor reset、
  epoch 变化 reset、cursor ahead、unknown schema reset 和 Snapshot 水位一致通过。

证据见 `docs/development/M0-04/evidence/`。FLOW-04～10、13～16 仍未因本任务自动通过；
正式 OAS validator 与浏览器 SSE E2E 已由 M0-05 完成；72 小时及 linux/amd64 仍待后续任务。

## Worker 发布及续接增量验收

[M1-14](../development/M1-14.md) 在 FLOW-02、03、06、15 基础上另验运行中丢派发与补建、实例排空和中断接管、已结算断点复用、费用未知冻结与积压追赶。按同一业务输入核对连续中断前后所有 Attempt、派发代次、产物及账本。持续到件场景须分别追踪期初、期内两组可运行任务。既有 M0 结果仅适用于其原场景。
