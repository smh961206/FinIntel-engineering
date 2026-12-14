# M0-06 AI Runtime 基础与费用验收报告

## 1. 结论

M0-06 已在基线 `a097806f2d54257c1e0174931e4727ff1e9babaf` 上完成。独立分支为
`codex/M0-06-ai-runtime`，未修改并行 M0-05/POC-03 工作区。

交付包含通用 Agent Runtime、能力级 Provider Registry、24 个正式 Prompt 的导入与编译、
14 个正式工具注册与权限交集、严格 JSON/Schema/语义验证、日/月预算准入与费用账本、
确定性 Fake Provider/Tool，以及真实 PostgreSQL 17、Procrastinate、Worker SIGKILL 测试。

2026-12-14 复核发现并修复了 Runtime 最终输出未执行任务 Schema、生产 Worker 未注册
Agent Handler、预算/授权等待不重新调度、时点校验错误使用 `as_of`、预测程序结果未传入
Runtime 五个问题。合并当前 `master` 的 M0-05/M0-06 基线后，真实 PG17 专项为 11 passed，
M0-04 全量回归为 69 passed。最终合并态又通过真实 Nginx、PG17、Procrastinate Worker 与
Playwright 的浏览器→Fake Agent 联合 E2E，覆盖成功结算、预算等待与未知费用三个场景。

本任务没有调用 DeepSeek、真实搜索、金融数据、平台账号或付费接口。POC-04 的真实模型
质量、能力、价格与延迟门槛未被 Fake 结果替代。

## 2. 实现范围

### 2.1 Agent Runtime

- `AgentRuntime` 使用确定性循环，模型只返回 `tool/final/refuse` 结构化决策。
- 冻结 Task/Attempt/fence、Prompt/词库/模型/Schema 哈希、输入引用、模式、工具和预算
  上限；运行内状态与 11 个业务 Task 状态分离。
- 强制轮数、工具调用数、输入/总 Token、绝对截止、Provider/Tool 超时和取消检查。
- 工具调用及最终结果不能扩大 scope；宿主负责参数、引用、权限、预算和执行。
- 未引入 LangChain/LangGraph；不存在任意 SQL、Shell、Python 或交易执行路径。
- `AgentTaskHandler` 接入现有 `TaskWorker`；WAITING_BUDGET/WAITING_AUTH 释放 Worker
  槽，不把等待当失败，录制链路没有依赖或副作用。
- `AgentResultPublisher` 在 Task/Attempt lease、generation、单调 fence 和文档
  `current_version_id` 全部有效时，才写不可变 `DocumentVersion`。原始 ASR、平台字幕、
  原始 OCR 和文章源文档显式禁止被 AI 覆盖。

### 2.2 Provider Registry

- 定义 Chat、ASR、OCR、Vision、Embedding、Rerank、Search、Fetch、Financial 九类接口。
- 按 capability 路由，Chat 另按 `fast/vision/research` 模型角色路由，并记录 provider、
  model、配置版本和 `provider_configs` 引用；未知能力或角色 fail-closed。
- Fake Provider 可确定复现文本、usage、request ID、模拟费用、延迟、限流、超时前/后故障、
  已发送响应丢失、未知价格和未知实际费用。
- Fake 费用写入 `pricing_snapshot`/`usage` 的 `fake_simulated`、
  `real_supplier_spend=false`，不冒充真实供应商支出。
- DeepSeek Provider 在无 POC-04 证据引用时直接拒绝启用，本任务不推断未验证接口能力。

### 2.3 Prompt Compiler

- 种子导入全局层、财经层及 PT-001～PT-024，共 26 个版本化条目；种子升级在已有任意
  用户版本时只保留，不覆盖用户正文。
- 编译顺序为宿主安全边界 → 全局 → 财经 → 任务 → 输出 Schema；动态 payload 只进入
  `untrusted_data` 消息，当前规范没有可执行模板语法。
- 拒绝 Jinja 表达式/语句/注释；校验 Prompt input Schema、manifest 必填 payload 和模式。
- 支持 draft、发布、回滚、unified diff；发布事务退休旧版并切换唯一 published 版本。
- `AgentRun` 保存冻结模型配置和编译后的可信指令，关联 3 个实际使用的 PromptVersion；
  实际请求哈希、响应模型、Token、finish reason 和费用进入 reservation/ledger 追踪。

### 2.4 Tool Registry

- 导入 `config/ai/tools.yaml` 的 14 个正式工具和 15 份工具 Schema。
- 有效权限为运行模式 ∩ 任务模板 ∩ 用户授权 ∩ Provider 能力/授权 ∩ 预算；默认拒绝。
- `knowledge` 只允许本地工具；`web` 增加 search/fetch；`deep` 增加 financial。
- 参数先经过 JSON Schema 和冻结引用检查，再执行。URL、SQL、Shell、Python、headers、
  token、credential、交易/订单参数显式禁止。
- Fake Tool 覆盖本地检索、转写、观点/证券查询、网页/Search/Fetch、专业数据 envelope
  和 Decimal 计算；数据不足返回 `no_data`，越权返回结构化 `denied`。

