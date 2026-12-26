# FinIntel AI 运行时

当前实现见 [Agent Runtime](../../backend/src/finintel/ai/runtime.py)、[提示词工程](prompt-engineering.md)、[费用准入](../../backend/src/finintel/ai/budget.py)与 [Worker 装配](../../backend/src/finintel/entrypoints/worker.py)。[工作流](ai-workflows.md)区分现行直播路径、历史任务及后续规划。以下跨业务设计保留工具、核验与研究的验收要求，登记模型和工具不表示已经开放真实调用。

## 1. 进程及职责

```mermaid
flowchart TD
  C[Collector: finalized input] --> Q[Persistent task and outbox]
  UI[Web / research request] --> Q
  Q --> W[Worker / explicit workflow]
  W --> F[Freeze input and configuration]
  F --> P[Prompt Compiler]
  P --> R[Bounded Agent Runtime]
  R --> B[Budget and provider limiter]
  B --> M[Provider Registry]
  R --> T[Tool Registry / policy]
  T --> E[Evidence Store]
  R --> V[Schema and semantic validation]
  V --> S[DocumentVersion + projection + outbox]
  S --> PG[(PostgreSQL)]
  S --> SSE[Persisted SSE events]
```

所有逻辑 Agent 在同一代码库，以 task kind/agent_kind 选择。Collector 不等待 AI；AI worker 按实时、普通、研究、索引划分并发额度，不能让长研究抢占直播分片。ASR/OCR 属于 provider operation，不需要伪装成对话 Agent。Workflow 负责确定性 DAG、任务依赖、重试、状态和版本；Agent 仅负责有限规划、文本理解、工具选择、证据解释。不得让 LLM 直接执行 SQL、shell、任意 Python、平台写操作或文件删除。

## 2. 运行时接口（Python 设计草案）

```python
class AgentRuntime(Protocol):
    async def run(self, request: AgentRequest) -> AgentOutcome: ...

class ChatProvider(Protocol):
    async def complete(self, request: ChatRequest) -> ChatResponse: ...

class ToolExecutor(Protocol):
    async def execute(self, call: ToolRequest, ctx: RunContext) -> ToolResult: ...

class PromptCompiler(Protocol):
    def compile(self, snapshot: PromptSnapshot, envelope: PromptInput) -> CompiledPrompt: ...

class OutputValidator(Protocol):
    def validate(self, raw: str, schema: dict, ctx: RunContext) -> ValidatedProposal: ...
```

RunContext 由 host 构造：task_id、attempt_id、fence、agent_run_id、scope、mode、input_version_ids、prompt/glossary/model/schema/config hashes、允许工具、deadline、budget reservation policy、取消标记、数据截止、ref 映射。模型不得指定或扩大 scope、fence、预算、身份、工具权限。AgentOutcome 为 validated/partial/waiting_budget/waiting_auth/retryable_failure/failure/cancelled；带产物引用和缺失原因。业务 Task 状态沿用数据库枚举，run 内部状态独立，禁止任意新增 tasks.state。

## 3. 运行状态机与提交边界

