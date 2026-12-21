# FinIntel · 总体架构与技术栈选型 V1.0

- 状态：ARCH-01～84 全部获用户确认（全部 POC 保留）；ARCH-08 队列、ARCH-13 Embedding 具体实现保留 POC 门槛；不是已实施架构。
- 日期：2026-12-14
- 上游约束：PRD V1.2.9、UI/UX V1.2（UX-01～36；UI-033～034）、ADR-016、ADR-021。
- 范围：个人单用户、Docker Compose、3–5 位博主、最多 10 个监控目标账号；每位博主的直播与作品监控按平台独立开关；音视频默认 7 天、图片文字长期保留。
- 数据库架构已确认，DDL 须 PG17 实测；本轮不锁定 API endpoint 完整清单、去重阈值、精确依赖版本及模型供应商价格；不把未经验证的外部能力写为保证。

## 1. 架构原则

模块化单体 + 独立进程 + 持久任务 + 事件驱动。一个仓库、一个后端业务代码库，不为每个 Agent 建独立微服务；各进程按职责隔离；所有重要状态、产物和版本持久化。采集不依赖 AI；预算耗尽不停止采集；媒体保留受未完成依赖保护；应用默认只绑定宿主机 loopback。禁止绕过平台限制、访问控制或下载未经授权的内容。单机部署不是高可用集群，宿主机或磁盘故障需要备份恢复。

```mermaid
flowchart TD
  UI[Browser / React SPA] --> WEB[Web gateway / Nginx]
  WEB --> API[FastAPI]
  WEB --> MEDIA[Authorized media playback]
  API --> PG[(PostgreSQL + pgvector)]
  API --> FS[(Local media volume)]
  MEDIA --> FS
  SCHED[Scheduler / reconciliation] --> PG
  COL[Collector / recorder] --> PG
  COL --> FS
  COL --> PLAT[Bilibili / Douyin authorized adapters]
  COL --> FF[FFmpeg / ffprobe]
  PG --> WORK[AI / research / indexing workers]
  WORK --> PG
  WORK --> FS
  WORK --> PROVIDERS[Model / search / financial providers]
  API -->|SSE| UI
```

## 2. 推荐技术栈

| 层级 | 方案 | 说明 |
|---|---|---|
| 语言 | Python 3.12；TypeScript strict | 保守兼容基线，依赖及镜像需锁定并在目标 CPU 验证 |
| Web UI | React + Vite（SPA） | 不需要 SSR/SEO，生产静态构建 |
| UI | Tailwind CSS + shadcn/ui（Radix primitives）+ Lucide | 映射设计令牌，封装业务组件 |
| 客户端状态 | TanStack Query + Zustand | 服务端数据与本地 UI 偏好分离 |
| 路由 | React Router | 路由对象 ID、深链接、工作区标签页 |
| 表格 / 图表 / 编辑器 | TanStack Table + Apache ECharts + Monaco Editor | 大表按需虚拟化；编辑器懒加载；Markdown 安全渲染 |
| Markdown | react-markdown + remark-gfm + rehype-sanitize | 禁止不受信任 HTML/脚本；链接 URL 校验 |
| 媒体前端 | HTML5 video/audio + hls.js（非原生 HLS 时） | 本地授权播放；不假定 FFmpeg 所有编码都能被浏览器解码 |
| API | FastAPI + Pydantic v2 + Uvicorn | REST/OpenAPI；异步 I/O；长任务独立 Worker |
| DB | PostgreSQL 17 + pgvector + pg_trgm | 关系、JSONB、全文及向量查询；不把所有字段塞 JSONB |
| ORM / migration | SQLAlchemy 2.x + psycopg 3 + Alembic | schema 迁移与任务队列库迁移独立受控 |
| Queue | Procrastinate | PostgreSQL 持久任务、async 执行、retry/lock；需进行 POC；备选 Celery+Redis |
| Scheduler | 单实例调度进程 + DB 持久 schedule/occurrence | 可配置北京时间调度、重启补偿、唯一触发键；不依赖内存计时器保存状态 |
| 实时通信 | SSE + REST | 事件持久化、重连、游标与快照；浏览器授权使用专门短时交互或按需界面，不依赖 SSE 双向传输 |
| 平台授权 | Playwright Python + Chromium（按需授权浏览器） | 用户主动扫码；容器浏览器会话与凭证加密、平台适配器隔离 |
| 采集 | httpx + 平台 adapter；FFmpeg/ffprobe | 授权接口优先；媒体子进程独立监管 |
| AI | OpenAI Python SDK（兼容对话接口时）+ httpx（独立工具接口）+ Pydantic schema | provider/capability registry + 自建小型显式状态机；不采用重型 Agent 框架作为默认依赖 |
| Prompt | Jinja2 受限模板环境 + Pydantic/JSON Schema | 变量白名单，模板发布及运行版本锁定；禁止用户模板任意代码执行 |
| 检索 | jieba/财经词库预分词 + tsvector/GIN + pg_trgm + pgvector + RRF | 股票代码、数字和短词另有精确检索，不能单靠向量；本地 BGE-small-zh-v1.5 候选，CPU benchmark 后确认 |
| 金融计算 | pandas + NumPy + Decimal（适用金额/精确计算） | 不运行模型随意生成的 Python；白名单函数及输入校验 |
| 依赖 / 工具 | uv + pyproject.toml/uv.lock；pnpm + lockfile | 容器镜像固定版本/摘要、可复现构建 |
| 日志 / 测试 | structlog/标准 logging + pytest + Ruff + mypy；Vitest + React Testing Library + Playwright E2E | JSON 日志脱敏，trace_id/task_id；健康检查、指标、实际验收测试 |
| 部署 | Docker Compose + Nginx | 无 Kubernetes、默认无 Redis/ES/独立向量库；只对外暴露 Web 入口 |