### 2.5 预算与费用

- 复用 M0-02 `BudgetPeriod`、`UsageReservation`、`UsageLedger` 和日/月原子预留。
- 每次付费 Provider 调用前先锁日/月行并预留；任一额度不足返回 WAITING_BUDGET。
- 状态区分 reserved、submitted、settled、released、unknown；未知响应不自动释放或重试。
- 修复请求重新做完整预算准入；工具付费调用同样在 ToolCall 建立后预留。
- 发现并修复 M0-02 行锁 identity-map 陈旧值问题：锁预算行时使用
  `populate_existing=True`，50 路真实并发不再超预留。

### 2.6 严格解析与领域验证

- 32 份 AI/Tool Schema 全部加载并做 Draft 2020-12 校验。
- 严格 JSON 拒绝重复键、NaN、Infinity、溢出为非有限值的数字和额外字段。
- 语义验证覆盖：冻结 anchor/evidence/entity/version ref、base version、未来证据、
  Anchor 时间范围、证券实体、数值 claim 与原文一致性、逐字稿编辑重放及数字保持、
  报告引用、核验 verdict 证据、预测程序结果、计划工具注册及依赖无环。
- Runtime 在领域语义校验前，使用编译时冻结的完整任务 JSON Schema 校验 final output；
  Schema 非法时可进行一次受控修复，修复失败不生成 DocumentVersion。
- 未来证据和证据发布时间统一受 `knowledge_cutoff` 约束；缺失截止时点时回退到 `as_of`。
- `program_outcome` 从冻结 AgentRequest 传入预测验证语义，并与输入清单一起持久化。
- 非法结构或语义最多进行一次受控修复；修复失败不生成 DocumentVersion。

### 2.7 生产 Worker 与等待恢复

- 正式 `finintel.entrypoints.worker` 启动时构建 Fake-only AI 栈、幂等导入已发布 Prompt，
  并向 `TaskWorker` 注册 `ai` Handler，不再只依赖测试手工注入。
- `WAITING_BUDGET`/`WAITING_AUTH` 在 `waiting_resume_seconds` 后由 Scheduler 重新准入；
  Worker 槽在等待期间已释放，恢复后重新执行预算或授权门禁。
- 预算周期额度同步后显式 flush，避免加锁查询使用 `populate_existing` 时丢失同事务内的
  额度更新。

### 2.8 Fake-only 浏览器联合闭环

- `POST /api/v1/fake/ai-tasks` 仅在 Fake 模式挂载，仍强制 Session、CSRF 与
  `Idempotency-Key`；它只负责创建确定性 Fake Agent Task，不绕过正式持久链路。
- Worker 同时注册 `ai` 与 `ai_unknown` Handler。成功与预算场景使用 `ai`，
  `unknown_cost` 使用可确定产生“已发送但结果未知”故障的 `ai_unknown`。
- 浏览器 E2E 实际验证 `SUCCESS/VALIDATED`、`WAITING_BUDGET`、
  `RETRY_WAITING/UNKNOWN_EXTERNAL` 以及对应预算预留、账本和不可变文档版本。
- Fake 模式使用固定的模拟日/月预算，让成功场景可重复；正式模式仍使用配置预算。
  Worker 工厂保留显式预算注入，因此集成测试仍可用 0 元额度验证等待与恢复。

## 3. 关键文件

- `backend/src/finintel/ai/`：Runtime、Provider、Prompt、Tool、Budget、Validation、Result。
- `backend/src/finintel/ai/bootstrap.py`、`fake_api.py`：Fake 栈装配与浏览器测试入口。
- `backend/src/finintel/db/invariants.py`：预算行锁并发修复。
- `backend/src/finintel/entrypoints/worker.py`：生产 Worker 的 AI Handler/Prompt 接线。
- `backend/src/finintel/runtime/service.py`：WAITING_BUDGET/WAITING_AUTH 安全 defer。
- `backend/src/finintel/runtime/worker.py`：AI 等待状态释放 Worker 槽。
- `backend/tests/test_ai_*.py`：20 个离线单元测试。
- `backend/tests/integration/test_ai_runtime_integration.py`：11 个真实 PG17 集成测试，
  其中包含正式 TaskWorker/AgentTaskHandler 的 Fake Agent 闭环。
- `scripts/test_m0_06.sh`：真实 PG17、Procrastinate、Worker SIGKILL 门禁。
- `scripts/m006_gate.sh`：保留的主线门禁入口，统一转调正式 M0-06 专项脚本。
- `scripts/m005_e2e.py`：真实 Compose 下的浏览器→Fake Agent 三场景联合测试。

## 4. 实际验证

