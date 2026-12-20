# FinIntel — Codex repository instructions

## 任务入口
先读 `START-HERE.md`、`docs/architecture/decisions.md` 和 `docs/development/backlog.yaml`。每次只实现一个明确 ID（或用户明确批准的一组），遵守依赖与 POC gate；先读关联 PRD BR/AT、UI、领域契约和 ADR。用户新决策 > 已批准决策/PRD/UI > 对应版本化契约 > 建议参数；冲突记录 ADR，不自行扩大范围。ARCH-01～84 全部已批准，所有 POC 门槛保留；允许离线设计/POC准备，不自动运行真实服务。

## 必守架构和业务规则
- 单用户本地 Compose；Python 3.12/FastAPI/Pydantic/SQLAlchemy/Alembic、React/TS/Vite、PG17。模块化单体，录制独立于 AI。队列/Embedding 仍须 POC；不擅加 Redis/K8s 或更换模型。
- 同博主多个平台账号、唯一直播平台；逻辑作品和发布记录分离，去重可逆，阶段复用需输入配置等价。不可因音频相同忽略新增图表。
- 原始识别/证据不可变；版本、引用、事件、任务和费用须一致；数字由 Python 计算；不得伪造逐字时间戳或事实；迟到结果不得覆盖最新人工修改。
- 业务 Task 是权威；Outbox 至少一次，fence 防止过期写入，外部副作用可能重复，未知费用先对账。预算等待不能丢弃媒体。音视频7天、图片/文字永久；媒体依赖/hold 优先。
- 所有数据访问、工具和外部调用通过 adapter/registry，权限交集由程序执行；不执行模型提供的任意 SQL/Python/Shell。仅授权内容，遵守平台条款，禁止绕过验证码/DRM/访问限制及自动关注、评论、交易。

## 平台资源换域（ADR-015、ADR-145）
- 授权、博主资料、直播发现、录制和后续作品采集均不得用固定 CDN 节点、域名后缀或标签正则筛掉平台实际返回的匿名资源。不得用逐个补域名修复换域故障。
- 匿名资源与凭证接收范围分开。保留官方身份与房间核验、逐跳公网解析、TLS、对端和凭证隔离。新增业务域名限制须记录必要性、误伤风险、回滚与换域回归测试，并经用户审核。

## 开发测试部署保护（强制）
- 提交、推送代码和构建镜像不改变正在运行的录制，可以直接执行；真正部署前执行本节门禁。任何会停止、重启、重建或替换 `collector`，改变其镜像、源码、环境、挂载、网络或独占卷，以及对数据库持锁或占用共享磁盘、CPU、出口并可能影响在途直播录制的操作，执行前必须先以只读方式检查实际部署目标。无法确认是否影响时按受影响处理。`web`、`api`、`worker` 可独立更新的前提是命令不会顺带重建 `collector`；禁止用整栈 `docker compose up`、`down`、`--remove-orphans`、重启 Docker 等方式绕过门禁。
- 受保护对象为抖音或 B 站上除下方唯一豁免对象外的：未结束直播会话（`state` 为 `ACTIVE`、`SUSPECT_END` 或 `FINALIZING`）；直播监控仍可能处于直播中的账号（`monitor_cursors.kind='live'` 且 `state` 为 `LIVE`、`UNKNOWN`，或 `cursor_data.last_known='LIVE'`）；未结束的录制运行（`recording_runs.ended_at IS NULL`，含启动、录制、等待续录和停止封存）；以及尚未过期的录制租约（`recording_leases.expires_at > clock_timestamp()`）。
- 唯一豁免必须同时满足：`creators.name` 精确等于 `申明辉`，且账号属于抖音 `web_rid='15600057606'`，或属于 B 站标准房间 `room_id='8877477'`。仅名称相同但房间不同、仅房间相同但名称不同、房间字段缺失或绑定发生变化时，一律受保护；不得按平台昵称、直播标题或名称子串豁免。
- 检查发现任何受保护对象时，必须在发出停止、重启或部署命令前退出该部署步骤，报告受保护的博主、平台和对象类型，不执行停录、封存、删除、清理、改挂载或强制重启。只能等待对象自然结束并重新检查通过，或取得用户对该次操作范围的明确新授权。此前的提交或测试部署授权不视为允许打断其他博主。
- 门禁通过后只执行必要的目标服务更新，不用整栈重建。最终回复必须写明门禁检查结果、是否仅豁免了申明辉的直播或录制；被门禁阻止时，可以继续提交、推送和构建，但不得把镜像部署到正在承载受保护直播或录制的实例。
- 本节是 Codex 在对话中执行提交、构建和部署时的指令约束，不是运行时强制门禁。直接由人执行 Docker 命令不受仓库文件拦截，检查到重启命令执行之间也仍可能出现新直播；需要自动阻断或绝对并发保证时，必须另行实现只读检查 CLI 与部署包装脚本，或 Collector 的运行期排空/交接机制。

## 工程执行
- 小步提交。先检查已有文件和测试，提供计划、实现、测试、更新文档；不批量生成空壳或伪实现。不存在的 endpoint/数据不可用应明确报错，不用虚假成功掩盖。
- Python: uv锁定、Ruff、mypy、pytest；TypeScript strict、pnpm锁定、ESLint/Prettier、Vitest、Playwright。边界强类型，async I/O，CPU/FFmpeg隔离，不在事务内等待外部调用。所有时间 aware UTC，业务 Asia/Shanghai，金额 Decimal。
- 新 API 先修改/评审 OpenAPI、DTO和契约样本；生成 TS 类型，禁止手写重复类型；数据库只用 Alembic 增量，原始参考 DDL 不直接用于正式库。改 Prompt/Schema 必须同步版本、manifest、评测。旧版本兼容或显式迁移。
- 测试默认 Fake、fixture、临时 DB，禁止真实账号/付费/平台网络，除非用户显式授权具体 POC、预算和范围。不得把 mock、静态 lint、跳过测试当通过；记录命令、退出码、证据及未测事项。
- 不读取/输出真实密钥到模型、日志、Git 或测试快照。用 `.env.example` 和 secret file 引用；不运行 destructive restore、清理、生产迁移、`docker compose down -v`，不自动开放公网。不得禁用浏览器沙箱以掩盖 POC 失败。
- 修改安全、供应商、数据库、工作流语义或已确认产品范围须 ADR + 测试 + 用户审核。开源复用记录 commit、文件、许可、NOTICE、SBOM；不直接复制三个参考项目的数据库/前端。

## 完成定义
列出任务ID、变更文件、验收条目、实际测试命令/结果、遗留风险/未测、迁移与回滚影响、下一未阻塞任务；更新 `docs/development/progress.yaml`（只有实际证据才标 passed）。没有真实运行权限时标 blocked 或 mock-only。禁止承诺未实现的功能。
