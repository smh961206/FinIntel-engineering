# POC-02 PostgreSQL 17、Procrastinate 与事务一致性实施报告

- 任务：POC-02
- 日期：2026-12-13
- 基线提交：`89c0579d6894e9df05e879b9ffee5a1266de35ac`
- 关联架构：ARCH-07、ARCH-08、ARCH-29、ARCH-36～38、ARCH-42、ARCH-57～62、ARCH-65、ARCH-69～70、ARCH-80～83
- 关联验收：QUEUE-01、DB-01、DB-06、FLOW-01、FLOW-02、FLOW-03
- 补充验证：DB-07、DB-09、FLOW-05、FLOW-06、FLOW-11
- 授权范围：本地临时 PostgreSQL 17、公开 Python 包、loopback 和合成任务；无真实平台、模型、金融 API、付费调用或真实凭证

## 1. 结论

POC-02 的六个主验收项均有真实 PG17 与真实 Procrastinate Worker 证据，可判定
`PASSED`。额外完成了并发预算、SSE 提交顺序和动态 DAG/fan-in 的事务级验证。

Procrastinate 3.12.0 可作为 FinIntel 的候选执行器：

- 支持 async Worker、多进程认领、独立队列、队列级并发、互斥锁、优先级、持久延期、重试和 Worker heartbeat。
- 支持通过外部数据库连接把 Procrastinate defer 与业务事务放在同一提交边界内。
- 不具备业务级 lease/fence、幂等结果晋升或付费副作用语义；这些必须继续由
  FinIntel Task/Attempt、Outbox、Provider request key 和执行恢复器负责，符合已确认 ARCH-57～61。
- Worker 被 `SIGKILL` 后，Procrastinate 保留 `doing` job 并移除过期 Worker heartbeat，但不会自动重跑未知副作用的 job。需要 Scheduler/恢复器显式转为 `todo`。这是可接受且更安全的框架边界，不构成更换技术栈理由。

本轮不提出 Celery + Redis 替换建议。Procrastinate 继续保持候选，待 M0-02/M0-04
产品级迁移和运行时实现后复核。

| 选型要求 | 结论 |
|---|---|
| 持久化 | 满足：job、重试、延迟、优先级的提交后状态均持久化 |
| 并发 | 满足：多进程、独立队列、Worker concurrency、排他 lock 均有真实证据 |
| 恢复 | 有条件满足：Worker 崩溃后 job 持久保留，但必须由业务恢复器显式 retry |
| 事务 | 满足执行器边界：外部 connection 可加入业务事务；业务采用 Outbox 时仍为至少一次 |
| Fencing/幂等 | 不由 Procrastinate 单独满足；由 FinIntel Task/Attempt/request key 严格执行并通过 POC |

数据库基础 DDL、运行时扩展和 Alembic 基线均在真实 PostgreSQL
17.12 上成功执行。执行中还整理出五组运行时 DDL 修复提案；其中四组已被真实数据库
接受为异常记录，第五组 generation 关联来自结构审查。提案单独记录在
[ddl-remediation.md](ddl-remediation.md)；本轮没有修改已确认 DDL。

## 2. 环境与固定项

| 项目 | 实际值 |
|---|---|
| 宿主 | Apple M2、arm64、8 CPU、16 GiB、macOS 26.7.3 |
| Docker | Docker Desktop 4.102.0，Engine 29.10.1 linux/arm64 |
| PostgreSQL | `17.12 (Debian 17.12-1.pgdg13+1)` |
| psql/pg_dump | 17.12 |
| 镜像 index digest | `sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061` |
| linux/arm64 child digest | `sha256:2594b17e7968e52a205d0a733836d10046cc217128a36a78e66ac38584cc1f32` |
| vector | 1.0.0 |
| pg_trgm | 1.6 |
| Python | 3.12.12 |
| uv | 0.9.27 |
| Procrastinate | 3.12.0 |
| Alembic | 1.20.1 |
| psycopg | 3.3.10 |
| SQLAlchemy | 2.1.10 |