| 命令 | 结果 |
|---|---|
| `make check` | PASS：Python 67 passed/33 integration skipped，Web 11 passed，构建与全部离线契约通过 |
| `make test-db` | PASS：13 passed，m003_0001、82 表及数据库不变量 |
| `./scripts/test_m0_06.sh` | PASS：Worker SIGKILL target 1 passed；AI runtime/Worker 11 passed |
| `./scripts/test_m0_04.sh` | PASS：69 passed/11 expected-skip/2 deselected，真实 PG17/Procrastinate |
| `make supply-chain`（修复前证据） | PASS：pip-audit 无已知漏洞、许可证策略、SBOM |
| `FININTEL_PLAYWRIGHT_CHROMIUM='<chromium-1255-path>' make test-compose` | PASS：当前合并态的六服务、Session/CSRF、任务/SSE、恢复、浏览器与 Agent 三场景 |

专项证据：

- [AI runtime 集成输出](evidence/ai-runtime-integration.txt)
- [Worker SIGKILL 证据](evidence/worker-sigkill/worker-sigkill.json)
- [Compose E2E](../M0-04-integration/evidence/compose-e2e.json)
- [浏览器联合结果](../M0-05/evidence/result.json)
- [成功与预算截图](../M0-05/evidence/screenshots/06-agent-runtime-success.png)
- [代码与供应链门禁摘要](evidence/code-checks.txt)

专项覆盖：

- Prompt 种子升级保留用户编辑，发布、diff、回滚及新版本切换。
- 工具模式/用户/能力越权、网页注入下的未注册工具、结构/语义非法输出、伪 Anchor。
- 50 路并发预留、日额度与月额度分别耗尽、未知费用不释放。
- 取消、一次结构修复、费用未知、旧 fence 拒写、原始逐字稿不可覆盖。
- Task → Attempt → AgentRun → AgentPromptVersion → ToolCall →
  UsageReservation/UsageLedger → DocumentVersion 的可追溯关系。
- 正式 Worker 执行 AgentTaskHandler、Fake 预算、DocumentVersion 持久化及
  `task.started`/`document.updated`/`task.completed` Domain Event 闭环。
- Runtime 拒绝任务 Schema 非法输出，并在唯一一次修复后通过；`knowledge_cutoff`、
  `program_outcome`、生产 Worker 注册和预算等待恢复均有真实 PG17 断言。
- 浏览器创建 Fake Agent Task 后，三场景分别验证 2 次预留/2 条账本、
  `WAITING_BUDGET` 且 0 次预留、`UNKNOWN_EXTERNAL` 且保留 unknown 预留并禁止盲重试。

## 5. 验收映射

| ID | 结果 | 证据 |
|---|---|---|
| AI-04 | PASS（离线 Runtime 范围） | Prompt 导入/发布/回滚/diff 与 3 版本冻结集成测试 |
| AI-05 | PASS（离线契约/领域语义范围） | 32 Schema、Runtime 强制 Schema、严格 JSON、截止时点、程序结果及伪引用测试 |
| AI-12 | PASS（Fake 与真实 PG 预算范围） | 50 并发、日/月耗尽、unknown、reconcile 原语 |
| DB-09 | PASS | 两个独立 DB engine/连接池的 50 路 PG17 并发预留 |
| FLOW-06 | PASS | atomic reserve、unknown 不释放、旧 fence、Worker 恢复 |
| AT-015 | PASS（AI Fake 范围） | 日/月耗尽释放 Worker 槽，等待期后重新排队；录制与 AI 无耦合 |

## 6. 数据库、迁移与回滚

- 未新增 Alembic Revision，沿用 `m003_0001` 和现有 82 张业务表。
- 使用既有 `agent_runs`、`agent_prompt_versions`、`tool_calls`、
  `provider_configs`、`prompt_versions`、`usage_reservations`、`usage_ledger`、
  `document_versions`，没有绕过版本化契约。
- 数据库变更仅为应用层锁查询修复，无 DDL；回退本任务提交即可恢复代码行为。
- Fake Provider 行是运行配置，不含密钥；回退后可由后续任务重新导入，既有用户 Prompt
  版本不删除。

## 7. 遗留风险与未测

- POC-04 未授权，真实 DeepSeek JSON/tool/vision/ASR/OCR、限流、价格、费用对账和延迟
  均未运行；真实质量不得由 Fake 结论替代。
- 供应商端请求幂等、响应丢失后的真实账单对账和跨进程 Provider token bucket 仍需
  POC/后续任务；本任务已保证未知费用保守保留且禁止盲重试。
- Fake Tool 的金融返回全部标记 synthetic；真实金融、搜索和网页抓取属于 POC-07。
- 本轮未实现 M1 直播分析、M2 作品分析或 M3 完整财经业务；未增加对应 UI/API。
- 未执行 linux/amd64、72 小时 soak、真实盘满/网络断线或生产备份恢复。
- 当前合并态已重跑 Compose E2E、供应链审计、源码与镜像 SBOM、完整镜像扫描及
  Security Gate；四镜像为 0 Critical/0 High，且未使用例外或 VEX 豁免。

## 8. 下一未阻塞任务

M0-06 不再阻塞 AI 基础依赖。M0-05 可继续并行；M1-03/M3-01 等任务仍分别受 M1/M0-05
和 POC-04 真实供应商门槛约束。
