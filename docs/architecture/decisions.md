# 架构决策登记 V1.0

ARCH-01～14 已确认；ARCH-08/13 具体选型须 POC；ARCH-15～28 已确认；采集/录制/去重等 POC 保留；ARCH-29～42 已确认，数据库 POC 保留；ARCH-43～56 已确认，AI POC 保留；ARCH-57～70 已确认，全部 POC 保留；ARCH-71～84 已确认，全部 POC 保留。

ADR-015 已于 2026-12-14 按用户决策修订：平台采集不设请求预算和主机白名单；AI/金融付费
调用的费用预算、工具权限交集及全部安全 POC 保持不变。POC-03 的 Stage B2/B3 共用一份
授权信封，正式产品使用基于监控目标和平台凭证的持续授权。

ADR-016 已于 2026-12-14 接受，后由 ADR-025 部分修订：添加 B站或抖音账号后先执行自动
房间解析。ADR-058 允许未命中时手填，仍不处理 B站短号。B站保存标准 `room_id`，
抖音按 ADR-029 先查数字 UID 状态，开播后解析长期 `web_rid`，单次 `provider_room_id` 仅进入直播会话。

ADR-017 已于 2026-12-14 接受：抖音作品在授权浏览器中监听并截取首方作品接口响应；B站作品
通过已授权首方 API 直连。POC-03 与正式产品共用该 Adapter 通道、统一 DTO、身份校验和
失败语义，不得由业务层直接调用平台接口。

ADR-020 已于 2026-12-14 接受并通过真实 POC：B站作品按 `major.type` 分类，图文和文章统一
读取 `/x/polymer/web-dynamic/v1/opus/detail`；抖音按
`article_info/aweme_type/media_type/images/video` 分类。独立图文页未产生
`aweme/detail` 时，只允许从首方 `self.__pace_f` JSON 中读取精确 `awemeId`，不得解析
可见 DOM 文本。

ADR-021 已于 2026-12-14 按用户要求接受：正式 Collector 启动或执行平台数据任务前必须先
读取并验证已保存的 AES-256-GCM Storage State；有效时跨任务、进程和容器重启复用，只有
缺失、过期或无法解密时才创建一个 B站/抖音扫码会话。扫码失败和迟到结果不得覆盖旧状态。
M0-05 与 POC-03 已通过各自批准范围；2026-12-17 用户批准 Collector 专用数据库凭证角色，权限与迁移见 ADR-021。

ADR-022 已于 2026-12-14 按用户要求接受并完成 POC 离线实现：B站投稿视频只使用
`/x/space/wbi/arc/search`，投稿图文只使用
`/x/polymer/web-dynamic/v1/opus/feed/space`；POC-03 与正式 M2-01 均不再使用
`/x/polymer/web-dynamic/v1/feed/space`。正式 Adapter 仍待 M2-01 实施。

ADR-023 已于 2026-12-14 按用户要求接受并完成 POC 离线实现：抖音直播流获取不使用
Chromium，而是从加密 Storage State 直接读取 Cookie，在本地生成版本化 `a_bogus` 后请求
`live.douyin.com/webcast/room/web/enter/`。作品获取仍按 ADR-017/020/022/024 使用
Chromium：B站通过 BrowserContext 请求首方 API，抖音截取页面首方作品响应；真实抖音直播
直连复验仍需单独授权。

ADR-024 已于 2026-12-14 按用户要求接受并完成 POC 代码调整：B站专栏与图文统一为 Opus，
Adapter 对外一律归一为 `IMAGE_TEXT`；`type=1/0`、旧 `cv` 号保留为来源元数据。
`ARTICLE` 枚举继续服务抖音等明确区分文章的平台。

ADR-028 已于 2026-12-14 按用户要求接受：POC-03/CAP-07 不再要求 B站 Opus
`type=1` 历史专栏形态验收；只动态验收从 UID `2137589551` 最近作品发现的最新
`MAJOR_TYPE_OPUS` 新版图文。`1279068310513647637` 仅作为识别示例，不硬编码。
ADR-024 的类型归一规则继续保留。

