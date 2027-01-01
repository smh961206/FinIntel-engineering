# 架构决策与修订入口

ARCH-01～84 已确认。表中保留初始方向和候选项，实施时核对下表修订、[逐项 ADR 及审批状态](../adr/README.md)与当前代码。提案、历史授权和旧验收不能作为新操作授权。后续决策只维护 ADR 正文和索引，跨模块变更更新这里的对应行。

| 关注点 | 现行修订与代码入口 |
|---|---|
| 需求与交互 | [ADR-312](../adr/ADR-312.md) 确认导航、按来源返回与需求追溯。[ADR-332](../adr/ADR-332.md) 移除任务详情加宽和模板目录单独收起操作。[ADR-333](../adr/ADR-333.md) 统一 Web 时间和费用的显示精度。查[基线](../product/confirmed/README.md)和[全端规范](../design/experience.md)。 |
| 已有功能简化 | [ADR-326](../adr/ADR-326.md) 确认 P0、P1 并入原任务，P2 随改随验。[首批实施](../development/ADR-326.md)先核验再确认停录，旧录制器无法核验时等待下播。 |
| 采集与处理目标 | [ADR-335](../adr/ADR-335.md) 补充断流恢复与待归档回看。[ADR-313](../adr/ADR-313.md) 规范多账号、独立采集、回放缺口、处理方案和提速。D09-12 [正式总结首次冻结](../development/M1-transition-20261229.md)允许纯排版并行，已在本机发布，待自然关场验证。下表原有链路按实际交付保留。 |
| 工程、研究与运行目标 | [ADR-336](../adr/ADR-336.md) 确认系统设置八区、单项保存和生效范围。[ADR-314](../adr/ADR-314.md) 约束平台请求、版本、引用、隐私、清理与恢复。 |
| 任务交付与恢复 | [ADR-316](../adr/ADR-316.md) 按本步产出和本轮正式发布判定成功。直播评测异常支持受限归档。已按上限核账的合格交付待核可单独人工结案或重新关注。材料缺口、空识别、本地来源、费用及评测结论分别核对。实施与验收见 [M1-07](../development/M1-07-delivery-316.md)。 |
| Worker 发布与恢复 | [ADR-315](../adr/ADR-315.md) 规定单实例排空、断点复用、费用核对与新旧任务并行推进的验收范围。见 [P0 M1-14](../development/M1-14.md)。 |
| 个人组网 | [ADR-341](../adr/ADR-341.md) 限当前 Mac 个人设备的 HTTPS 访问与独立回退。 |
| 家庭服务器 | [ADR-350](../adr/ADR-350.md) 规定 home-dev 直接推送 GitHub。[ADR-348](../adr/ADR-348.md) 限定原负责人前台自动恢复。[ADR-347](../adr/ADR-347.md) 规定前序交付公开确认与待推记录。[ADR-345](../adr/ADR-345.md) 限定共享 Fake TEST 自动更新。[ADR-344](../adr/ADR-344.md) 约束 AMD64 采集器和迁移期备份。[ADR-343](../adr/ADR-343.md) 规定开发主线及单库交接。[ADR-342](../adr/ADR-342.md) 约束两端交接、固定文件版本和生产迁移条件。 |
| 开发协作 | [ADR-351](../adr/ADR-351.md) 限定两项目的派单、脱敏回执与单写汇总，需单独启用。[ADR-340](../adr/ADR-340.md) 恢复会话与原地接入。[ADR-339](../adr/ADR-339.md) 开工检查和只读看板。[ADR-338](../adr/ADR-338.md) 补充离线证据、集成队列、发布核销与安全回收。[ADR-337](../adr/ADR-337.md) 同机多工作树任务认领、范围核对、资源队列和在途保护。 |
| 开发资源调度 | [ADR-349](../adr/ADR-349.md) 在原执行锁内复核双样本及本地内存，保留录制优先。 |
| 工程资料 | [ADR-310](../adr/ADR-310.md) 明确[四层资料结构](../../START-HERE.md#四层资料结构)和按任务查阅方式，适用于 ARCH-82、83。 |
| 录制与分析并发 | [ADR-311](../adr/ADR-311.md) 时间轴发布与录制续租分开加锁，按轨恢复，区分分段过期、分章缺引和材料覆盖。 |
| 关场音频完整性 | [ADR-327](../adr/ADR-327.md) 核对独立录像和音频尾端，补偿沿用任务、录制保护与历史版本约束。 |
| 账号、授权与探测 | ADR-058、102、123、149、150、161、162、307。按平台账号隔离，正常周期 5 秒。抖音已核验房间优先 enter，保留 UID 和 reflow 发现与复核。见 [live_poll.py](../../backend/src/finintel/collection/live_poll.py) 和[绑定规格](live-room-binding-v2.md)。 |
| 媒体、回放与恢复 | [ADR-323](../adr/ADR-323.md) 补充按需音轨与本场重点定位。[ADR-324](../adr/ADR-324.md) 增加同步、备注和 A-B 循环。[ADR-325](../adr/ADR-325.md) 精简播放器操作入口。ADR-127～129、165、298、301、306。[ADR-318](../adr/ADR-318.md) 核验静音跳变两侧音频。原始输入、播放片、归档和音轨证据分开，删除场次和冗余媒体回收（ADR-134、[ADR-322](../adr/ADR-322.md) 长场封装、下播深度核验与隔离回收）分开。见[录制实现](../../backend/src/finintel/recording/)。 |
| 模型、费用与版本 | ADR-158～160、163、179、182、302。常规直播五阶段取消旧金额与次数上限，保留服务准入、调用登记和未知费用对账。试用与评测仍需授权和预算。见[调用策略](../../backend/src/finintel/live_policy.py)。 |
| 工作台与分析 | [ADR-334](../adr/ADR-334.md) 区分整场综合与可读章节，保留恢复断点。[ADR-330](../adr/ADR-330.md) 取消用户手动重做直播分析，保留自动恢复与历史追溯。[ADR-317](../adr/ADR-317.md) 精简直播阅读。[ADR-328](../adr/ADR-328.md) 补充整场财经选材和短稿排序。[ADR-329](../adr/ADR-329.md) 保护校对、断句和交易表述的原意。ADR-168、228、261、299、304、306、308。新整场总结用 PT-010，PT-004 兼容历史。阅读、评测和任务入口见[现行清单](../design/web-current.md)。[ADR-331](../adr/ADR-331.md) 限本轮五场真实评测与重算。直接发布例外仅限 ADR-290、309 指定的版本。 |
| 单场 AI 处理进度 | [ADR-320](../adr/ADR-320.md) 确认五阶段统计、连续位置、覆盖与只读异常定位。[本次范围及后续规划](../development/M1-04/ai-progress.md)已部署本机，已核对历史场次，待自然实播。 |
| 任务中心与详情 | [ADR-321](../adr/ADR-321.md) 确认来源筛选、分类结果、三区追溯与统一异常。[分批计划](../development/M1-08/task-center.md)记录九批离线回归与真实验收范围。 |
| 任务与巡检 | ADR-281、282、300～303、305。业务 Task 为权威，巡检、已读、解除和对账分开。见[运行时](../../backend/src/finintel/runtime/)和[通知](../development/M1-09.md)。 |
| 部署与访问 | ADR-035、305。默认 [Compose](../../compose.yaml) 有八个常驻实例、两个一次性任务，只发布回环端口。[ADR-104](../adr/ADR-104.md) 保护全体账号的录制器，其他服务可[独立部署](deployment.md#逐服务检查)。 |
| 后续规划 | ADR-019、037、038、055、056。作品分 P 与语义系列分开，视频与直播视觉分析保留 POC-08，原生移动端单列。见[路线](../development/roadmap.md)。 |

## 已确认的 ARCH 基线

下表用于追溯原决策。旧轮询周期、媒体候选、预算和实例数按上方修订解释。[历次修订摘要](../history/decisions-through-309.md)只供追溯，POC 和实测状态查[进度](../development/progress.yaml)。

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
| ARCH-30 | 已确认 / 保留相关 POC | Creator/PlatformAccount/Publication/Content 独立；复合FK及账号独立直播监控（ADR-161 修订） |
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
