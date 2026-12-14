# M0-04 任务运行时与 SSE 骨架验收报告

## 1. 基线与范围

- 基线提交：`4b56806 feat(database): [M0-02] add formal ORM migrations and security gates`
- 独立分支：`codex/m0-04-task-runtime`
- 任务：M0-04 正式任务运行时与 SSE 骨架
- 验收：DB-06、DB-07、FLOW-02、FLOW-03、FLOW-11、FLOW-12
- 不调用真实外部接口，不实施 M0-06 完整 AI Runtime 或 M1 业务。

## 2. 实现结果

### 2.1 Task / Attempt 与持久投递

- `TaskRuntime` 实现 11 状态业务状态机，不把 Procrastinate 状态当业务状态。
- Task 创建、Dispatch Generation、Outbox 和领域事件在同一 PostgreSQL 事务提交。
- `TaskDispatchGeneration` 只追加；队列 job payload 固定为
  `{task_id, dispatch_generation}`。
- Outbox Dispatcher 采用 `FOR UPDATE SKIP LOCKED`、短租约、defer 后按 lease token
  标记；支持 defer 成功但标记前崩溃、job 丢失后新 generation 重建。
- Worker 短事务认领任务，检查 generation、依赖、控制位、`available_at` 和资源边界；
  重复消息安全 no-op。

### 2.2 Lease、Heartbeat 与 Fence

- 每个 Attempt 在 Task 行锁下分配单调 fence；同一 Task 只允许一个 RUNNING Attempt。
- Heartbeat 与最终晋升均使用数据库时间验证 lease、fence、generation、控制位。
- 旧 Worker 心跳不能复活 LOST Attempt；旧结果、lease 过期结果和取消后的结果均拒绝晋升。
- Recovery Manager 将过期 Attempt 标为 LOST；只有确认无外部副作用的任务才自动安全重试。
  未知外部副作用保持 `RETRY_WAITING` + `unknown_external_side_effect`，调度器不会投递。

### 2.3 业务控制与动态 DAG

- 实现业务重试、暂停、恢复、取消和显式重跑；重跑创建新 Task ID 并保留原任务。
- 业务重试最多 4 个 Attempt，延迟 5/30/120 秒候选并带确定性抖动；等待期不占 Worker。
- 从批准的 14 类 DAG 配置加载 116 个节点，校验 8 个队列引用和全图无环。
- 动态 fan-out 先持久化完整 child 集合，再建立显式 Barrier 成员关系。
- 实现 `success`、`terminal_available`、`finally`：
  - `success` 只接受全部 SUCCESS；
  - `terminal_available` 在失败/部分结果时必须已有显式 coverage/missing manifest；
  - `finally` 在上游全部终态时运行补偿任务。
- 空 optional fan-out 生成显式 no-op SUCCESS；必选空集合直接报错。

### 2.4 Domain Events 与 SSE

- 32 个事件 topic 使用版本化 `schema_version: "1"` payload 校验。
- 业务事务最后锁 singleton `event_cursor`，分配连续 event ID；rollback 不留下游标洞。
- `/snapshot` 在 PostgreSQL REPEATABLE READ 读事务中返回 epoch、cursor 和活动任务。
- `/stream` 实现 `Last-Event-ID` 优先、批量 replay、15 秒 comment heartbeat、
  `retry: 3000`、慢客户端断开后重放，以及无 id 的 `stream.reset`：
  `cursor_expired`、`epoch_changed`、`cursor_ahead`、`schema_unsupported`。
- SSE 帧的 `id` 与 JSON 内 `event_id` 均为十进制字符串；排序只使用提交序 event ID。

### 2.5 API 与进程入口

- 新增 Task 查询、Attempt 查询、取消和重跑 Router；路径、operation ID、响应状态和
  CSRF/Idempotency header 与正式 OpenAPI 的 M0-04 子集对齐。
- 重跑幂等键重放返回同一 Task；同键不同请求返回 `IDEMPOTENCY_CONFLICT`。
- 新增 Worker、Scheduler、Recovery 命令入口和测试用故障注入命令。
- API Router 对 Session/CSRF 依赖采用 fail-closed 的显式注入；未修改 M0-03 的
  `main.py`、认证和 Compose 文件。

## 3. 真实验证环境