1. 业务 Task 原子认领，获取 Attempt/fence；检查依赖、当前输入版本和阶段复用。任务启动时冻结提示词、词库、模型、输出 Schema、数据时点、工作流版本及用户范围。调用外部接口前不持有数据库事务。
2. 建立 agent_runs，记录脱敏编译后的系统/任务模板与 input_manifest；完整输入引用通过版本/anchor/evidence 重建，用户内容放在受控数据消息。模型请求日志不记录凭证或供应商私有 reasoning。多轮工具调用必要的 reasoning_content 只在本次运行的受控临时上下文中按 API 要求回传；故障恢复若无法安全恢复协议状态，重新规划并复用已封存证据。不要把模型内部思考作为用户可见研究过程。
3. 付费外部调用先估算并登记费用，适用限额时校验日/月额度，再发请求；持久化请求键、模型配置和调用状态。每次工具参数验证、授权、限频、截止、预算校验；并行独立只读调用最多 3（候选），依赖步骤顺序执行。
4. 将工具结果规范化、登记证据/ref，回送模型。限制工具轮数、总调用数、结果字符/Token、输出上限和绝对截止；不得递归启动 Agent。耗尽时可产出 partial，禁止虚构。模型返回非完整 JSON、finish_reason=length 或空内容视为失败，最多一次有预算的修复；再失败保留原始诊断并进入可解释错误状态，不自动发布。
5. 校验 JSON Schema 2020-12，再校验领域语义：ref 存在/范围、时间与 source anchors、事实/观点分离、数值字符串精度、DAG 无环、数据口径及历史证据时点、输出与程序计算一致、版本/fence。模型返回的 local_key 仅本次提案临时键，DB UUID 由程序生成。模型建议不能直接晋升已验证事实或写业务表。
6. 在短事务中检查 fence、当前输入版本与 expected current_version，写不可变 DocumentVersion、领域投影、version_inputs/citations/evidence、stage_reuse 和 outbox；若输入已过时则保留候选版本但不推进当前指针。人工修订优先，不静默覆盖。重试/重复消息不得重复发布产物或重复应用副作用。无来源的结论不能进入正式核验投影。
7. 结算 usage ledger；若已发送但结果/计费不明，reservation=unknown，等待对账，不盲目释放或重发。没有供应商端幂等能力时不承诺 exactly-once 付费。取消已发请求可能仍收费；仅停止后续新调用、标记部分产物、保留已知用量。

## 4. Provider Registry

按能力声明 Chat/ASR/OCR/Vision/Embedding/Search/Fetch/Financial/Rerank（可选）接口，provider_configs 绑定 secret_ref，密钥仅在发请求的 adapter 注入。能力探测：列模型仅是候选，分别用小样本验证 JSON、工具、思考、图像、OCR、ASR、限流、计费、超时。模型角色在 `config/ai/models.yaml`；实际切换范围由[服务目录](../../backend/src/finintel/ai/service_catalog.py)和[场景路由](../../backend/src/finintel/ai/scene_routing.py)约束，不能静默用不等价模型替代或新增数据出境路径。记录请求模型 ID、返回模型版本（若有）、供应商 request ID、参数和配置版本；别名滚动更新不等于可复现模型权重。

以下为 2026-12-13 的供应商资料和设计候选。运行参数、路由与价格以[管理中心已发布且已加载配置](../architecture/configuration.md)为准。当时 Flash ID `deepseek-flash`，已支持图像输入；旧 `deepseek-v4-flash-vision-exp` 已退役、别名路由到新版 Flash。`deepseek-v4-pro` 为可选高复杂度文本推理；默认 Flash 高频/深研，Pro 仅按策略或用户选择并经过预算闸门。Chat Completions 用 OpenAI 兼容 SDK（或 HTTPX），Responses API 可作为 schema/多模态能力适配候选；ASR/OCR multipart、Search/Fetch JSON 用 HTTPX。禁止把所有接口当 chat。Chat JSON mode 仅保证格式目标，可能为空或截断，不能替代 JSON Schema 及语义验证；strict function schema 属于供应商特定能力，POC 验证兼容子集，必要时编译成简化 tool schema，服务端校验完整版本。禁止默认启用模型内置联网工具，保持预算/审计完整。

| 能力 | 默认接口与特殊处理 |
|---|---|
| ASR | POST /v1/tools/asr；120s/8MiB，PCM16 WAV 或 Ogg Opus；30s/16kHz/mono候选；非流式，返回文本/时长/请求标识，不承诺字词时间戳 |
| OCR | POST /v1/tools/ocr；multipart file/purpose；保存原始 pages[index,text,finish_reason]、usage；length 标记不完整；rich_layout_recognition按需 |
| Vision | deepseek-flash 图像内容块；仅发送获准必要图片，实际格式、尺寸、限制与 tool pairing 需验证；不假定 OCR 就能读取图表数值 |
| Chat | deepseek-flash / deepseek-v4-pro，流式输出草稿可见，但完成且通过校验后才发布正式资产 |
| Search | POST /v1/tools/search，结构化候选，搜索摘要非原始证据 |
| Fetch | POST /v1/tools/fetch，受控 URL、正文快照和来源；需验证重定向、供应商及授权限制 |
| Embedding | BAAI/bge-small-zh-v1.5 本地 CPU 候选，独立于 DeepSeek，POC 验证模型许可证/版本/hash |

