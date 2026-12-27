# 任务调度、持久化队列及工作流 V0.5

## 下播总结（ADR-292、ADR-297）

自动请求的 `run_ids` 只登记本任务持有的模型运行，`source_runs` 记录复用的前序运行。分章末任务同时保留完整有序检查点，后续概览、详述和人工重算取分章来源与本次运行的并集。旧结果可继续按原格式读取。实际费用始终由 AgentRun、预留和账本核对，不以关联任务数量求和。

长期自动处理的新版 PT-010 按同一场次、输入摘要、报告基线和 `summary_stage` 幂等推进 `chapters → overview → detail`。阶段首个请求冻结已发布的 `chat_policy`，同阶段后继和重试复用原版。新版自动路径每个逻辑请求独立创建 Task，`request_key` 区分分页、归并和分组，`previous_task` 与 `stage_root` 关联同阶段任务，按检查点顺序接续。事务通知携带任务类型和内容 ID，已授权场次优先调度，分页轮询用于断线恢复。旧任务和人工重算保留原检查点协议。

`result_manifest.workflows.summary-v1` 中 `steps` 按画像、层级、序号保存摘要、验证后输出和运行编号；`inflight` 记录待核对步骤。失败后仅恢复已确认安全的请求。任务详情从检查点计数；费用按请求从账本读取。详述在发布事务内复核授权、覆盖与报告基线，写入报告、引用及索引。任务终态与事件沿用原事务。

[ADR-002](../adr/ADR-002.md) 已选定 Procrastinate 3.12.0。M0-04 已验证 Task、Attempt、调度、恢复与本地故障注入。当前实现见[运行时](../../backend/src/finintel/runtime/)、[调度入口](scheduling.md)与[部署拓扑](deployment.md)。[机器工作流](../../config/workflows/dags.yaml)同时包含规划节点，登记队列不代表已接入业务处理器。各阶段的实测范围和门槛以[任务记录](../development/progress.yaml)为准。

## 1. 职责与部署

- API 接收命令和查询。Collector 管理授权、平台监听与录制，长直播不占普通队列槽。Scheduler 释放依赖、派发 Outbox、巡检及补扫。Worker 执行有限时长的业务阶段。
- 主 Worker 监听除 `batch_analysis` 以外的队列。两个独立批处理 Worker 各以并发 1 消费 `batch_analysis`，不运行维护任务。具体队列见 [Compose](../../compose.yaml)。
- `tasks`/`task_attempts` 为业务事实；队列 job payload 仅 `{task_id,dispatch_generation}`，不放 cookie、API key、媒体 URL 或大文本。队列内部 schema 与业务 schema 分开，框架迁移与 Alembic 分别管理；恢复从业务状态重建队列唤醒，不能把供应商 job status 当产品状态。
- 业务 at-least-once 投递，结果至多一次晋升；不承诺付费供应商 exactly-once。禁止两层独立自动重试叠加：队列只处理传输/worker 崩溃，业务 retry policy 负责外部调用，POC 固化其边界。

## 2. Task/Attempt/DAG

Task.kind 对应 DAG node，input_manifest 冻结内容/媒体/原文版本、配置、模型、prompt、词库、schema、scope、依赖、时点；动态分片/claim 子任务按确定性 key 建立。idempotency_key = canonical JSON hash(workflow_key/version, scope, node, sorted semantic input IDs/hashes, config signature, rerun_generation)；hash 不能替代精确复用校验；金额/外部请求单独 request_key。显式重跑生成新 task ID，记录 rerun_of，按冻结配置或用户显式选择最新版；不重跑无关上游、不覆写历史版本。纯复用阶段生成成功任务及产物引用，无付费调用。

`Task.context.bills` 按页一次查询任务的全部尝试，经 AgentRun 和 UsageReservation 关联外部服务管理中心认可的非 Fake 配置，兼容旧 ASR 登记快照。按预算币种汇总带有真实支出标志的 UsageLedger.budget_amount，使用十进制字符串返回。待结算和待对账调用分别来自 submitted 和 unknown，未入账时金额为 null。单纯预留、释放及模拟支出不计入。重跑生成独立任务时各自计费。

