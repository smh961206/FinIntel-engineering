# POC-02 故障注入矩阵

所有测试均针对本地 disposable PostgreSQL 17 和真实 Procrastinate 3.12.0 Worker。

| 场景 | 注入时点 | 外部/队列副作用 | 恢复动作 | 实际断言 | 结论 |
|---|---|---|---|---|---|
| 业务提交前崩溃 | Task+Outbox 插入后、commit 前 `SIGKILL` | 无 | 重建连接 | Task、Outbox 均不存在 | PASSED |
| 业务提交后、派发前崩溃 | commit 完成后立即 `SIGKILL` | 无 queue job | 正常运行 Outbox dispatcher | Task/Outbox 持久存在，后续只生成一个 job 并成功 | PASSED |
| defer 后、回执前崩溃 | Procrastinate job commit 后、outbox published 前 `SIGKILL` | 1 个 todo job | lease 过期后重复 dispatch | 既有 queueing lock 被识别，只保留 1 个 job，最终补回执 | PASSED |
| published 后 job 丢失 | 手工删除 queue job | 无 job，业务仍 QUEUED | reconciler 提升 generation、生成新 Outbox | 新 generation job 成功，旧消息被 generation 拒绝 | PASSED |
| 重复投递 | 相同 payload 二次 defer | 两个可执行 job | Worker 正常 ack 两次 | 业务结果只发布一次，Task revision 只增一次 | PASSED |
| Worker 进程崩溃 | job 为 doing 时 `SIGKILL` Worker | 可能存在未知外部副作用 | stale heartbeat 清理 + 显式 retry | job 不自动重跑；恢复器 retry 后 attempts=2 并成功 | PASSED |
| 旧 Worker heartbeat | Attempt 已 LOST 后旧循环继续 | 无新外部发送 | 新 Attempt fence+1 | 旧 heartbeat 条件更新失败，不能复活 lease | PASSED |
| 旧 Worker 迟到结果 | Attempt 2 已发布后 Attempt 1 返回 | 可能已有外部调用 | publish 事务检查 fence/state/lease | fence=1 rejected，fence=2 published | PASSED |
| 预算未知费用 | reservation=unknown | 请求可能已发送 | 人工对账事务 | reserved 不自动释放，第 8 请求仍拒绝；账本结算后 reserved/spent 正确 | PASSED |
| 预算并发 | 50 请求同时锁 day/month | 无真实付费调用 | 固定锁序重试/等待 | 7 成功，未超卖 | PASSED |
| SSE 反序提交 | T1 先开始、T2 先提交 | 无 | 读取持久事件 | T2 得较小 ID，T1 得较大 ID，无提交顺序错误 | PASSED |
| SSE rollback | cursor 已更新和事件已插入后 rollback | 无 | 下一事务继续 | 回滚事件不可见，下一事务可复用 cursor | PASSED |
| DAG cycle | 加入形成环的依赖 | 无 | 事务前递归检测 | 环边不落库 | PASSED |
| Fan-in 部分成功 | child 为 PARTIAL_SUCCESS | 无 | 等待人工/重试 | barrier 不释放，下游 Task/Outbox 不创建 | PASSED |
| Fan-in 全部成功 | 所有 expected child SUCCESS | 下游 Outbox | 同事务 release | 下游 Task、Outbox、released_at 同事务可见 | PASSED |
| 空可选 fan-out | expected_task_ids 为空 | 无 | 显式 seal+release | 记录 no-op coverage，不伪造子任务 | PASSED |

## 框架限制与实现错误的区分

### Procrastinate 框架边界

- Worker heartbeat 不是业务 Attempt lease。
- stalled `doing` job 不会自动重试，避免对外部未知副作用盲目重放。
- queueing lock 不能替代业务幂等、dispatch generation 或 fence。

这些限制与 ARCH-57～61 的分工一致，不构成失败。

### 已被修正的实现错误

- 首次调用 schema manager 未打开 App：`AppNotOpen`。
- Alembic 默认版本表写入 `public`：迁移角色无 CREATE 权限。
- 授权 SQL 假设 `finintel.alembic_version` 必然存在。
- 测试进程一度在 App 未打开时 defer、使用了错误的平台唯一键组合、固定预算时间窗口重复运行冲突，以及在 psycopg transaction context 内显式 rollback。

这些问题均已修复并由最终从空库重跑覆盖，不属于框架缺陷。
