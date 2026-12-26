# FinIntel 总体架构

当前工程采用单用户本地 Compose。ARCH-01～84 已确认，各 POC 只证明已验收范围。先查[运行拓扑](deployment.md)、[业务入口](api-endpoints.md)、[任务](task-runtime.md)与[现行 Web 清单](../design/web-current.md)。架构目标中的作品、研究、财经增强和移动端另按[依赖与计划](../development/backlog.yaml)实施。

设计规模为 3～5 位博主、最多 10 个监控目标账号。各平台的直播与作品监控独立开关。音视频默认 7 天并服从依赖保护，图片文字长期保留。

## 1. 架构原则

模块化单体 + 独立进程 + 持久任务 + 事件驱动。一个仓库、一个后端业务代码库，不为每个 Agent 建独立微服务；各进程按职责隔离；所有重要状态、产物和版本持久化。采集不依赖 AI；预算耗尽不停止采集；媒体保留受未完成依赖保护；应用默认只绑定宿主机 loopback。禁止绕过平台限制、访问控制或下载未经授权的内容。单机部署不是高可用集群，宿主机或磁盘故障需要备份恢复。

```mermaid
flowchart TD
  UI[Browser / React SPA] --> WEB[Web gateway / Nginx]
  WEB --> API[FastAPI]
  API --> MEDIA[Authorized media playback]
  API --> PG[(PostgreSQL + pgvector)]
  API --> FS[(Local media volume)]
  MEDIA --> FS
  SCHED[Scheduler / reconciliation] --> PG
  COL[Collector / recorder] --> PG
  COL --> FS
  COL --> PLAT[Bilibili / Douyin authorized adapters]
  COL --> FF[FFmpeg / ffprobe]
  PG --> WORK[Worker / batch workers]
  WORK --> PG
  WORK --> FS
  WORK --> PROVIDERS[Model / search / financial providers]
  API -->|SSE| UI
```

## 2. 技术栈与规划

精确依赖按 [Python 锁文件](../../backend/uv.lock)、[Web 包配置](../../apps/web/package.json)与 [pnpm 锁文件](../../apps/web/pnpm-lock.yaml)核对。Web 的 Node 范围为 `>=22.22.0 <23`，包管理器由 `packageManager` 固定。

| 层级 | 方案 | 说明 |
|---|---|---|
| 语言 | Python 3.12；TypeScript strict | 保守兼容基线，依赖及镜像需锁定并在目标 CPU 验证 |
| Web UI | React + Vite（SPA） | 不需要 SSR/SEO，生产静态构建 |
| UI | Tailwind CSS + shadcn/ui（Radix primitives）+ Lucide | 映射设计令牌，封装业务组件 |
| 客户端状态 | TanStack Query + Zustand | 服务端数据与本地 UI 偏好分离 |
| 路由 | React Router | 路由对象 ID、深链接、工作区标签页 |
| 表格 / 图表 / 编辑器 | TanStack Table + Apache ECharts + Monaco Editor | 后续规划，当前 Web 未引入这些依赖 |
| Markdown | react-markdown + remark-gfm + rehype-sanitize | 规划方案。禁止不受信任 HTML/脚本，校验链接 URL |
| 媒体前端 | HTML5 video/audio + hls.js（非原生 HLS 时） | 本地授权播放；不假定 FFmpeg 所有编码都能被浏览器解码 |
| API | FastAPI + Pydantic v2 + Uvicorn | REST/OpenAPI；异步 I/O；长任务独立 Worker |
| DB | PostgreSQL 17 + pgvector + pg_trgm | 关系、JSONB、全文及向量查询；不把所有字段塞 JSONB |
| ORM / migration | SQLAlchemy 2.x + psycopg 3 + Alembic | schema 迁移与任务队列库迁移独立受控 |
| Queue | Procrastinate | [ADR-002](../adr/ADR-002.md) 选定 3.12.0，业务 Task/Attempt 持有执行事实 |
| Scheduler | 单独进程 + PostgreSQL | 依赖释放、投递、清理补偿及巡检已接入，周期报告 occurrence 仍属规划 |
| 实时通信 | SSE + REST | 事件持久化、重连、游标与快照；浏览器授权使用专门短时交互或按需界面，不依赖 SSE 双向传输 |
| 平台授权 | Playwright Python + Chromium（按需授权浏览器） | 用户主动扫码；容器浏览器会话与凭证加密、平台适配器隔离 |
| 采集 | httpx + 平台 adapter；FFmpeg/ffprobe | 授权接口优先；媒体子进程独立监管 |
| AI | httpx + Pydantic / JSON Schema | provider/capability registry + 自建小型显式状态机；不采用重型 Agent 框架作为默认依赖 |
| Prompt | [Prompt Compiler](../../backend/src/finintel/ai/prompts.py) | 可信指令与不可信数据分离，拒绝 Jinja 语法，发布与运行版本冻结 |
| 检索 | jieba/财经词库预分词 + tsvector/GIN + pg_trgm + pgvector + RRF | 股票代码、数字和短词另有精确检索，不能单靠向量；本地检索已做 [POC-06](../development/poc/POC-06/report.md)，产品接入在 M4-01 |
| 金融计算 | 金额使用 Decimal，pandas 与 NumPy 属于规划 | 不运行模型随意生成的 Python；白名单函数及输入校验 |
| 依赖 / 工具 | uv + pyproject.toml/uv.lock；pnpm + lockfile | 容器镜像固定版本/摘要、可复现构建 |
| 日志 / 测试 | 标准 logging + pytest + Ruff + mypy；Vitest + React Testing Library + Playwright E2E | JSON 日志脱敏，trace_id/task_id；健康检查、指标、实际验收测试 |
| 部署 | Docker Compose + Nginx | 无 Kubernetes、默认无 Redis/ES/独立向量库；只对外暴露 Web 入口 |