任务详情通过 `GET /tasks/{id}/trace` 按需读取调用、关系、执行版本或执行时间线。每页在只读事务中统计和分页，任务及关联目标沿用可见性过滤。账单与调用明细共用费用筛选规则，对账追加流水不增加请求次数。ASR 空识别自动恢复仍按一次合并结算展示；调用明细从不可变原稿版本投影同账下的 `supplier_attempts`，逐次返回预处理、结果、时长、用量、实际费用和供应商请求号，不复制账本，也不返回音频质量明细。模型调用在预算预留前冻结该次实际发送的消息，任务详情按 `prompt_snapshot` 返回实际角色、展示分类、正文和消息摘要，分类包含提示词指令、样本输入、宿主协议、工具结果与修复上下文；历史调用和无法校验的证据为空。接口不返回凭据、鉴权头或原始内部 reasoning。

[任务诊断与重新处理](../development/M1-08.md)沿用 TaskAttempt、TaskDependency、rerun_of_task_id、AgentRun、AgentPromptVersion 和费用流水。详情按可见性和分页读取直接关系与历史快照，不能借当前配置推算旧版本。业务页按阶段预览并在提交时核验同一基线，仍由原有调度和费用机制受理。通用 rerun 不直接重放直播或提示词测试。

任务中心 `/tasks` 与 `/tasks/{id}` 通过可缺省的 `Task.context` 提供只读业务展示：关联内容标题、博主名称、原直播平台及可见场次 ID、已登记的处理范围、允许展示的结果摘要和模拟结果标志。查询按页批量读取，搜索可匹配中文业务类型、博主及内容标题。分片范围源自已冻结输入或同内容真实逐字稿分片，缺失输入时返回空值；实际产出使用允许展示的计数、明确的空结果及冻结结果文本。针对 ASR、校对、阶段报告的单一文本版本，列表批量读取最多 160 字前缀，详情读取 Task.result_manifest 中登记的准确 DocumentVersion，核对 Document.content_id、文档类型及 Schema。校对详情从该版本的 raw_asr 输入关系读取原稿，并白名单投影已采纳修改的原词、替换词及理由；不使用当前文档版本。可缺省字段兼容旧版与缺失结果。不暴露完整 manifest 或凭证，不影响执行、重跑、费用和结果晋升。

DAG 定义采用 `requires` 边，`join=success` 要求所有必要依赖 SUCCESS（或经验证的复用）；`terminal_available` 在所有必要子任务达到终态或到达 checkpoint deadline 后释放，必须检查可用输入并生成缺失清单。PARTIAL_SUCCESS 不自动等同 SUCCESS。若无可用原文/必要输入缺失则失败或阻塞；不能用空数组伪装完成。动态 fanout 先持久化子任务集合、随后 seal barrier；空可选集合明确记录 no-op。barrier 不占 Worker 等待槽，Scheduler 检查 `workflow_barriers` 后投递下游。迟到分片/核验生成新修订 workflow，旧 barrier 和版本保持不变；多次迟到合并待处理批次，避免修订风暴。全局依赖图创建时验证无环，扩展子节点前再验证依赖合法性。

直播按[音频切分计划](capture-media.md)逐片封存 WAV 和创建 `live_segment.asr`。约 30 秒是完整解码窗口的目标时长。转写和校对按真实分片登记，阅读分段按窗口处理，实时主题从可用逐字稿取材。同场时间轴只允许一个发布者，其他分片可并行。按 ADR-291，正式总结和合成部分报告均在确认下播、尾片封存、当前清单音频登记及文字任务收尾后按可用稿触发。受预算约束的任务遇额度不足时保持 WAITING_BUDGET 并显示已有产物。未处理音视频的保留依赖继续生效。

实体、情报、核验和索引增强仍按各阶段验收。兼容轻任务可合批调度，保留各阶段的契约与证据。历史设计中的 90 秒缺口等待为候选参数，不能据此认定当前直播处理会等待或合并音频。