ADR-029 已于 2026-12-14 按用户要求接受：抖音以 `sec_uid + 数字主播 UID` 为监控身份，
未开播时允许 `web_rid` 为空；先轮询首方用户直播状态，开播后用当次 `room_id` 经首方
`reflow` 解析长期 `web_rid`，校验身份后再进入 `web/enter` 录制。该决策修订 ADR-027 的
状态查询顺序，保留长期标识与会话标识分离、状态失败不清空绑定等规则。

ADR-030 已于 2026-12-14 按用户批准接受：抖音数字 UID 状态响应在 `status_code=0`、
`data` 为数组、至少一个有效 `user_live` 分组、所有分组和条目结构有效且目标数字 UID
不存在时映射为 `OFFLINE`。空 `data`、部分或全部结构损坏、网络、鉴权、风控和非零业务码
继续映射为 `UNKNOWN`；未开播不清空已有 `web_rid`，不执行 reflow 或录制。

ADR-031 已于 2026-12-14 按用户要求接受：CAP-11 验证采集边界安全；真实
`403 PERMISSION_DENIED` 使用独立、可撤销测试身份和受限目标，在 AT-018/M1-01 验证。
该短链要求随后由 ADR-033 删除；当前产品不支持平台短链。

ADR-032 已于 2026-12-14 按用户要求接受：实际业务仅处理公开可访问目标，不存在
私有/受限目标场景，因此取消真实 403、独立测试身份和受限目标的验收门槛。403 继续映射
`PERMISSION_DENIED/PERMISSION_REVIEW`，不得触发扫码、判为下播或覆盖旧凭证，但由离线
契约和故障注入验证；AT-018 的真实授权验证使用 401/平台明确登录失效、主动撤销和恢复。

ADR-033 已于 2026-12-14 按用户要求接受：不支持平台短链。手动链接导入只接受规范 HTTPS
直链；B站与抖音短链在解析阶段直接拒绝，不发起 DNS、HTTP、浏览器导航、重定向或媒体
请求。CAP-11 的浏览器地址固定和其他采集安全门槛保持不变。

ADR-034 已于 2026-12-14 按用户要求接受：DB-12 数据库角色、凭证边界、日志脱敏和 SQL
注入由 M0-02/M0-03 验证；媒体路径逃逸、符号链接和越权 Range 由 SEC-03/M2-04 在真实
媒体接口上验证。该拆分不降低任何后续安全门槛，M0-02 也不得引入未经验证的用户可控文件
路径接口。

2026-12-18 用户批准 ADR-035 可信局域网 HTTP 例外。标准 Compose 仍仅发布本机回环端口，当前部署叠加 `deploy/lan.compose.yaml`，同时绑定指定私有地址并强制密码。

ADR-036 已于 2026-12-14 按用户确认接受：App Shell 右下角状态栏新增全局平台授权状态入口，
持续展示 B站与抖音的脱敏授权状态，点击打开详情抽屉；系统设置继续保留完整凭证管理。
正式状态来自 M1-01 的 `GET /credentials`，不展示 Cookie、密文或二维码 URL；当前
Fake 环境只提供明确标记的离线预览，不读取或模拟真实凭证。

ADR-037 已于 2026-12-14 按用户确认接受：B站一个 BV 是发布容器，每个 P 以稳定
`cid` 建模为独立内容单元，`part_no` 只表示可变化的顺序；已知 BV 必须通过详情复查和
不可变清单差异发现后续新增 P。上传关系不等于语义连续，连续系列只能作为带证据的候选并由
用户确认，可跨 P 或跨 BV 但不能跨博主；引用保持内容单元与本地时间，新增 P 只生成
受影响任务和新汇总修订。实施规格见 `docs/architecture/bilibili-video-parts.md`。