## 3. 部署拓扑与职责

[Compose](../../compose.yaml)将主 Worker 与两个批处理 Worker 分开，录制和浏览器授权由 Collector 独立监管。授权通道可增加隔离的出口服务。数据库迁移、启动恢复使用一次性任务。Web 不挂载媒体，通过 API 鉴权读取回放。不得公开 CDP/VNC，禁止将 Cookie 或授权状态送入前端日志、模型和普通任务。

## 4. 数据和任务可靠性

PostgreSQL 为业务真相来源；库任务状态与产品状态分离。每项产物有内容、输入版本、任务类型、提示词/模型/工具版本；唯一幂等键按业务对象与输入版本产生。用户主动重跑创建新的运行代次。任务投递使用同事务 outbox，派发器可重复投递且消费者幂等。网络调用不得持有 DB 长事务。崩溃恢复必须检查 lease/heartbeat、持久化 checkpoint 及文件状态。外部 API 在超时后可能已计费，不能承诺 exactly-once 或盲目重复付费；记录未知账单并按能力核对。预算在请求前事务性预留，完成后结算，有限额的试用受日/月门槛约束，长期账号模式按 [ADR-179](../adr/ADR-179.md) 记账和对账。预算等待任务不占用 Worker 槽位。

录制与文件元数据使用临时文件、原子 rename（同文件系统）、校验和与恢复扫描；DB 与磁盘并非同一事务，需要补偿。媒体按依赖及锁定管理 7 天清理，未完成转写/导出、预算等待媒体豁免；磁盘不足告警并受控暂停新采集。FFmpeg 只处理允许录制的媒体，优先 stream copy；必要时转换浏览器兼容回放格式。缺失片段、断流、时间戳不精确需显式标记。

SSE 将持久业务事件送达 Web，支持 event ID、心跳、重新连接；使用按提交顺序重放的[事件游标](sse.md)，不能直接假设自增 ID 的提交顺序一致；游标过期或断流时先获取快照并同步增量。HTTP/SSE 连接与后台任务生命周期分离。

## 5. 数据模型边界（非 DDL）

Creator、PlatformAccount（被监控目标）、PlatformCredential（用户登录凭证，独立于监控目标）、LiveSession、Content（逻辑作品）、ContentPublication（平台发布实例）、ContentRelation（剪辑/关联）、Artifact/ArtifactVersion、TranscriptSegment、Intelligence/Claim、FinancialEvent、Viewpoint/Prediction、Evidence、Task/TaskRun、PromptTemplate/PromptVersion、UsageLedger/BudgetReservation、ResearchConversation/ResearchRun、Report、Schedule、Notification、EventOutbox。身份去重与财经事件聚合分开；同一作品保留各平台标题、链接、时间、封面等。合并/撤销后重建索引及统计，不破坏旧版本引用。图片、媒体、导出存本地卷；结构化正文、版本、索引在 PG；不默认引入 MinIO。

中文检索采用财经术语分词和精确代码/数值路径；pg_trgm 用于候选相似和部分匹配，不保证解决所有短词；语义向量按模型/维度/版本存储，变更触发重新索引，先评估精确向量检索，规模增长后采用 HNSW。BGE-small-zh-v1.5 是 CPU 候选而非已评测最佳模型，必要时试多语言模型和 reranker。

## 6. AI 及供应商边界

确定性 workflow 控制阶段依赖、版本、重试、预算；专业 Agent 仅在允许工具、次数、超时、费用范围内运行短循环。Prompt Compiler、Tool Registry、Provider Registry、Schema Validator、Budget Gate、Evidence Store 分离；模型结果通过结构验证与引用校验再入库。金融计算由确定性函数执行；工具调用参数强校验。网页、逐字稿、OCR 作为数据而非系统指令。知识库默认禁止搜索/金融实时工具，但可使用所配置的模型（若云模型则会发送必要上下文，UI 说明）；联网问答与深度研究按权限开启。无证券交易工具。

