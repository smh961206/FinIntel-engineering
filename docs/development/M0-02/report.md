# M0-02 正式数据库工程实施报告

- 任务：M0-02
- 日期：2026-12-13
- 请求基线：M0-01 安全收尾 `1ced117`
- 实际父提交：`b1de6dd`（并行 POC-03 Stage B 独立提交）
- 关联：ARCH-07、29～42、57～65、69、72、77、80～84
- 关联验收：DB-01、DB-12、SEC-07、FLOW-01；DB-12 边界按 ADR-034 拆分
- 授权范围：本地一次性 PostgreSQL 17.12、合成测试数据、linux/arm64 镜像；无真实平台、AI、付费调用或生产数据库

## 1. 结论

M0-02 的正式数据库工程、正式 ORM、分阶段 Alembic、角色权限、维护客户端和
linux/arm64 真实 PG17 回归均已完成，任务状态可记为 `PASSED`，范围为：

- PostgreSQL 17.12 / pgvector 1.0.0 / pg_trgm 1.6；
- linux/arm64 本机 Docker；
- 空库、受控升级、失败恢复、重复升级和真实数据库不变量；
- SEC-10 当前四个最终 arm64 镜像 0 Critical/0 High，无例外/VEX。

以下仍明确未验证，不计入本次通过：linux/amd64 运行、72 小时、真实备份恢复、
扩展升级、产品级 Worker/Recovery 以及真实外部业务。

## 2. 架构与 DDL 收敛

Procrastinate 3.12.0 已由 [ADR-002](../../adr/ADR-002.md) 从 POC 候选收敛为正式执行器，
生产 Scheduler/Recovery/Worker 门禁继续保留给 M0-04。ADR-014 已归档为 accepted，
当前漏洞例外和已批准 VEX 均为空。

POC-02 五组 DDL 缺口全部有结论：

| ID | 结论 | 回归 |
|---|---|---|
| DDL-01 | Attempt lease 约束 | 无 heartbeat/lease 的 RUNNING 被拒绝 |
| DDL-02 | Attempt 状态 CHECK | 未知状态被拒绝 |
| DDL-03 | Barrier release 必须 seal | 未 seal release 被拒绝 |
| DDL-04 | UUID 数组改为成员表 | 悬空/跨 workflow child 被复合 FK 拒绝 |
| DDL-05 | 不可变投递代次登记 | 未登记 generation 被拒绝，历史 Attempt 保留 |

DB-12 按 [ADR-034](../../adr/ADR-034.md) 分为三个真实边界：M0-02 证明数据库角色最小
权限、凭证密文列不可读和 SQL 参数化；M0-03 证明日志/异常/部署输出不泄漏秘密；
媒体路径逃逸、符号链接和越权 Range 留给 SEC-03/M2-04 在真实接口上验证。该拆分不放宽
后续安全门槛，M0-02 也没有引入用户可控文件路径接口。

详细修复前后 SQL 见 [ddl-remediation.md](ddl-remediation.md)，POC-02 原始提案和证据未被覆盖。

## 3. ORM 与数据访问

正式模块位于 `backend/src/finintel/db/`：

- 73 张基础表；
- 7 张 Runtime/修复表：
  `task_dispatch_generations`、`resource_revisions`、`api_idempotency`、
  `workflow_runs`、`workflow_barriers`、`workflow_barrier_members`、`runtime_slots`；
- 总计 80 张业务表。

设计保留 UUID、TIMESTAMPTZ、NUMERIC、JSONB、pgvector、复合外键、部分索引、
数据库生成 `tsvector`，并以领域类型/列约束表达金额、币种、向量和时间。循环
`documents.current_version_id` 使用后置复合 FK；历史版本、Anchor、Evidence 与账本使用
不可变触发器；Task dispatch generation、DAG 环和媒体墓碑另有数据库防线。

`Database` 管理最小 async engine/连接池；`UnitOfWork` 明确 begin/commit/rollback；
`Repository` 不自行提交。ORM import 不执行 `create_all`。预算预留、Outbox、SSE 游标和
Barrier 判断的专用事务原语位于 `finintel.db.invariants`。

## 4. Alembic

正式 revision：

| Revision | 内容 |
|---|---|
| `m002_0001` | 校验扩展、创建 `finintel` schema |
| `m002_0002` | 身份、采集、录制、媒体 23 表 |
| `m002_0003` | Task/Attempt/DAG/Agent/Document 14 表 |
| `m002_0004` | 财经实体、证据、预测 14 表 |
| `m002_0005` | 研究、检索、预算、调度、运维 22 表 |
| `m002_0006` | 依赖后置约束、索引、SSE cursor seed |
| `m002_0007` | Runtime V0.5 可升级基线 |
| `m002_0008` | DDL 修复、80 表最终结构和完整性触发器 |

实际空库升级、失败注入、清理重试、有效 `expected_task_ids` 回填、重复 head 和 Alembic
drift 检查均通过。迁移入口使用 PostgreSQL advisory lock，版本表位于
`finintel.alembic_version`。禁止自动破坏性 downgrade；恢复使用升级前备份。

实际目录清单由 [schema-inventory.json](evidence/schema-inventory.json) 保存，包含所有
80 张表、602 个列、345 个约束、177 个索引、触发器、扩展和 Procrastinate 表；核对
SHA-256 记录在文件内。