Python 依赖由 [uv.lock](../../../../poc/POC-02/uv.lock) 锁定，并额外导出带哈希的
[requirements.lock](../../../../poc/POC-02/requirements.lock) 与
[SBOM](../../../../poc/POC-02/sbom.cdx.json)。`pip-audit 2.10.1` 对锁定依赖的
结果是 0 个已知漏洞。

## 3. 可复现执行

完整入口：

```sh
./poc/POC-02/run.sh
```

脚本只绑定 `127.0.0.1:55432`，PostgreSQL 数据目录使用容器临时文件系统；
退出时执行 `docker compose down`，不创建命名数据卷，不执行 `down -v`。

执行顺序：

1. 拉取/启动固定 digest 的 `pgvector/pgvector:pg17`。
2. 建立 `finintel_owner`、`finintel_app`、`finintel_backup`，启用 `vector` 与 `pg_trgm`。
3. 以迁移角色在 `poc02` 执行既有 `schema.sql` 和 `runtime-extension-v0.5.sql`。
4. 在独立 `procrastinate` schema 应用 Procrastinate 官方迁移。
5. 在独立 `poc02_alembic` 空库执行 Alembic `poc02_0001`。
6. 应用显式表/序列/函数授权。
7. 启动真实 Procrastinate Worker，执行 18 项数据库、队列、故障和事务测试。
8. 停止并删除临时容器和网络。

实际完整输出见 [runtime.txt](evidence/runtime.txt)，环境快照见
[environment.yaml](evidence/environment.yaml)。

## 4. DDL、扩展与 Alembic

### 4.1 基础 DDL 与运行时扩展

以 `finintel_owner` 和 `ON_ERROR_STOP=1` 执行：

- `docs/architecture/database/schema.sql`：退出码 0。
- `docs/architecture/database/runtime-extension-v0.5.sql`：退出码 0。

执行后：

- `finintel` schema 共有 78 张业务表。
- `procrastinate` schema 有 4 张框架表。
- `poc02_probe` 有 1 张仅 POC 使用的观测表。
- 主外键、复合版本外键、CHECK、唯一约束和主要部分索引均由真实 PG17 接受。

已验证的部分索引包括：

- 每位博主最多一个直播启用账号。
- 每平台最多一个未撤销凭证。
- 相同 SHA-256 最多一个 `ready` 媒体 Blob。
- 每场直播最多一个 `ACTIVE/SUSPECT_END/FINALIZING` 会话。
- 每个 Prompt 模板最多一个 `published` 版本。

已验证的版本引用：

- `documents.current_version_id` 必须指向同一 document 的版本。
- `document_versions.parent_version_id` 必须属于同一 document。
- 跨 document 的当前版本指针和父版本引用均被 PG 拒绝。

### 4.2 Alembic

POC 使用一次性 bridge revision
`poc02_0001` 将既有已确认 SQL 接入 Alembic，仅用于证明空库迁移路径，
不是 M0-02 的正式增量迁移拆分。

实际结果：

- 空库 `alembic upgrade head` 退出码 0。
- 版本表位于 `finintel.alembic_version`。
- 迁移后 `finintel` 有 79 张表，等于 78 张业务表加版本表。
- `runtime-extension-v0.5.sql` 新增字段在 Alembic 库同样存在。
- downgrade 明确拒绝自动执行；回滚方式是销毁 disposable 测试库后重建，生产拆分必须在 M0-02 单独设计。

首次 Alembic 尝试在无 `public.CREATE` 权限时失败，因为 Alembic 默认在
`public` 创建版本表。POC 通过预建 `finintel` schema 并设置
`version_table_schema="finintel"` 修正。该错误属于迁移实现问题，不是 PostgreSQL
或 Alembic 不兼容。

## 5. 数据库角色