- PostgreSQL：`pgvector/pgvector:pg17@sha256:5b07d56d...`，一次性真实容器。
- Procrastinate：`3.12.0`，官方迁移。
- Python：`3.12.12`。
- 迁移：`m002_0008`；80 张业务表；`vector 1.0.0`、`pg_trgm 1.6`。
- 角色：`finintel_owner`、`finintel_app`、`finintel_backup` 最小权限。
- Worker：真实独立 Python 进程，真实 PostgreSQL job 表，无 mock queue。

## 4. 测试命令与结果

| 检查 | 命令 | 结果 |
|---|---|---|
| 真实 PG17 全套 | `./scripts/test_m0_04.sh` | **69 passed，11 expected M0-06 skip，2 deselected**，退出码 0 |
| Ruff | `ruff check .` + `ruff format --check .` | 通过，117 文件格式一致 |
| mypy strict | `mypy src tests` | 通过，106 源文件 |
| 后端离线 pytest | `pytest -q`（无 DB DSN） | 67 passed，33 integration skipped |
| 后端构建 | `uv build --out-dir /tmp/finintel-m004-dist` | wheel + sdist 成功 |
| 离线契约 | 四个 `scripts/validate_*.py` 与生成类型漂移检查 | 通过 |

真实 PG 套件同时运行 M0-02/M0-03 的 13 个不变量测试，因此没有忽略已复用事务原语。

## 5. 故障注入与协议证据

- `outbox-fault-injection.json`：T1 提交前 SIGKILL、提交后崩溃、defer 后标记前 SIGKILL、
  已标记 job 丢失；最终均恢复且业务产物不重复。
- `worker-sigkill.json`：真实 Worker 被 SIGKILL；Attempt 进入 LOST，Task 仅因无外部
  副作用进入安全 RETRY_WAITING。
- `lease-fence-recovery.json`：租约过期的旧 Worker 结果被拒绝；安全任务 generation
  提升到 2；未知副作用任务保持 generation 1 且不自动投递。
- `business-controls.json`：重试 4 次后 FAILED、暂停/恢复成功、取消终态 CANCELLED、
  重跑生成新 Task ID。
- `dag-semantics.json`：`success` 阻断失败上游依赖，`terminal_available` fan-in 成功，
  `finally` 补偿任务在上游失败后仍执行一次。
- `worker-slot.json`：concurrency=1 时依赖任务在释放前没有 Procrastinate job，不占
  Worker 执行槽。
- `sse-protocol.json`：实际 HTTP SSE 帧、断线重放、Last-Event-ID 覆盖、心跳、
  cursor ahead、unknown schema、慢客户端隔离、快照水位一致、cursor prune reset 和
  epoch reset。
- `commit-order.json`：后开始的工作先提交、rollback、同一事务两个事件；event ID
  连续且只反映提交顺序。

完整标准输出见 `evidence/runtime-integration.txt`。

## 6. 数据库与回滚影响

- 未新增 Alembic Revision。
- 未新增业务表、队列表或 DAG 表。
- 数据库仅使用 M0-02 已批准列/表；部署回滚可回退 M0-04 应用提交，无需反向 DDL。
- Procrastinate schema 仍由官方迁移独立管理。

## 7. 遗留风险与未测事项

- M0-03 最终集成已把 Router 注入真实 Session/CSRF、启动检查、Compose
  Worker/Recovery；独立报告保留当时未集成的历史边界。
- Snapshot 的 Creator、LiveSession 和 storage 聚合仍等待后续模块；当前 storage 为
  `not_configured`，不表示磁盘健康。
- M1/M2 的具体业务 Handler、迟到 segment 修订和录制 lease 未在本任务实现。
- 未知外部副作用只实现“禁止盲目重试”，真实供应商对账/费用结算属于 M0-06。
- 未执行 72 小时 soak 或 linux/amd64 运行时。
- 正式 OAS validator、前端 Client 生成及浏览器 SSE E2E 已由 M0-05 后续完成；
  M0-04 自身证据仍只覆盖 FastAPI Route、DTO、HTTP 行为与事件 JSON Schema。

## 8. 结论

M0-04 在离线审批范围内通过。Task/Attempt 是唯一业务权威，Procrastinate 仅作为可替换
执行器；真实 PG17、Worker、SIGKILL、Outbox 故障窗口、Recovery、动态 DAG 与 SSE
断线/epoch 场景均有可复现证据。下一未阻塞任务为 M0-03，完成后才能统一接入生产入口、
认证与部署启动顺序。

后续 M0-03/M0-04 正式集成已完成，结果见
`docs/development/M0-04-integration/report.md`。