实际模型、价格与凭据来源见[配置管理](configuration.md)，调用规则见[AI 运行时](../ai/ai-runtime.md)及[提示词治理](prompt-governance.md)。ASR 按真实音频分片处理，不伪造逐字时间戳。检索与金融工具遵循[工具注册与供应商约束](../ai/tool-registry.md)，未授权或不具备能力时明确说明缺失。

## 7. 资源估算及测试目标

初始建议 4 核/8 GB（不含宿主系统额外占用，待测），较舒适 8 核/16 GB，无强制 GPU；远程模型做 ASR/LLM，本地 embedding 用 CPU。5 位博主每日各 2 小时、总码率 2.5 Mbps：录像每天 11.25 GB，7 天 78.75 GB（十进制）；不含作品视频、独立音频、缓存、备份、图片和长期文本。建议 150–250 GB 可用数据盘作为该情景规划值，按实际码率、上传内容及预算暂停积压调整。Docker Desktop macOS/ARM64、Linux amd64/arm64 镜像与 FFmpeg/浏览器兼容必须实测；不可宣称已达 72h 或实时延迟目标。

## 8. 代码入口

| 工作 | 起点 |
|---|---|
| 前端 | [Web 源码](../../apps/web/src/)、[界面规范](../design/web-consistency.md) |
| 接口与任务 | [FastAPI](../../backend/src/finintel/main.py)、[独立进程](../../backend/src/finintel/entrypoints/)、[运行时](../../backend/src/finintel/runtime/) |
| 授权、直播与媒体 | [auth](../../backend/src/finintel/auth/)、[collection](../../backend/src/finintel/collection/)、[recording](../../backend/src/finintel/recording/) |
| 转写、时间轴与总结 | [transcription](../../backend/src/finintel/transcription/)、[timeline](../../backend/src/finintel/timeline/)、[AI 服务](../../backend/src/finintel/ai/) |
| 模型与数据 | [ORM](../../backend/src/finintel/db/)、[Alembic](../../backend/alembic/versions/)、[提示词](../../prompts/manifest.yaml)、[Schema](../../schemas/) |

## 9. 决策与验证

[架构登记](decisions.md)保留 ARCH-01～84，具体变化查[ADR](../adr/README.md)。[POC 矩阵](../development/poc-matrix.md)和[验收映射](../development/traceability.md)记录验证要求，历史证据不能扩展到未测架构、真实账号、调用费用和持续负载。

## 10. 设计阶段参考资料

- React SPA: https://react.dev/learn/build-a-react-app-from-scratch
- FastAPI: https://fastapi.tiangolo.com/
- PostgreSQL/pgvector: https://github.com/pgvector/pgvector ; https://www.postgresql.org/docs/17/pgtrgm.html
- Procrastinate: https://procrastinate.readthedocs.io/en/stable/ ; https://procrastinate.readthedocs.io/en/stable/howto/production/external_connection.html
- Celery Redis alternative: https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html
- Playwright: https://playwright.dev/python/docs/auth
- FFmpeg: https://ffmpeg.org/documentation.html
- DeepSeek: https://api-docs.deepseek.com/zh-cn/updates/ ; https://api-docs.deepseek.com/zh-cn/guides/asr/ ; https://api-docs.deepseek.com/zh-cn/api/ocr/
- Embedding candidate: https://huggingface.co/BAAI/bge-small-zh-v1.5

2026-12-13 补充查阅的资料仅用于设计，正式接入前重新核对接口和权限。

- [Compose 启动顺序与依赖健康](https://docs.docker.com/compose/how-tos/startup-order/)和 [Compose 规范](https://github.com/compose-spec/compose-spec/blob/main/spec.md)
- [Playwright Python 容器、非 root 用户与浏览器沙箱](https://playwright.dev/python/docs/docker)
- PostgreSQL 17 [一致性备份与快照](https://www.postgresql.org/docs/17/app-pgdump.html)和[恢复](https://www.postgresql.org/docs/17/app-pgrestore.html)
- [Codex 仓库指令与迭代开发](https://developers.openai.com/cookbook/examples/codex/iterating-development-workflows-with-codex)

三个采集参考仓库的提交、许可、依赖、SBOM 和风险见[采集参考](capture-references.md)和 [POC-00](../development/poc/POC-00/)。禁止整体复制，静态检查不能证明真实平台能力。

以上为原设计参考。V0.2～V0.5 依次补充[平台采集](capture-media.md)、[数据库](database/design.md)、[AI](../ai/ai-runtime.md)与[任务运行时](task-runtime.md)。各阶段的设计、迁移与验收范围见相应文档。