| 角色 | 已验证能力 | 已验证拒绝 |
|---|---|---|
| `finintel_owner` | 建 schema/表/索引、执行扩展 SQL、迁移后一次性退出 | `SUPERUSER=false`、`CREATEROLE=false`、`CREATEDB=false` |
| `finintel_app` | 业务 DML、队列 DML、序列和函数使用 | `CREATE TABLE`、`CREATE EXTENSION`、`CREATE ROLE` 均返回 SQLSTATE `42501` |
| `finintel_backup` | `SELECT`、`pg_dump --schema-only` | INSERT、UPDATE 和 DDL 均被拒绝 |

队列 schema 使用独立授权；应用没有 queue DDL 权限。`alembic_version`
存在时显式撤销 app 的写入权限。

## 6. Procrastinate 框架能力

实际验证：

- 多 Worker 进程可同时认领同一队列任务，测试观察到两个不同 Worker 名均取得 job。
- `concurrency=2` 时 6 个 async job 的最大重叠为 2；`concurrency=4` 且相同
  `lock` 的 4 个 job 最大重叠为 1。
- 互不监听的队列不会互相消费；Worker 只执行目标 queue。
- 高优先级 priority=100 的 job 在同队列 priority=1 的 job 之前开始。
- 延迟 job 的 `scheduled_at` 持久化，Worker 重启前后不会提前执行。
- RetryStrategy 可对同一 job 立即重试，测试实际执行 2 次并成功。
- heartbeat 间隔 1 秒时 `last_heartbeat` 单调更新。
- `SIGKILL` Worker 后 job 保持 `doing`，3 秒后新 Worker 清理 stale heartbeat；
  job 不会自动重放，测试显式执行恢复扫描和 retry 后成功，`attempts=2`。
- 使用外部 connection 的 defer 在业务事务回滚时同步回滚；提交时可原子入队。

框架边界：

- heartbeat 是 Worker 级，不是 job 级业务 lease。
- stalled job 不会自动执行；必须由 FinIntel 恢复器区分可重试传输失败与未知外部副作用。
- queueing lock 只阻止相同 lock 的多个 `todo` job，不替代业务幂等键/fence。
- Procrastinate 内部状态不能成为产品 Task 状态。

## 7. Outbox 与至少一次投递

以下窗口均使用真实事务和 `SIGKILL`/独立 Worker 注入：

| 窗口 | 结果 |
|---|---|
| 业务 Task + Outbox 提交前 kill | Task 与 Outbox 均回滚，不存在 |
| 提交后、dispatcher 前 kill | Task 与 Outbox 存在；后续 dispatcher 投递并成功 |
| defer 成功后、Outbox 回执前 kill | queue job 存在、Outbox 未 published；lease 过期后识别已有 queueing lock 并补回执 |
| published 后 job 丢失 | Task 仍 `QUEUED`；提升 dispatch generation、生成新 Outbox，新 job 成功 |

重复投递测试创建两个无 queueing lock 的相同业务消息；两个 Procrastinate job 均
执行并 ack，但只有第一个发布业务结果，第二个因 Task 已终态而 no-op。Task revision 只增加一次。

`tasks.idempotency_key` 重复插入返回 SQLSTATE `23505`。
旧 generation 消息在 Task 已成功后只记录 claim rejection，不篡改结果。

详细矩阵见 [fault-injection.md](fault-injection.md)。

## 8. Lease、Heartbeat 与 Fencing

真实 Worker 测试过程：

1. Attempt 1 认领 Task，分配 fence=1，周期 heartbeat 更新 heartbeat/lease。
2. 模拟恢复器在 lease 丢失后把 Attempt 1 标为 `LOST`，Task 回到 `QUEUED`。
3. 第二条消息启动 Attempt 2，分配单调递增 fence=2，并提交唯一正式结果。
4. Attempt 1 迟到返回，publish 事务同时校验 Task generation、Attempt state、
   最大 fence 和 lease，最终被拒绝。

最终状态：

- Task `SUCCESS`、revision=1。
- Attempt 1=`LOST`，Attempt 2=`SUCCEEDED`。
- `result_manifest.published_by_fence=2`。
- 事件中 `published fence=2`，`publish_rejected fence=1`。