ADR-038 已于 2026-12-14 按用户要求接受：抖音保持一个视频 ID 对应一个独立发布和
内容单元，不虚构多 P；不同视频 ID 之间可建立同一博主、带原文证据并由用户确认的语义
系列关系。新视频可触发追加、补齐、桥接或改序候选，但不能覆盖已确认关系；系列综合保留
各视频 ID 与本地时间，不拼成连续全局时间。实施规格见
`docs/architecture/douyin-video-series.md`。

2026-12-17 用户批准 ADR-039～041 的绑定字段与扫码互斥增量、本机专用授权通道、
凭证与授权事件原子提交。初始验证限离线和临时 PG17。随后按 [ADR-040](../adr/ADR-040.md)
批准本次 M1-01 本机受控授权部署和双平台登录、公开主页及房间只读核验，预算 0 元。
ARCH-71 的默认六服务 Compose 保持 Fake。显式授权配置增加独立出口服务，Collector 移除外网，
仅通过专用 Unix 套接字访问固定平台端点。不启用局域网、录制或付费。

ADR-025 已于 2026-12-14 按用户要求接受：直播间绑定原限自动模式，手填例外见 ADR-058；B站只保存标准
`room_id`，删除短号逻辑；抖音按 ADR-029 开播后自动解析长期 `web_rid`，单次开播
`provider_room_id` 只进入 `LiveSession`。当前规格见
`docs/architecture/live-room-binding-v2.md`。

ADR-026 已于 2026-12-14 按用户要求接受：B站直播使用授权 BrowserContext 请求官方直播
API；抖音直播使用授权 Chromium 页面自身生成 `web/enter` 请求，只截取该路径 JSON。
ADR-023 的纯 HTTP 抖音主路径被取代。

ADR-027 的查询顺序已由 ADR-029 修订。按数字 UID 查询开播状态，开播后经 reflow
解析长期 `web_rid`，状态判定遵循 ADR-030。未开播、状态未知或 `web/enter` 不可用
不得清空长期绑定，`provider_room_id` 仍只属于单次直播会话。

[ADR-046](../adr/ADR-046.md) 于 2026-12-17 按用户决定，正式产品和 POC-07 的网页搜索与抓取仅用 DeepSeek Search / Fetch，A 股行情、财报和公告必须共用一家数据源，默认同花顺 Financial-API，可切换至 Tushare，禁止两家交叉验证及自动切换。港股和美股的行情、财报及监管披露查询仅用长桥，取消独立 SEC EDGAR 接入。

[ADR-048](../adr/ADR-048.md) 于 2026-12-17 获用户接受。POC-04 本批 Codex 复核按人工等效计入开发门槛，独立质量评测保留至首次正式上线前。

[ADR-047](../adr/ADR-047.md) 于 2026-12-17 获用户接受。POC-04 采用 60 段独立盲听和 40 段 AI 辅助复核，分开统计，正式门槛保留。

[ADR-045](../adr/ADR-045.md) 于 2026-12-17 获用户接受。POC-04 保留模拟限流回归，真实限流转为正常运行观察，不阻塞验收。

ADR-043、ADR-044 于 2026-12-17 获用户接受。同一有效会话多页面共用 CSRF 令牌，登录时轮换。付费调用结果未知时暂停，允许取消，未对账前阻止重跑。相同回执幂等，冲突回执显式失败。