Python 3.12、PostgreSQL 17 是建议兼容版本而不是宣称最新。Node 建议支持当前稳定 LTS 的 24 系列，实际版本与平台镜像在 POC 锁定。shadcn/ui 组件纳入仓库并依据 UI/UX V1.1 维护。Monaco、ECharts 等重组件延迟加载，不依赖 CDN。

## 3. 部署拓扑与职责

常驻 6 类服务：web、api、collector、worker、scheduler、db。worker 可根据队列隔离为 worker-realtime（ASR/增量）、worker-batch（总结/搜索/报告/索引），共享同一后端镜像；collector 管理最多五路 FFmpeg，不将数小时直播放入普通任务队列。登录浏览器在 collector 内独立子进程或独立按需服务（待 POC），不向公网暴露 CDP/VNC；禁止将 Cookie/授权状态送入前端日志、模型、普通任务 payload。迁移使用一次性 init 命令；本地 embedding 可先在受限 worker 中执行，必要时独立 profile。Web 端媒体通过 API 权限校验后内部转发，保护路径与 Range 请求；HLS 分片/编码兼容待测试。

## 4. 数据和任务可靠性

PostgreSQL 为业务真相来源；库任务状态与产品状态分离。每项产物有内容、输入版本、任务类型、提示词/模型/工具版本；唯一幂等键按业务对象与输入版本产生。用户主动重跑创建新的运行代次。任务投递使用同事务 outbox，派发器可重复投递且消费者幂等；若选定 queue 版本支持外部事务连接，评估直接原子投递，但不假定已适配 ORM。网络调用不得持有 DB 长事务。崩溃恢复必须检查 lease/heartbeat、持久化 checkpoint 及文件状态。外部 API 在超时后可能已计费，不能承诺 exactly-once 或盲目重复付费；记录未知账单并按能力核对。预算在请求前事务性预留，完成后结算，日/月任一超限阻止新付费请求；预算等待任务不占用 worker slot。

录制与文件元数据使用临时文件、原子 rename（同文件系统）、校验和与恢复扫描；DB 与磁盘并非同一事务，需要补偿。媒体按依赖及锁定管理 7 天清理，未完成转写/导出、预算等待媒体豁免；磁盘不足告警并受控暂停新采集。FFmpeg 只处理允许录制的媒体，优先 stream copy；必要时转换浏览器兼容回放格式。缺失片段、断流、时间戳不精确需显式标记。

SSE 将持久业务事件送达 Web，支持 event ID、心跳、重新连接；需设计可按发布顺序重放的 cursor，不能直接假设自增 ID 的提交顺序一致；游标过期或断流时先获取快照并同步增量。HTTP/SSE 连接与后台任务生命周期分离。

## 5. 数据模型边界（非 DDL）