## 9. 预算、SSE 与 DAG

### 9.1 日/月预算

50 个并发预留请求同时锁定日预算和月预算，固定锁序为 day -> month：

- day limit=7、month limit=9、每请求 1 CNY。
- 7 个成功，43 个未获准入。
- `reserved_amount=7`，未出现超卖、负数或死锁。
- 因请求可能已发送而把状态改为 `unknown` 后，7 CNY 预留保持不释放。
- 人工对账事务把 1 CNY 从 reserved 转 spent，写 `usage_ledger`，最终 reserved=6、spent=1。
- 未知状态期间第 8 个请求仍被拒绝，未盲目重试付费调用。

### 9.2 SSE 提交顺序

- 事务 T1 先开始但不占 cursor；T2 先提交并获得 baseline+1；T1 后提交获得 baseline+2。
- rollback 事务释放 cursor 更新，后续事务可复用同一编号，无缺口。
- 同事务两个事件获得连续 ID。
- 按 event_id 查询没有跳过任何已提交事件，也没有暴露回滚事件。

### 9.3 动态 DAG/fan-in

- 应用事务在加边前用递归 CTE 检测环；测试确认 A<-B<-C 时再加 C<-A 会被判定为环。
- 动态 child 集合先登记并 seal；sealed barrier 不再接受新 child。
- 一个 child 为 `PARTIAL_SUCCESS` 时 barrier 不释放。
- 全部 expected child 为 `SUCCESS` 后，同事务创建下游 Task、Outbox 并标记 released。
- 空可选集合可显式 seal+no-op release，并记录 coverage manifest。

## 10. 性能指标

环境为本机 Docker Desktop、8 CPU/8 GiB VM、无网络 I/O、50 个合成 job；仅用于候选比较，不代表生产 NFR。

| 指标 | 结果 |
|---|---:|
| 50 job 批量 defer | 0.0110 s，约 4,558 job/s |
| 单 Worker concurrency=4 完成 50 job | 0.9528 s，约 52.5 job/s |
| job 执行耗时 P50 / P95 / P99 | 44.09 / 48.49 / 49.60 ms |
| 50 并发预算事务 | 0.1180 s，成功 7，P95≈30.67 ms |

机器可读快照见 [performance.json](evidence/performance.json)。
最终全量测试为 `18 passed in 27.34s`。

## 11. 错误与限制

探索和调试期间发生的错误、根因及分类均记录在
[errors.md](evidence/errors.md)。其中：

- Alembic 版本表落点和授权脚本前置条件属于实现错误，已修正。
- Procrastinate 不自动恢复 stalled job 属于明确框架边界，由业务恢复器承担。
- 四个运行时 DDL 空档属于待 M0-02 评审的 schema 缺陷，本轮未静默修改。

未验证：

- PG17 从旧小版本升级、extension upgrade 和 Procrastinate 旧 schema -> 3.12.0 升级。
- linux/amd64 实际运行；只记录官方 child digest，实际测试为 linux/arm64。
- 72 小时长跑、容器重启、备份恢复及恢复后 epoch/fence 重建。
- 真实外部 Provider 的“请求已发送但响应未知”账单对账；本轮使用状态和账本 fixture。
- 完整 SQLAlchemy ORM、FastAPI/DTO、产品级 Scheduler/Recovery/Worker 模块。

## 12. 清理、回滚与下一步

- 测试容器使用 `tmpfs`，脚本退出时 `docker compose down` 删除容器和网络。
- 未修改生产数据、现有用户数据或任何真实凭证。
- 代码回滚为撤销 POC-02 提交；测试数据库无需恢复。
- POC bridge Alembic 无生产 downgrade；正式迁移必须在 M0-02 拆分并逐 revision 验证。
- POC-02 已完成。M0-02 仍依赖未开始的 M0-01；下一未阻塞候选为 M0-01 或 POC-01，不自动扩大本轮范围。