| ID | 状态 | 方案 |
|---|---|---|
| ARCH-01 | 已确认 | 模块化单体、独立进程、Docker Compose |
| ARCH-02 | 已确认 | Python 3.12 + FastAPI + Pydantic v2 |
| ARCH-03 | 已确认 | React + TypeScript + Vite，SPA |
| ARCH-04 | 已确认 | Tailwind + shadcn/ui + Lucide；统一设计令牌 |
| ARCH-05 | 已确认 | React Router + TanStack Query + Zustand |
| ARCH-06 | 已确认 | TanStack Table + ECharts + Monaco；安全 Markdown |
| ARCH-07 | 已确认 | PostgreSQL 17 + pgvector + pg_trgm；SQLAlchemy 2 + psycopg 3 + Alembic |
| ARCH-08 | 已确认 / 生产验证保留 | Procrastinate 3.12.0 PostgreSQL 队列 + 持久调度/补偿；M0-04 生产运行时门禁保留 |
| ARCH-09 | 已确认 | REST/OpenAPI + SSE；持久事件及重连补偿 |
| ARCH-10 | 已确认 | Playwright Chromium 授权 + 平台 adapter + FFmpeg 独立录制 |
| ARCH-11 | 已确认 | 本地文件卷 + PG 元数据，暂不引入对象存储 |
| ARCH-12 | 已确认 | 显式工作流 + 轻量 Agent runtime + provider/tool registry，DeepSeek 优先 |
| ARCH-13 | 已确认 / POC 门槛 | 中文混合检索 + 本地 embedding 候选 BGE-small-zh-v1.5 |
| ARCH-14 | 已确认 | uv/pnpm 锁版本、Docker Compose、自动化测试与日志脱敏；单仓库 |
| ARCH-15 | 已确认 / 保留相关 POC | 平台能力矩阵 + 统一 Adapter DTO/错误模型，官方授权优先 |
| ARCH-16 | 已确认 / 保留相关 POC | 按需隔离 Chromium 扫码，短时会话，加密 storage state，凭证与目标独立 |
| ARCH-17 | 已确认 / 保留相关 POC | 直播30秒/作品5分钟轮询建议，错峰、限频、退避、游标补偿 |
| ARCH-18 | 已确认 / 保留相关 POC | 平台/会话/录制/AI 状态分离，120秒明确下播、5分钟候选恢复窗口 |
| ARCH-19 | 已确认 / 保留相关 POC | 独立 RecorderSupervisor、唯一录制 lease/fencing、分段封存与重启恢复 |
| ARCH-20 | 已确认 / 保留相关 POC | 原始分段 MKV 候选、60秒目标、stream copy 优先、兼容 HLS 派生 |
| ARCH-21 | 已确认 / 保留相关 POC | 同一源音频旁路候选、30秒 PCM WAV、非流式 ASR、阻塞隔离 POC |
| ARCH-22 | 已确认 / 保留相关 POC | PTS/采样数/run 映射、gap 与分片级时间戳、按序聚合与迟到修订 |
| ARCH-23 | 已确认 / 保留相关 POC | 增量分页及历史回溯、平台 ID 幂等、多 P、链接导入安全 |
| ARCH-24 | 已确认 / 保留相关 POC | 分层本地指纹、候选审核；未评测近似阈值不自动合并 |
| ARCH-25 | 已确认 / 保留相关 POC | 分阶段分析复用、并发归并、可逆关联、旧版本引用及索引刷新 |
| ARCH-26 | 已确认 / 保留相关 POC | 音视频7天从采集完成起、依赖/共享引用保护、临时分片24h候选 |
| ARCH-27 | 已确认 / 保留相关 POC | 磁盘阈值/绝对空间/滞回、受控暂停与自动恢复，默认值待 POC |
| ARCH-28 | 已确认 / 保留相关 POC | 平台、录制、ASR、去重、清理和安全 POC/验收门槛 |

