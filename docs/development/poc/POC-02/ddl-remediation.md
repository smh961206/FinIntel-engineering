# POC-02 运行时 DDL 修复提案

状态：仅提案，未修改 `schema.sql` 或 `runtime-extension-v0.5.sql`。
以下项目必须进入 M0-02 的迁移评审，不能把 POC bridge SQL 直接用于生产。

## DDL-01 RUNNING Attempt 缺少必需 lease

**实际现象**

`task_attempts.state='RUNNING'` 时，`heartbeat_at` 和 `lease_expires_at`
仍可为 NULL；真实 PG17 接受该记录。

**风险**

运行时把 `RUNNING` 定义为唯一发布权，但无 lease 的 RUNNING 记录无法判断何时应
进入 LOST，可能导致永久 active attempt 或恢复扫描无法生成新 fence。

**提案**

```sql
ALTER TABLE finintel.task_attempts
ADD CONSTRAINT ck_attempt_running_has_lease
CHECK (
    state <> 'RUNNING'
    OR (heartbeat_at IS NOT NULL AND lease_expires_at IS NOT NULL)
) NOT VALID;

-- 先扫描、隔离或修复历史异常记录，再 VALIDATE CONSTRAINT。
```

**迁移影响**

- 新增 constraint 需 `SHARE ROW EXCLUSIVE` 级别锁。
- 已有违规数据必须先修复；修复可能进入 LOST，并触发业务 retry 扫描。
- 回滚仅删除 constraint，不改写历史数据。

## DDL-02 Attempt state 未限制取值

**实际现象**

`task_attempts.state='NOT_A_RUNTIME_STATE'` 被数据库接受。状态索引只识别精确
字符串 `RUNNING`，未知状态可绕过所有基于状态的运行约束。

**风险**

拼写错误、旧/新 Worker 版本混跑或手工修复可能产生不可观测的终态，破坏
Task/Attempt 权威状态机。

**提案**

在确认 Attempt 状态机后增加 CHECK，候选集合至少需覆盖：
`RUNNING / SUCCEEDED / FAILED / LOST / CANCELLED / ABORTED`。

```sql
ALTER TABLE finintel.task_attempts
ADD CONSTRAINT ck_attempt_state
CHECK (state IN (
    'RUNNING', 'SUCCEEDED', 'FAILED', 'LOST', 'CANCELLED', 'ABORTED'
)) NOT VALID;
```

**迁移影响**

- 状态集合若尚未经 M0-04 状态机评审，不得提前固定。
- 需先统计/修复非法值，并以 `NOT VALID` + backfill + `VALIDATE` 上线。

## DDL-03 Barrier 可未 seal 就 release

**实际现象**

`sealed=false` 且 `released_at` 非 NULL 的 barrier 被接受。

**风险**

动态 fan-out 尚未固定 child 集合时，下游就可能被释放，导致漂移或漏算 child。

**提案**

```sql
ALTER TABLE finintel.workflow_barriers
ADD CONSTRAINT ck_barrier_release_requires_seal
CHECK (released_at IS NULL OR sealed) NOT VALID;
```

**迁移影响**

- 先修复 released 但未 sealed 的历史 barrier。
- 空可选集合仍须先显式 `sealed=true`，再记录 no-op release。

## DDL-04 expected_task_ids 数组无引用完整性

**实际现象**

`workflow_barriers.expected_task_ids uuid[]` 可引用不存在任务；也不保证 child 属于
同一 `workflow_run_id`。

**风险**

fan-in 可能永久等待不存在任务，或把其他 workflow 的 Task 计入 barrier。

**提案**

新增规范化成员表：

```sql
CREATE TABLE finintel.workflow_barrier_members (
    barrier_id uuid NOT NULL REFERENCES finintel.workflow_barriers(id),
    task_id uuid NOT NULL REFERENCES finintel.tasks(id),
    role text NOT NULL DEFAULT 'required',
    position integer NOT NULL CHECK (position >= 0),
    PRIMARY KEY (barrier_id, task_id),
    UNIQUE (barrier_id, position)
);
```

应用写入时必须在同一事务验证 `tasks.workflow_run_id` 等于 barrier 的 run。
若希望 DB 强约束，可增加复合唯一键
`workflow_barriers(id, workflow_run_id)` 与
`tasks(id, workflow_run_id)`，再以 join/trigger 实施。完成后先双写、回填，再将数组
标记 deprecated，最后单独删除。

**迁移影响**

- 需要数据回填和重复/缺失检查。
- 不能直接 drop 数组；必须先兼容旧读取并完成双写验证。
- 可能涉及应用事务和查询计划，需 ADR/用户审核。

## DDL-05 Attempt generation 与 Task generation 无数据库关联

`task_attempts.dispatch_generation` 与 `tasks.dispatch_generation` 目前仅由应用比较。
提案为 `tasks(id, dispatch_generation)` 增加唯一键，并在 Attempt 上增加复合 FK。
上线前必须确认同一 Task 修改 dispatch_generation 时的锁语义，且现有 attempt
不得被级联改写。

## 暂不通过 DDL 解决

- DAG 无环不能只靠单表 FK；应由事务内递归检查和写入服务保证。
- `event_cursor.last_id` 单调性依赖事务协议；普通 CHECK 无法保证只增不减。
- 外部付费 exactly-once 不应由数据库唯一索引伪装；仍以 request key、状态对账和 checkpoint 保证。
