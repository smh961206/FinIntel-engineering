# M0-02 DDL 缺陷修复前后对比

- 任务：M0-02
- 原始缺陷：POC-02 `ddl-remediation.md`
- 正式迁移：`m002_0007` Runtime V0.5 基线 → `m002_0008` 修复
- 真实数据库：PostgreSQL 17.12，linux/arm64

## 收敛结果

| ID | 修复前真实库行为 | 正式结构 | 修复后回归 |
|---|---|---|---|
| DDL-01 | `RUNNING` Attempt 可无 heartbeat/lease | `ck_attempt_running_has_lease` | `23514` 拒绝 |
| DDL-02 | 任意 Attempt 状态字符串可写入 | `ck_attempt_state` 限定 6 个运行态 | `23514` 拒绝未知状态 |
| DDL-03 | released Barrier 可未 seal | `ck_barrier_release_requires_seal` | `23514` 拒绝 |
| DDL-04 | UUID 数组可悬空、可跨 workflow | normalized member 表 + 双复合 FK | `23503` 拒绝 |
| DDL-05 | Attempt generation 与 Task 无 DB 关联 | 不可变 generation 登记 + Attempt 复合 FK | 未登记代次拒绝，历史 Attempt 保留 |

## DDL-01 / DDL-02

修复前：

```sql
-- task_attempts.state 为开放 text；lease_expires_at 无状态约束
state text NOT NULL
lease_expires_at timestamptz
```

修复后：

```sql
CHECK (state IN (
    'RUNNING','SUCCEEDED','FAILED','LOST','CANCELLED','ABORTED'
))
CHECK (
    state <> 'RUNNING'
    OR (heartbeat_at IS NOT NULL AND lease_expires_at IS NOT NULL)
)
CREATE UNIQUE INDEX uq_runtime_active_attempt
    ON task_attempts(task_id) WHERE state = 'RUNNING';
```

分类：数据库约束缺陷，不改变业务状态机。正式 Task 的 11 个业务状态仍由 `tasks.state`
管理，Attempt 仅记录执行尝试。

## DDL-03 / DDL-04

修复前：

```sql
sealed boolean NOT NULL DEFAULT false,
expected_task_ids uuid[] NOT NULL DEFAULT '{}',
released_at timestamptz
```

修复后：

```sql
CHECK (released_at IS NULL OR sealed)

FOREIGN KEY (barrier_id, workflow_run_id)
    REFERENCES workflow_barriers(id, workflow_run_id)
FOREIGN KEY (task_id, workflow_run_id)
    REFERENCES tasks(id, workflow_run_id)
```

`expected_task_ids` 在升级时先按数组顺序回填到 members，再删除；悬空或跨 run 成员使
迁移在任何结构提交前失败。分类：数据库引用完整性和迁移兼容缺陷，不改变
`success/terminal_available/finally` 业务语义。

## DDL-05

原提案直接让 Attempt 引用可变 `(tasks.id, tasks.dispatch_generation)`。该方案在 Task
推进到新 generation 后会让历史 Attempt 失去父行，不可采用。正式实现：

```sql
task_dispatch_generations(
    task_id uuid REFERENCES tasks(id),
    dispatch_generation bigint,
    PRIMARY KEY(task_id, dispatch_generation)
)

task_attempts FOREIGN KEY(task_id, dispatch_generation)
    REFERENCES task_dispatch_generations
```

Task 插入/代次更新时由触发器追加登记；登记行不可作为普通历史记录覆盖。分类：结构缺陷，
不改变“当前 generation 决定可执行消息、历史 Attempt 保留”的业务规则。

## 受控升级与回滚

`scripts/db_m0_02.sh` 实际执行了：

1. 空库升级至 `m002_0007`；
2. 写入非法 Attempt 状态；
3. 尝试升级 `m002_0008`，确认因 DDL-02 preflight 失败；
4. 确认无部分约束/表落库；
5. 清理异常数据；
6. 写入合法 V0.5 `expected_task_ids`，升级后确认规范化为 1 条 member；
7. 再次 `upgrade head`，无重复变更。

迁移为 forward-only。生产回滚使用升级前备份或隔离恢复，不自动执行破坏性 downgrade。
完整命令输出保存于 `docs/development/M0-02/evidence/database-integration.txt`。