供应商文档：
- https://api-docs.deepseek.com/zh-cn/guides/vision/ ; https://api-docs.deepseek.com/updates/
- https://api-docs.deepseek.com/zh-cn/guides/asr/ ; https://api-docs.deepseek.com/zh-cn/api/ocr/
- https://api-docs.deepseek.com/zh-cn/guides/search/ ; https://api-docs.deepseek.com/zh-cn/guides/tool_calls/
- https://api-docs.deepseek.com/zh-cn/guides/thinking_mode/ ; https://api-docs.deepseek.com/zh-cn/guides/json_mode/
- https://api-docs.deepseek.com/zh-cn/api/create-response/ ; https://api-docs.deepseek.com/quick_start/pricing/

## 5. 成本与模型路由

按 [ADR-179](../adr/ADR-179.md)，长期直播账号模式保留调用授权、请求幂等、费用预留和结算，不设置常规调用本地金额上限。试用和评测另行授权。以下限额规则适用于受预算约束的调用。

按请求计量，不混用 Token、ASR 秒数、OCR 页数、成功搜索/抓取次数、供应商订阅费。记录币种、价格版本及汇率时点，Decimal 计算；实际用量与估算区分。当前价格仅供配置参考，不能硬编码限时优惠。预算预留同时锁日/月行（固定顺序），按照请求准入时北京时间窗口结算预留；跨日实际用量记录并对账，不能把已提交请求重复计入两天。计算最坏输入+最大输出（含 thinking 费用）及工具费用，按次独立预留。月预算不足亦暂停；实时 ASR/校对优先、用户研究单独并发额度，避免饿死；等待预算保护媒体依赖。默认 80% 提醒/节省模式候选；100% 拒绝新付费调用。未知费用需人工/供应商账单对账。价格信息不足时保守估算或禁用该付费能力，不视为免费。

DeepSeek 聊天 Token 按 ADR-260 使用版本化的峰谷与缓存价目：预留仍取高峰、缓存未命中上限；只有发送到完整响应处于同一已生效时段且缓存分类用量合计一致时才按对应价格记为 reported。跨边界、价目未生效或分类缺失时按高峰未命中上限记为 estimated，详细规则与账单核对边界见 ADR-260。

## 6. 数据库映射与实现顺序

冻结版本：provider_configs、prompt_versions、glossary_versions、agent_prompt_versions、agent_runs.input_manifest/model_snapshot。每轮模型请求通过 agent_runs + usage_reservations 的独立 request_key 和 usage_ledger 关联；tool_calls 是应用审计记录（call_no 唯一），evidence 追加快照；可恢复研究计划和检查点保存在 research_runs.plan / tasks.input_manifest（仅首次冻结的 manifest 不改写；运行检查点放 plan 或不可变版本/attempt 记录）。多轮完整 trace 使用 tool_calls 及脱敏结构化运行日志；若 POC 发现需要独立 model_calls/checkpoint 表，先提出 ADR 与 Alembic 迁移，不静默改数据库基线。Prompt 当前发布版本由事务切换 published/retired；唯一有效版本的并发不变量由 repository 锁及验证保证。

现行实现按 [AI](../../backend/src/finintel/ai/)、[转写](../../backend/src/finintel/transcription/)和[时间轴与总结](../../backend/src/finintel/timeline/)分工。后续任务复用 Compiler、Registry、Schema 校验及费用记录。运行 `backend/.venv/bin/python scripts/validate_ai_contracts.py` 可检查静态契约，真实质量按[评测要求](evaluation.md)单独验收。