视频工作流为 M2 后续规划。发布清单同步按稳定分 P 标识发现新增或变化的内容单元。M2-03 接入时沿用 [ADR-304](../adr/ADR-304.md) 的媒体边界、模型校对和语义分段要求。每个内容单元独立执行
resolve/download -> fingerprint/dedup -> audio/ASR/correct + vision (按覆盖情况记录缺失) -> coverage ->
final timeline -> claims/views/events -> report + verify -> supplement -> index。投稿级汇总以
冻结分 P 清单为输入，新增 P 只生成新修订；已确认的语义系列分析另以系列关系版本驱动，
不把多个 P 拼成连续标量时间。图文/文章：源快照/图片顺序 -> 指纹/归并 -> OCR/vision ->
分析 -> 情报/观点/事件 -> 报告/核验 -> 索引。文字动态/转发：原文/转发观点与来源关系
分别保存，复用仅等价部分。详细机器 DAG 共14类，未将长录制本身当普通 DAG node。
研究 plan/tool bounded loop 持久 checkpoint；预测计算/解释分离；导出、备份、清理有补偿。
维护任务的 release_holds 为 finally 语义，不能因上游失败永久持锁；未知外部结果与未完成
核心分析的 hold 仍保留。B站多 P 的三层对象和差异规则见
`docs/architecture/bilibili-video-parts.md`。

抖音视频保持一个 ID 一个独立内容单元；跨 ID 的系列线索在单视频可用识别完成后生成，
新增视频只比较受影响候选并形成追加、补齐、桥接或改序提案。系列综合只消费用户已确认的
关系版本和成员分析版本，不把多个视频合为连续标量时间。规则见
`docs/architecture/douyin-video-series.md`。

## 3. 调度与投递事务

T1 在同一 PG 事务内登记业务数据、task、依赖、outbox，适用时更新 monitor cursor/occurrence；不存在满足依赖的 task 则 WAITING_DEPENDENCY，无执行消息。就绪 transition 设置 QUEUED 并递增 dispatch_generation，与 outbox dedup_key=task_id:generation 同事务提交。`available_at` 是下一次可运行时间，不能被轮询覆盖。所有短事务以统一锁顺序运行：creator -> content/document -> task -> budget rows(日后月，按规范排序) -> media references/blob -> event_cursor 最后；不同模块只取必要锁，若锁序实际不兼容先重评 ADR，禁止外部 IO 持锁。数据库 deadlock/serialization failure 重试整个幂等短事务。

T2 dispatcher 使用 `FOR UPDATE SKIP LOCKED` 批量认领到期未投递 outbox，设置 lease_token/lease_until 并提交；调用 Procrastinate defer（候选 queueing lock `task:id:generation`，如框架可安全与 PG 事务同连可进一步优化）；T3 依据 lease_token 标记 published_at。若 defer 成功但 T3 崩溃，过期后重投，业务认领拒绝重复。queueing lock 仅减少重复等待，不当作业务唯一性。若投递记录成功但 job 丢失/被清理，reconciler 发现 QUEUED 超时且无有效尝试，重新生成 dispatch_generation 与 outbox；旧 job 被 fence/generation 拒绝。禁止在任务尚 RUNNING 时盲目投递新 generation。

T4 Worker 短事务锁定 task，检查 state=QUEUED、generation、available_at、依赖、control、权限/配置与资源门槛；从已有 attempt 的 max(fence)+1 分配新 fence，创建 RUNNING attempt 与 lease，task 变 RUNNING。重复消息若任务终态、已有有效尝试或 generation 不匹配则 ack/no-op。按实际处理阶段取得 provider slots；预算不足则转 WAITING_BUDGET 并释放执行槽。对每个模型/工具外部请求再原子预留日/月预算，提交后发送请求；严格区别是否已发送。

T5 以独立连接 heartbeat（10s候选）更新当前 attempt，验证 fence/generation；lease 60s 候选，数据库时间为准。heartbeat 失败超出租约安全边界时停止发起新外部请求，丢弃迟到的发布尝试。恢复扫描先锁 task+attempt，确认 lease 过期，将旧 attempt 标为 LOST（非 RUNNING）并提升授权 fence/下一次认领分配更大 token，业务 task RETRY_WAITING/等待对账；不能由旧 heartbeat 恢复租约。文件 staging 路径含 run/attempt token，旧尝试不得覆盖正式文件。录制 lease 仍遵守 ARCH-19 孤儿进程检查。