| ARCH-29 | 已确认 / 保留相关 POC | 单库 finintel schema；UUID、UTC timestamptz、numeric；Alembic 管理 |
| ARCH-30 | 已确认 / 保留相关 POC | Creator/PlatformAccount/Publication/Content 独立；复合FK及唯一直播平台 |
| ARCH-31 | 已确认 / 保留相关 POC | 物理 Blob + 逻辑 Artifact + 分片/依赖/墓碑 |
| ARCH-32 | 已确认 / 保留相关 POC | 可逆归并，冻结原始发布快照与旧ID；阶段复用 |
| ARCH-33 | 已确认 / 保留相关 POC | 稳定 Document + 不可变 Version + 当前指针；人工修改追加版本 |
| ARCH-34 | 已确认 / 保留相关 POC | 永久来源 Anchor 与冻结证据；事实/观点/事件/预测分离 |
| ARCH-35 | 已确认 / 保留相关 POC | 版本化财经实体、事件、核验、预测结果；历史时点对齐 |
| ARCH-36 | 已确认 / 保留相关 POC | 业务 Task/Attempt/DAG + 事务 Outbox；队列 POC 保留 |
| ARCH-37 | 已确认 / 保留相关 POC | SSE 提交顺序游标及断线快照补偿 |
| ARCH-38 | 已确认 / 保留相关 POC | 费用预留与追加账本，日/月双预算锁定 |
| ARCH-39 | 已确认 / 保留相关 POC | 中文预分词/GIN/trgm/结构查询 + 模型隔离向量/RRF；POC后索引 |
| ARCH-40 | 已确认 / 保留相关 POC | 媒体7天引用保护、文件/DB补偿、磁盘保护 |
| ARCH-41 | 已确认 / 保留相关 POC | pg_dump + 一致媒体清单 + 独立密钥备份、恢复演练 |
| ARCH-42 | 已确认 / 保留相关 POC | DDL/ORM/迁移/一致性测试；真实PG17验证门槛 |

| ARCH-43 | 已确认 / 保留相关 POC | 轻量 Agent Runtime + 确定性工作流；无自主数据库/外部写操作 |
| ARCH-44 | 已确认 / 保留相关 POC | 能力级 Provider Registry；DeepSeek Flash/Vision 优先，Pro 按需，供应商能力 POC |
| ARCH-45 | 已确认 / 保留相关 POC | Prompt Compiler 分层、可信指令与不可信数据分离、版本冻结 |
| ARCH-46 | 已确认 / 保留相关 POC | JSON Schema 2020-12 + Pydantic/领域语义校验；引用由 host 分配 |
| ARCH-47 | 已确认 / 保留相关 POC | 实时增量上下文、串行 Delta 提交、水位、缺口、迟到修订 |
| ARCH-48 | 已确认 / 保留相关 POC | 最终全局重建、分层总结、版本化部分完成与补充报告 |
| ARCH-49 | 已确认 / 保留相关 POC | 受控 Tool Registry、模式权限交集、只读工具/调用限额 |
| ARCH-50 | 已确认 / 保留相关 POC | 事实核验计划与结论分离、证据快照、as_of/事后口径 |
| ARCH-51 | 已确认 / 保留相关 POC | 专业金融数据 adapter + Decimal/注册计算函数；预测程序验证 |
| ARCH-52 | 已确认 / 保留相关 POC | RAG 中文混合检索、RRF、版本锚点与可选重排；Embedding POC |
| ARCH-53 | 已确认 / 保留相关 POC | 知识库/联网/深研模式冻结；有限研究计划、检查点及取消 |
| ARCH-54 | 已确认 / 保留相关 POC | 费用按次预留/结算、未知费用对账、任务优先级和模型路由 |
| ARCH-55 | 已确认 / 保留相关 POC | Prompt A/B、合成样本、真实财经评测、硬性安全回归门槛 |
| ARCH-56 | 已确认 / 保留相关 POC | AI-01～14 POC；模板与 Schema 版本化交付，不等于真实 API 已验证 |

