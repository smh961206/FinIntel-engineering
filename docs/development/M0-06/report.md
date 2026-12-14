# M0-06 AI Runtime 基础与费用实施报告

- 任务：M0-06 AI Runtime 基础与费用
- 日期：2026-12-14
- 关联验收：AI-04、AI-05、AI-12、DB-09、FLOW-06、AT-015
- 关联架构：ARCH-12、13、36、38、43～46、49、54、56～61、80～83
- 范围：Fake Provider、受控 Prompt 编译与发布、JSON Schema/领域语义校验、真实 PG17
  预算预留/结算/unknown 对账
- 非范围：真实 DeepSeek 调用、真实模型质量、Prompt IDE、供应商限流和长期生产并发

## 1. 结论

M0-06 在离线 Fake Provider 和真实 PostgreSQL 17 范围内通过。业务运行时已具备：

- 可信模板与不可信输入分离的 Prompt 编译；
- 草稿 revision 和发布 CAS，同一模板始终最多一个 published 版本；
- JSON Schema 2020-12、宿主 ref、报告来源及逐字稿编辑可重放校验；
- 日/月预算原子预留、提交、已知费用结算、unknown 持有和显式对账；
- 外部供应商调用期间不持有数据库事务，unknown 结果不自动重发；
- 预算耗尽只暂停付费任务，独立采集任务仍可完成。

真实 DeepSeek 的账号权限、格式、价格、限流、延迟和真实质量仍由 POC-04 Stage B/C
验证，不能用本报告替代。

## 2. 实现

### 2.1 Fake Provider 与 Registry

新增 `finintel.ai`：

- Provider-neutral 请求、响应、Usage 和错误类型；
- 能力级 Registry，不允许未知 provider、缺失能力或静默模型替代；
- 确定性 Fake Provider，可注入未发送失败和“已发送但结果未知”；
- 预算估算与真实 Usage 分离，所有金额使用 Decimal。

### 2.2 Prompt 编译与发布

- `PromptCompiler` 从版本化 manifest 加载全局/财经/任务模板和输出 Schema；
- 系统消息只包含受信任静态指令，输入 envelope 独立序列化为数据消息；
- 校验任务 code、允许模式、必填 payload key、模型角色和受限资源路径；
- 计算 prompt/schema/input manifest 哈希；
- `PromptVersionService` 使用模板行锁串行创建 draft revision 和发布；
- 发布要求 expected current version，旧并发结果不能覆盖新 published 版本。

### 2.3 输出校验

- 拒绝重复 JSON key、非对象根节点及无效 JSON；
- 使用 JSON Schema 2020-12 和 FormatChecker 校验；
- 拒绝输入范围外的 anchor/evidence/entity/segment ref；
- `creator_statement` 必须有 anchor，`verified_fact` 必须有 evidence；
- 逐字稿 edit 必须范围合法、不重叠、original 匹配，并从右到左精确重放为
  `corrected_text`。

### 2.4 预算与 unknown

- 日、月预算两行按固定顺序加锁；50 个并发请求在额度 7 时只准入 7 个；
- 请求发送前提交 `reserved -> submitted`，外部网络调用不持有 DB 事务；
- 已知用量在短事务中释放 estimate、增加 spent、写入不可变 `usage_ledger`；
- 明确未发送的请求可返回 `released`；
- 可能已发送但结果未知时进入 `unknown`，estimate 继续占用；
- 对账后转为 `settled` 并写 `reconciled` 账本，不自动重发；
- 预算不足只把付费任务置为 `WAITING_BUDGET`，不暂停独立采集。

## 3. 实际验证

| 命令 | 退出码 | 结果 |
|---|---:|---|
| `uv lock` | 0 | 解析 98 个锁定包 |
| Ruff check / format | 0 | 105 个文件通过 |
| `mypy src tests` | 0 | 94 个源文件严格检查通过 |
| `pytest -q tests/test_ai_runtime.py` | 0 | 6 passed |
| `./scripts/m006_gate.sh` | 0 | 真实 PG17 门禁 22 passed |
| `make check` | 0 | 后端 51 passed、25 integration skip；Web 9 passed；构建与契约通过 |

真实 PG17 门禁完成：

- Alembic 从空库升级至 `m003_0001` 且 drift check 通过；
- 82 张业务表、Procrastinate schema 和三角色授权通过；
- 50 并发预算预留无超卖；
- Fake Provider 成功调用结算、unknown 持有、显式对账；
- 5 个并发 Prompt draft revision 唯一；
- 两个并发发布只有一个成功，另一个 expected revision 冲突；
- 预算耗尽时 provider 调用数为 0，付费任务等待而采集任务成功；
- 容器和网络已清理，无命名数据卷。

## 4. 证据与限制

- 验收映射：`acceptance-map.json`
- 环境：`environment.yaml`
- 门禁汇总：`evidence/gate-summary.json`
- 原始 PG17 输出：`evidence/runtime-integration.txt`
- 证据哈希：`evidence/MANIFEST.sha256`

限制：

- 只使用 Fake Provider，未证明真实供应商协议、账单、限流和质量；
- 未实现 Prompt IDE、发布审核 UI、样本 A/B 和回滚界面，留给 M3-01；
- 未验证 Provider 侧跨进程配额、真实并发和长期运行；
- `make check` 默认没有真实 DSN，因此集成测试显示 skipped；其真实执行结果由
  `m006_gate.sh` 单独提供。

## 5. 迁移、回滚与下一步

本任务没有新增表、字段或 Alembic Revision，复用 M0-02 已批准的 Prompt、预算和 Usage
表。回滚可撤销本任务代码与测试，不涉及生产数据迁移或破坏性 downgrade。

下一未阻塞任务是 M1-01 博主与双平台授权；Collector 专用数据库角色仍须在正式采集前
由用户审核。真实 AI 能力继续由 POC-04 的显式付费授权控制。