Creator、PlatformAccount（被监控目标）、PlatformCredential（用户登录凭证，独立于监控目标）、LiveSession、Content（逻辑作品）、ContentPublication（平台发布实例）、ContentRelation（剪辑/关联）、Artifact/ArtifactVersion、TranscriptSegment、Intelligence/Claim、FinancialEvent、Viewpoint/Prediction、Evidence、Task/TaskRun、PromptTemplate/PromptVersion、UsageLedger/BudgetReservation、ResearchConversation/ResearchRun、Report、Schedule、Notification、EventOutbox。身份去重与财经事件聚合分开；同一作品保留各平台标题、链接、时间、封面等。合并/撤销后重建索引及统计，不破坏旧版本引用。图片、媒体、导出存本地卷；结构化正文、版本、索引在 PG；不默认引入 MinIO。

中文检索采用财经术语分词和精确代码/数值路径；pg_trgm 用于候选相似和部分匹配，不保证解决所有短词；语义向量按模型/维度/版本存储，变更触发重新索引，先评估精确向量检索，规模增长后采用 HNSW。BGE-small-zh-v1.5 是 CPU 候选而非已评测最佳模型，必要时试多语言模型和 reranker。

## 6. AI 及供应商边界

确定性 workflow 控制阶段依赖、版本、重试、预算；专业 Agent 仅在允许工具、次数、超时、费用范围内运行短循环。Prompt Compiler、Tool Registry、Provider Registry、Schema Validator、Budget Gate、Evidence Store 分离；模型结果通过结构验证与引用校验再入库。金融计算由确定性函数执行；工具调用参数强校验。网页、逐字稿、OCR 作为数据而非系统指令。知识库默认禁止搜索/金融实时工具，但可使用所配置的模型（若云模型则会发送必要上下文，UI 说明）；联网问答与深度研究按权限开启。无证券交易工具。

DeepSeek 官方更新日志及独立 OCR/ASR 文档已查询。ASR 文档上限 120 秒/8 MiB，首选 30 秒可调分片并按真实接口标记精度，不能假定支持流式或逐字时间戳。Flash 为文本分析默认；Pro 可选深研；Vision 单独能力适配，当前官方文档使用 deepseek-flash（已支持图像）；旧实验模型已退役，具体能力需 POC；embedding 使用独立 provider，不能假定 DeepSeek 提供 embedding。正式产品的网页搜索与抓取仅用 DeepSeek Search/Fetch。A 股行情、财报和公告必须共用一家数据源，默认同花顺 Financial-API，可切换至 Tushare，不交叉验证或自动回退。港股和美股的行情、财报及监管披露查询仅用 Longbridge。各供应商的接口实际权限、字段、价格、限频仍需 POC。没有 API key 或授权，不伪造调用结果。

## 7. 资源估算及测试目标

初始建议 4 核/8 GB（不含宿主系统额外占用，待测），较舒适 8 核/16 GB，无强制 GPU；远程模型做 ASR/LLM，本地 embedding 用 CPU。5 位博主每日各 2 小时、总码率 2.5 Mbps：录像每天 11.25 GB，7 天 78.75 GB（十进制）；不含作品视频、独立音频、缓存、备份、图片和长期文本。建议 150–250 GB 可用数据盘作为该情景规划值，按实际码率、上传内容及预算暂停积压调整。Docker Desktop macOS/ARM64、Linux amd64/arm64 镜像与 FFmpeg/浏览器兼容必须实测；不可宣称已达 72h 或实时延迟目标。

## 8. 代码组织（推荐结构，文件级细节待后续设计）

```text
FinIntel/
  apps/web/                 # React SPA
  backend/
    pyproject.toml
    src/finintel/
      entrypoints/          # api, collector, worker, scheduler
      modules/              # creators, contents, intelligence, research, prompts, tasks, settings
      workflows/            # deterministic stages and recovery
      agents/               # specialist agents
      providers/            # platform, model, search, financial
      infrastructure/       # db, queue, media, secrets, events
    migrations/
    tests/
  prompts/                  # default versioned prompt seeds
  schemas/                  # JSON schema contracts
  deploy/                   # Dockerfiles, nginx, compose profiles
  docs/                     # approved and proposed specs, ADR
  compose.yaml
  .env.example              # no real credentials
  AGENTS.md                 # later finalized
```

Modules own domain invariants; entrypoints orchestrate; providers translate external APIs; infrastructure has no AI decisions. Avoid circular imports and generic repositories that obscure transactional invariants. OpenAPI generated from backend then generate TS types; checked-in snapshot and CI drift check; backend is authority. UI mock fixtures visibly labeled and never silently used in real mode.