T6 结果提交：锁 task/attempt 检查有效 fence、lease 未过期、取消/暂停 flag、输入版本及目标 revision；验证 schema+领域语义；插入不可变版本与引用、投影、任务完成状态、下游 outbox、费用账本（已知时）与持久事件同事务。旧输入或人工修改后的结果保留历史候选，不自动晋升。若付费请求已完成但业务提交失败，保存可校验结果 checkpoint 再重放事务，不重新发付费请求；无法确认则进入 unknown 对账。队列 ack 最后执行；ack 丢失不影响业务结果。记录 attempt 成功/失败与费用独立，不能因任务取消抹掉已发请求费用。

## 4. 状态、控制及重试

`task-states.yaml` 与原 DDL 11个业务状态一致。终态 SUCCESS/PARTIAL_SUCCESS/FAILED/CANCELLED 不可再次变 RUNNING；人工 retry/rerun 建新任务。等待不是失败：预算、授权、依赖恢复后由 Scheduler 重新准入；暂停只用于研究，control=paused、WAITING_DEPENDENCY、reason=user_paused（原枚举无 PAUSED，新增独立控制字段）；resume 检查预算、权限等，再投递。取消为请求，不是即时撤销；禁止后续工具与正式结果晋升，待有效 attempt 确认停止或被 fence 后才 CANCELLED；已经发送请求需要费用对账。停止一条研究任务不停止录制或其他共享子任务，fanout cancellation 按独占/共享引用判定。

| 错误 | 行为 |
|---|---|
| AUTH_EXPIRED | WAITING_AUTH，刷新凭证后重新准入，不能判定下播 |
| RATE_LIMITED | 退避，遵守 Retry-After 及 provider scope；不占槽睡眠 |
| NETWORK before request sent | 业务 RETRY_WAITING，5/30/120秒带抖动，最多4 attempts 候选 |
| NETWORK after request may have been sent | reservation unknown；无 provider idempotency/status 则不得自动重付费；对账/人工 |
| INVALID_SCHEMA | 最多一次受控修复（仍计费/预算），失败或部分结果 |
| INVALID_INPUT/PERMISSION_DENIED | 终止或等待用户修正，不无限重试 |
| stale fence/base version | 不提交正式结果，必要时新修订；不得覆盖人工版本 |
| DISK_LOW | capture 受控暂停，媒体和 DB 保护，阈值滞回后恢复 |

## 5. 并发及背压

初始逻辑并发：ASR 8且每场2，实时分析3且每场 timeline 1，核验3，批分析2，下载2，研究1，索引1，维护1，录制5独立。值是 POC 候选，不等于供应商允许的并发或总机器容量。对同一 API key/provider/capability 建共享并发 slot；未知额度不默认无限。按请求、token、音频秒数实际限额实现 token bucket/sliding window；跨进程状态由 PG slot/共享限频状态实现（具体字段/算法下一步迁移细化），quota 与日/月预算取最严。外部调用超时释放 slot 之前确认请求不会继续占用本地执行权，unknown 费用独立。队列调度先按实时优先，再博主轮询；老化提升批处理在其资源池内的优先级；研究独立槽，避免直播无限饿死研究，也不能抢占实时保留槽。实时 backlog 触发合并待总结批次、延迟非关键核验、警告；不丢弃音频/原文，不静默变更模型或预算。监控 ASR backlog 秒数、 oldest age、queue wait P95、实际分析 lag、lease loss、retry/unknown cost、disk guard。

## 6. 数据库适配

M0-02 以 73 张参考表为起点，经 Alembic 实现任务代次、尝试与 Outbox 租约、事件游标与 epoch、幂等、工作流与屏障、执行槽，形成 80 张业务表的[历史基线](database/runtime-extension-status.md)。后续会话和通知迁移另见[数据库设计](database/design.md)。当前应用门槛由 [app_runtime.py](../../backend/src/finintel/app_runtime.py) 定义。数据库约束不能单独保证外部副作用只发生一次。