| ARCH-57 | 已确认 / 保留相关 POC | 业务 Task/Attempt 为权威；Procrastinate 为可替换执行器，Outbox 至少一次 |
| ARCH-58 | 已确认 / 保留相关 POC | 显式版本化 DAG，动态 fan-out/有界 fan-in，部分结果不伪装成功 |
| ARCH-59 | 已确认 / 保留相关 POC | 短事务认领、heartbeat、单调 fencing；旧 Worker 禁止发布 |
| ARCH-60 | 已确认 / 保留相关 POC | 业务层统一重试、取消与暂停；未知外部费用先对账 |
| ARCH-61 | 已确认 / 保留相关 POC | 独立队列并发池，按供应商限流、博主公平及批任务老化 |
| ARCH-62 | 已确认 / 保留相关 POC | 持久 schedule occurrence，时区与补跑策略，报告可补充修订 |
| ARCH-63 | 已确认 / 保留相关 POC | REST /api/v1 + OpenAPI 3.1.1，资源式 DTO、任务异步回执 |
| ARCH-64 | 已确认 / 保留相关 POC | 稳定游标分页、幂等写入、版本条件更新、Problem Details |
| ARCH-65 | 已确认 / 保留相关 POC | 全局 SSE 持久事件，字符串游标、版本校验及快照恢复 |
| ARCH-66 | 已确认 / 保留相关 POC | AI 草稿事件独立语义，正式结果来自已提交版本 |
| ARCH-67 | 已确认 / 保留相关 POC | 同源会话/CSRF、媒体受控 Range/HLS、凭证不外泄 |
| ARCH-68 | 已确认 / 保留相关 POC | 前端生成客户端及契约 Mock，页面刷新不控制后台 |
| ARCH-69 | 已确认 / 保留相关 POC | 恢复扫描、业务一致性与调度观测；保留数据库扩展提案 |
| ARCH-70 | 已确认 / 保留相关 POC | FLOW-01～16 专项 POC/测试，开放接口和真实并发验证 |

| ARCH-71 | 已确认 / 保留相关 POC | 部署拓扑：六类常驻服务 + migrate/recover 一次性任务；仅 loopback 发布端口 |
| ARCH-72 | 已确认 / 保留相关 POC | 容器构建：锁依赖与镜像 digest；非root应用、只读根、最小挂载；双架构验证 |
| ARCH-73 | 已确认 / 保留相关 POC | 配置：Pydantic Settings、配置文件默认、DB版本化覆盖、secret files；默认真实调用禁用 |
| ARCH-74 | 已确认 / 保留相关 POC | 凭证：平台与供应商分离密钥；AES-256-GCM、版本化密钥轮换、独立备份 |
| ARCH-75 | 已确认 / 保留相关 POC | 访问安全：同源、Host/Origin、会话/CSRF、密码保护；远程必须 TLS+认证 |
| ARCH-76 | 已确认 / 保留相关 POC | 外部输入：SSRF/DNS/重定向、媒体沙箱、安全Markdown、工具权限、注入防御 |
| ARCH-77 | 已确认 / 保留相关 POC | 供应链：锁定上游commit、许可与NOTICE、SBOM、漏洞审核及镜像扫描 |
| ARCH-78 | 已确认 / 保留相关 POC | 观测：结构化日志、低基数指标、关联ID、脱敏、健康及告警 |
| ARCH-79 | 已确认 / 保留相关 POC | 灾难恢复：一致快照+Manifest、独立密钥、隔离恢复、epoch、未知费用对账 |
| ARCH-80 | 已确认 / 保留相关 POC | 测试体系：单元、契约、真实PG、Fake provider、E2E、故障注入、真实POC分层 |
| ARCH-81 | 已确认 / 保留相关 POC | POC优先：先授权/平台/录制/ASR、队列、数据库、Embedding，失败记录并评审 |
| ARCH-82 | 已确认 / 保留相关 POC | 开发路线：阶段门槛、任务DAG、需求追踪、可验收的小步交付 |
| ARCH-83 | 已确认 / 保留相关 POC | Codex规范：AGENTS.md、ADR、变更评审、证据报告、禁止伪造通过 |
| ARCH-84 | 已确认 / 保留相关 POC | 发布门槛：安全、迁移、备份演练、72h、双架构目标、人工授权及回归 |

## 2026-12-18 移动端增补

[ADR-055](../adr/ADR-055.md) 确认 React Native + Expo、局域网共享 HLS/Range、系统通知及独立研究片段。ARCH-26/40 的 7 天为默认期限，显式长期保留按资产及设备区分。原有验证门槛继续有效。