## 9. 第一轮决策清单（均已确认，ARCH-08/13 具体实现待 POC）

| ID | 推荐方案 |
|---|---|
| ARCH-01 | 模块化单体、独立进程、Docker Compose |
| ARCH-02 | Python 3.12 + FastAPI + Pydantic v2 |
| ARCH-03 | React + TypeScript + Vite，SPA |
| ARCH-04 | Tailwind + shadcn/ui + Lucide；统一设计令牌 |
| ARCH-05 | React Router + TanStack Query + Zustand |
| ARCH-06 | TanStack Table + ECharts + Monaco；安全 Markdown |
| ARCH-07 | PostgreSQL 17 + pgvector + pg_trgm；SQLAlchemy 2 + psycopg 3 + Alembic |
| ARCH-08 | Procrastinate PostgreSQL 队列 + 持久调度/补偿；如 POC 不达标评审 Celery+Redis |
| ARCH-09 | REST/OpenAPI + SSE；持久事件及重连补偿 |
| ARCH-10 | Playwright Chromium 授权 + 平台 adapter + FFmpeg 独立录制 |
| ARCH-11 | 本地文件卷 + PG 元数据，暂不引入对象存储 |
| ARCH-12 | 显式工作流 + 轻量 Agent runtime + provider/tool registry，DeepSeek 优先 |
| ARCH-13 | 中文混合检索 + 本地 embedding 候选 BGE-small-zh-v1.5 |
| ARCH-14 | uv/pnpm 锁版本、Docker Compose、自动化测试与日志脱敏；单仓库 |

## 10. 下一轮及 POC 门槛

先验证两平台合法授权、持续监听、录制与下载能力；扫码界面、cookie 生命周期、错误区分、容器 CPU 架构兼容。然后验证 5 并发录制、断流、重启、AI 限流及预算等待；真实 ASR 的时间精度/RTF、收费及并发；队列 kill/retry/outbox 幂等与调度补偿；中文短词/股票代码/语义召回质量；财务数据权限及数字口径。未通过的能力必须降级或调整设计，不隐式改变已批准产品目标。下轮拟讨论平台适配器协议、直播状态机、录制分片、跨平台指纹、错误与回退策略。没有执行外部 API 或 Docker 环境的真实 POC。

## 11. 参考官方文档（供后续实现核对）

- React SPA: https://react.dev/learn/build-a-react-app-from-scratch
- FastAPI: https://fastapi.tiangolo.com/
- PostgreSQL/pgvector: https://github.com/pgvector/pgvector ; https://www.postgresql.org/docs/17/pgtrgm.html
- Procrastinate: https://procrastinate.readthedocs.io/en/stable/ ; https://procrastinate.readthedocs.io/en/stable/howto/production/external_connection.html
- Celery Redis alternative: https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html
- Playwright: https://playwright.dev/python/docs/auth
- FFmpeg: https://ffmpeg.org/documentation.html
- DeepSeek: https://api-docs.deepseek.com/zh-cn/updates/ ; https://api-docs.deepseek.com/zh-cn/guides/asr/ ; https://api-docs.deepseek.com/zh-cn/api/ocr/
- Embedding candidate: https://huggingface.co/BAAI/bge-small-zh-v1.5

本轮查询资料仅证明相应已公开能力，不代表账户权限、价格、版本组合或业务性能已验证。

## 12. V0.2 变更

用户确认 ARCH-01～14，保留队列和 Embedding POC；平台采集与媒体详细提案见 `capture-media.md`，ARCH-15～28 已在 V0.3 确认。原 V0.1 保留。

## V0.3 更新
采集参考项目见 `capture-references.md`；数据库设计见 `database/design.md`，ARCH-29～42 已确认，DDL 尚未实测。AI 架构提案见 `../ai/ai-runtime.md` 等，ARCH-43～56 已确认，AI POC 保留。

## V0.5 更新
任务/API/SSE 提案见 `task-runtime.md`、`scheduling.md`、`api.md`、`sse.md`、根目录 `openapi.yaml`；ARCH-57～70 已确认。旧 DDL 保持不变，新增数据库扩展设计已批准但仍需迁移验证。

最终工程补充：见 `docs/architecture/security.md`、`deployment.md`、`configuration.md`、`observability.md` 与 `docs/development/`。本轮没有执行生产服务。