参考：Procrastinate [API](https://procrastinate.readthedocs.io/en/stable/reference.html)、[queueing locks](https://procrastinate.readthedocs.io/en/main/howto/advanced/queueing_locks.html)、[external connection](https://procrastinate.readthedocs.io/en/main/howto/production/external_connection.html)。

## 直播分阶段交付（ADR-168）

同场校对与分段通过业务 Task 和输入版本协调，扫描器不相互等待，未就绪的窗口留待复扫。录制不依赖任何 AI 任务。M1-07 按场次与冻结输入幂等发布逐字稿标准报告，现行流程不依赖重建最终时间轴。历史任务沿用各自冻结契约，后续增强按实际接入的情报、事件与核验依赖追加报告修订。

[ADR-169](../adr/ADR-169.md) 允许同场文字处理按授权自动绑定。自动分段尾窗等待录制封存、最新清单派发和 ASR 终态，重启重建内存进度，继续以业务 Task、版本、费用和原始证据为准。

## 直播自动处理（ADR-179）

长期 Worker 启动后按标准五阶段扫描，优先在播、关场分页补偿。首次生效时间持久化，历史已结束场次仅延续原授权阶段。扫描、单场准入和费用登记均核对档案、平台账号、直播监控、已核验房间和场次归属。按请求键登记估算，原子更新账期，结算追加流水。正式任务不比较金额上限，未知费用先对账。录制不依赖处理结果。

按 ADR-182，长期校对的每轮扫描数量只控制单轮工作量。常规校对、语义分段、主题和总结均不受单场累计次数限制。保留单任务重试、模型并发、超时与未知费用对账。

按 [ADR-304](../adr/ADR-304.md)，`live_segment.correct` 对来源可核验的非空真实原稿创建 PT-025 任务。同一原稿的自动任务幂等，人工重新校对核对基线后另建关联任务。两类新任务均按冻结路由走大模型，词库与风险判断不参与是否调用的决策。旧签名的已排队免费任务沿用原约定。无调用记录时只陈述可核实的任务状态，不能推断为本地直通。旧版本、模拟任务和人工修订按实际来源保留。

`transcript.reading_layout` 每窗以 6 个分片序号为目标，前后各取至多一片作为上下文。按 [ADR-308](../adr/ADR-308.md) 排除隔着已核验音频缺口的邻文，在窗口内强制收句收段。迟到缺口使跨越缺口的旧排版失效，不能自动重复已结算的请求。无可选句末时保存唯一合法的原文边界。需要语义选择时调用 PT-026，规则型分段替代方案暂缓。Web 临时排版不发布版本。局部补偿或模拟排版不能作为模型质量验收证据。

任务详情的 `correction_source` 依据任务登记的冻结结果，场次进度依据当前有效版本。两者用[同一来源判据](../../backend/src/finintel/transcription/provenance.py)核对版本、所属内容、任务类型和已校验的真实模型运行。分段还要核对[输入窗口摘要和合法断点](../../backend/src/finintel/transcription/reading_query.py)。任务完成、正文未改和没有费用记录均不能单独证明处理来源。

[媒体覆盖率](../../backend/src/finintel/timeline/progress.py)按已登记媒体时长计算。同项时间区间先求并集，再计算万分比。分母缺失时返回未知。逐字稿校对覆盖保留当前校对版本的统计，另列有真实模型依据的校对覆盖，包含未采纳修改的结果。分段覆盖取非空正文中模型分段、原文边界和系统补偿三类有效区间的并集，另列各来源。模拟、未知、过期结果和 Web 临时排版不计入分段覆盖。

按 [ADR-295](../adr/ADR-295.md)，关场语义分段和 PT-010 v1.3 分阶段总结保留原失败任务。恢复任务通过 `boundary_after` 或 `recovered_from_task_id` 关联原任务，独立幂等且不调用供应商。创建和执行时均须核实输入版本、授权及结算状态。未决费用不能自动重发。后继模型任务按原授权和预算准入。

[ADR-316](../adr/ADR-316.md) 修订交付判定，实施进度见[专项矩阵](../development/M1-07-delivery-316.md)。分章漏引只补当前页，原任务、补救任务和正常后续请求分别追溯。本地来源和材料覆盖独立记录。单页完成后若还有 `next_request`，整场仍在接续。只有同轮已发布可读版本才能结束整场等待。历史 `PARTIAL_SUCCESS` 需按交付证据解释，不修改已存终态，也不凭旧枚举释放依赖。