## 2026-12-18 视频与直播音画分析

[ADR-056](../adr/ADR-056.md) 确认默认检查视频和直播画面，按真实时间联合分析，独立永久保存有效关键帧。保持单路录制、实时 ASR 优先和 ADR-019 的平台字幕限制。新增 POC-08，保留 ADR-048 的上线质量要求。

[ADR-057](../adr/ADR-057.md) 记录 M1-01 抖音专属会话、重试与业务访问期间的本人验证。

[ADR-058](../adr/ADR-058.md) 允许自动解析未命中时手动补录，两平台经核验成功后锁定用户修改与重查。B站检查优先直查已存标准号或待核验手填号，无号时才读取空间资料。

[ADR-059](../adr/ADR-059.md) 明确直播与作品按平台共用调度、限流和本人验证。正常检测周期为 30 秒和 5 分钟，轮询候选须另行验证，不改变现有通道。

[ADR-060](../adr/ADR-060.md) 规定已启用账号的后台开播检测与工作台状态展示。检测不创建直播会话，不取流或录制。

[ADR-061](../adr/ADR-061.md) 规定博主归档、账号解绑及核验后同平台换绑。未封存直播期间禁止操作，保留历史归属。离线验证后已按用户要求部署到原本机演示环境。

[ADR-062](../adr/ADR-062.md) 将 AT-029 分阶段验收。M1-01 检查新增不自动回溯，M2-01 检查手动历史回溯并回归首次添加行为。

[ADR-063](../adr/ADR-063.md) 扩展 ADR-060，已核验的 LIVE 自动创建独立会话，保持取流、录制和付费处理关闭。

[ADR-064](../adr/ADR-064.md) 仅为用户授权的单个 B 站会话开放一次限时取流与录制，默认关闭。

[ADR-065](../adr/ADR-065.md) 允许当前已授权的 B 站会话持续录制到下播，不延续至下一场。

[ADR-066](../adr/ADR-066.md) 按受影响账号和实际录制状态执行管理操作，支持本场停录。

[ADR-067](../adr/ADR-067.md) 本场结束后的监控设置、停用和撤销。

[ADR-068](../adr/ADR-068.md) 未开播时立即执行管理操作，后台保留下播确认与媒体封存。

[ADR-069](../adr/ADR-069.md) 下播操作历史、未执行提醒及批量管理。

[ADR-070](../adr/ADR-070.md) 任务和直播历史记录删除。
[ADR-071](../adr/ADR-071.md) 直播录制时长与尚未生成的时间轴。

[ADR-072](../adr/ADR-072.md) 停录原因、重连保护和直播中未录制提醒。

[ADR-073](../adr/ADR-073.md) 直播详情默认播放与会话回看。

[ADR-074](../adr/ADR-074.md) M1-02 P0。B 站、抖音按直播监控开关自动录制每场，保留单场停录与权限守卫。

[ADR-075](../adr/ADR-075.md) 用户确认本场 B 站首次失败后的单次复核重录，保留失败证据与时间缺口。

[ADR-076](../adr/ADR-076.md) 保留真实 TS 时间间隔，独立映射录像，核验可信滚动录像前缀后恢复当前场次。

[ADR-077](../adr/ADR-077.md) M1-02 官方 HTTPS FLV 跳转校验、启动网络故障及进程退出后的对账与有界恢复。

[ADR-078](../adr/ADR-078.md) M1-02 用户批准的本场 B 站跳转诊断和指定失败复核，保留身份、域名和连接上限。

[ADR-079](../adr/ADR-079.md) M1-02 用户确认 B 站常态录制按可信来源链核验 CDN，按连续故障限制重连，保留旧运行和单场试录边界。

[ADR-080](../adr/ADR-080.md) M1-02 B 站主接口复核后按需换线和调用备用接口，统一真实 MKV 滚动与最终封存的毫秒边界。