## 5. Procrastinate 与角色

- `procrastinate` schema 由固定 3.12.0 官方 schema manager 应用，共 4 张表。
- `finintel_owner` 执行 Alembic/官方队列迁移后退出，不是 SUPERUSER/CREATEROLE/CREATEDB。
- `finintel_app` 可 DML/序列/队列操作，不能 CREATE TABLE、CREATE EXTENSION 或 CREATE ROLE。
- app 对 `platform_credentials` 只有元数据列 SELECT 和受控列 INSERT/UPDATE，不能读取
  `ciphertext`。
- 真实 PG17 注入测试把 `' OR 1=1; DROP TABLE ...` 作为普通幂等键写入，精确读取后确认
  表仍存在、记录数不变；查询由绑定参数执行，不拼接 SQL。
- `finintel_backup` 可 SELECT，不能 INSERT/UPDATE/DDL。
- `alembic_version` 对 app 撤销写权限。

## 6. 真实 PostgreSQL 回归

M0-02 首次收口时为 `11 passed`；加入 ADR-034 的 SQL 注入补充用例后，当前统一真实库
专项为 `13 passed`（其中包含 M0-03 Session 用例），覆盖：

- 每博主最多一个自动直播平台；
- 平台账号/发布记录同博主，禁止跨博主归并；
- Document current version 与 parent version 同 Document；
- 原始/历史版本 UPDATE/DELETE 拒绝；
- 共享 Blob、Hold 与墓碑清理保护；
- Task 幂等键、dispatch generation、唯一 active Attempt、fence；
- 日/月预算 20 并发原子准入，unknown 不自动释放；
- Task+Outbox 原子提交/回滚；
- SSE 跨事务提交顺序和回滚；
- DAG 环、Barrier seal、悬空/跨 workflow member；
- `success`、`terminal_available`、`finally` 三种依赖语义；
- GIN 全文生成列及多模型向量维数；
- owner/app/backup 权限与凭证密文列边界；
- 注入字符串保持普通字面值，不能改变查询结构或删除业务表；
- 5 组 DDL 缺口对应回归。

完整命令、失败迁移栈和最终结果见 [database-integration.txt](evidence/database-integration.txt)。

## 7. 镜像与供应链

最终 linux/arm64 镜像：

| 镜像 | Critical | High | 结果 |
|---|---:|---:|---|
| backend | 0 | 0 | PASS |
| collector | 0 | 0 | PASS |
| web | 0 | 0 | PASS |
| maintenance | 0 | 0 | PASS |

独立 maintenance 镜像基于锁定 Ubuntu 24.04 digest，只安装
`postgresql-client-17 17.12`、client-common 和 libpq，UID 10001 运行；不含 PostgreSQL
server、FFmpeg 或构建工具。第一次使用官方 PostgreSQL server 镜像的 4 Critical/52 High
被安全门禁阻断，未批准例外；修复前后证据和逐 CVE 矩阵见
[image-remediation.md](image-remediation.md) 与 [cve-disposition.md](cve-disposition.md)。

`make supply-chain` 完成：

- pip-audit：0 个已知漏洞；
- pnpm audit：High/Critical 门禁通过；
- Python/Node 许可证策略通过；
- backend/web CycloneDX SBOM 更新；
- 四个最终镜像 CycloneDX SBOM 生成。

## 8. 实际命令与结果

| 命令 | 结果 |
|---|---|
| `make bootstrap` | 锁定依赖安装通过 |
| `make check` | lint/format/mypy/pytest/build/3 组离线契约通过 |
| `make test-db` | 8 Revision、失败恢复、80 表 drift、11 项 PG17 不变量通过 |
| `make supply-chain` | 审计、许可证、SBOM 通过 |
| `make images` | 4 个 linux/arm64 镜像构建通过 |
| `make smoke-images` | backend/collector/web/maintenance 冒烟通过 |
| `make smoke-media` | Chromium、H264/AAC→PCM、MP4 seek 通过 |
| `make scan-images` | 4 个完整未过滤 SARIF 生成 |
| `make security-gate` | 4 镜像 0 Critical/0 High，未用例外/VEX |
| `make image-sbom` | 4 个镜像 CycloneDX 生成 |

三项原有离线契约在 `make check` 中均通过；完整输出见
[make-check.txt](evidence/make-check.txt)。

## 9. 遗留与未测

- linux/amd64 的 PG17、镜像、Chromium Sandbox 和扫描未实际运行；只记录了基础镜像
  amd64 child digest，不替代运行证据。
- 未执行 72 小时、大并发真实负载、Procrastinate/扩展升级或恢复演练。
- 未用真实备份包执行 `pg_restore`；maintenance 镜像已提供 PG17 客户端。
- Scheduler/Recovery/Worker、业务 API、认证、平台采集与 AI 仍由后续任务实现。
- 本次未修改或提交并行 POC-03 的未提交工作树文件。

## 10. 回滚与下一任务

代码回滚为撤销 M0-02 独立提交；数据库为 forward-only，回滚使用升级前一致备份或隔离恢复，
不自动执行破坏性 downgrade。下一未阻塞主任务是 M0-03（配置、安全会话与部署），其开始前
仍须保留所有部署/POC 门禁。
