# FinIntel 数据库与存储架构 V1.0

状态：ARCH-01～42 已确认；M0-02 已在 PostgreSQL 17.12 + pgvector 1.0.0 +
pg_trgm 1.6 上执行正式 ORM、分阶段 Alembic、角色隔离和真实不变量测试。
M0-03 通过 `m003_0001` 增加持久本地 Session 摘要与登录限速，当时为 82 张业务表。
房间优先自动绑定，按 ADR-058 允许在未核验时补录，核验后锁定。M1-01 通过 `m101_0002` 增加账号长期绑定字段与
活动扫码会话唯一性，已在临时 PG17 验证。`schema.sql` 保留 73 张基础表设计，
`runtime-extension-v0.5.sql` 保留 POC 历史，正式 Runtime 扩展及 DDL 修复由
`runtime-extension-v0.6.sql`、`integrity-v0.6.sql` 和 Alembic Revision 表达。
M1-02 的 `m102_0001` 增加 `live_sessions.platform_title` 可空字段，保存本场平台标题，历史缺失值为空，见 ADR-093。2026-12-19 用户批准正式环境增量迁移。
[M1-09 迁移](../../../backend/alembic/versions/m109_0001_notices.py)扩展站内通知，增加证据去重与巡检观察两张表。当前应用要求的版本和表数见 [app_runtime.py](../../../backend/src/finintel/app_runtime.py)。[数据字典](data-dictionary.md)提供字段索引。[ER 图](er-model.md)与 DOT 保留 M0-02 基线，新增关系以 [ORM](../../../backend/src/finintel/db/models/) 和 [Alembic](../../../backend/alembic/versions/) 为准。
Procrastinate 3.12.0 内部 4 张表由官方迁移管理，不手写或混入业务表。所有模块共享
一个数据库 `finintel` schema；不引入多租户、分片、Redis、对象存储。

ADR-021 已接受正式平台登录态持续复用与按需扫码。当前 `platform_credentials`/
`auth_sessions` 可承载密文、状态和短时授权，但 Collector 读取/更新 ciphertext 所需专用
数据库角色由 `m101_0001` 隔离。`m101_0003` 为专用角色提供授权确认和本地撤销的
固定事务函数，不给通用 `finintel_app` 密文访问权。详见 ADR-041。

## 1. 数据类型与模型约束

- UUID 作为业务主键，默认 `gen_random_uuid()`；平台ID及证券代码为 text，保留前导零，平台内容 ID 必要时包含平台类型命名空间。时间 `timestamptz`，应用统一 UTC 存储/比较，北京时间展示和报告/预算结算。媒体相对时间使用 bigint 毫秒，真实时间映射及精度单独保存。金额、比例和金融精确值 numeric + 单位，不用 float；未取得数据为 NULL，非 0。向量使用 vector。原文、文本和关键过滤字段关系化；供应商特有字段及结构化模型输出 JSONB，应用 Schema 验证；JSONB 不存明文凭证。
- 表内唯一键、CHECK 和 FK 作为数据库最低防线；M0-02 另以复合外键、部分唯一索引和
  触发器固化同 workflow Barrier、DAG 无环、历史不可变、投递代次及媒体墓碑。跨对象
  状态迁移、归并事务和临时文件安全路径仍属于应用事务不变量。SQLAlchemy repository
  必须集中执行。数据库 schema 名显式配置；runtime role 不拥有 DDL 或 extension 权限；
  migration role 独立；普通 API 只可读取凭证元数据，不可读取 `ciphertext`。
- 业务对象软归档，历史文字版本、引用、证据保留；用户明确删除应走影响预览、依赖校验、索引同步及备份生命周期流程，不承诺已删除内容从历史备份即时消失。禁止全域 ON DELETE CASCADE。只对可重建索引执行受控物理删除。

## 2. 核心关系和生命周期

Creator 1:N PlatformAccount（当前仅两平台，各至多一个），直播监控由各 PlatformAccount 独立配置（ADR-161）；PlatformCredential 独立，默认每平台一个未撤销凭证。启停账号须锁定 Creator 与目标账号，关闭时保护目标账号当前录制。活动场次、录制租约按平台账号唯一（ADR-162），复合 FK 校验租约账号与对应场次归属。Publication 是平台外部身份，PublicationVersion 是不可变原文/文案元数据快照；Content 是逻辑作品，最早发布时间与原始表达时间分离，不能用转载时间刷新观点时间。首次来源被删除仍保留历史来源。ContentRelation 表示剪辑/改编；MergeOperation 保存可逆关系变更。LiveSession 1:N RecordingRun 1:N MediaSegment；RecordingGap 记录断流，媒体时钟与实际采样时间映射。Blob 表物理文件，Artifact 表逻辑引用和派生，7天到期规则在 Artifact 而非 Blob。

ADR-037 修订了 B站多 P 视频的目标逻辑模型：BV 是发布容器，每个以稳定 `cid` 识别的 P
是独立内容单元，并可与另一平台的等价作品分别归并；P 号只是可变化顺序。当前物理基线仍
使用单一 `publication.content_id` 并只在 Artifact/Segment/Anchor 中保存 `part_no`，不能
表达完整的多 P 身份、重排和独立归并。M2-01 正式实施前必须先评审并执行 Alembic 增量，
增加发布容器到多个内容单元的稳定映射与不可变分 P 清单；缺少平台稳定标识的旧记录标为
待重新观测，不得猜造映射。该目标模型与迁移约束见
`docs/architecture/bilibili-video-parts.md`。

ADR-038 的抖音跨视频系列与跨 BV 系列还需要显式系列、不可变有序关系版本、候选/确认/
拒绝状态和证据变更提案。当前 `content_relations` 只保存简单有向关系和映射，不能单独
承担用户审核、多成员顺序、并发版本和增量变更历史。M2-03 正式实现前需通过独立设计评审与
Alembic 增量增加相应对象；抖音一个视频 ID 对应一个独立发布的身份不变，旧内容默认未关联，
不得按历史标题或发布时间批量猜造系列。规格见 `docs/architecture/douyin-video-series.md`。

Document 是统一稳定文字身份，DocumentVersion 是不可变修订，保留 raw_asr/platform_caption/raw_ocr/article/transcript/timeline/intelligence/claim/verification/view/prediction/prediction_result/event/report/answer/note 类型。结构化投影表与版本同事务写入，不能独立修改；具体 kind 与投影对应关系由 application validator 强制。SourceAnchor 固定 source_version_id、原始发布快照、段落/字符/时间位置、引用文本；历史报告从 VersionCitation 或 VersionEvidence 找回生成时依据，不跟随最新版本自动改写。媒体已清理仍保留 Blob 墓碑和 Anchor。跨平台复用应独立核对时间映射与新增画面/正文；平台字幕是独立 source 类型，默认 ASR 不变。

FinancialEvent 是现实世界事件的版本化聚合，IntelligenceItem 是单博主表达；EventMember 关联事件与情报的具体版本；Claim 将事实陈述拆成最小可核验单元。Evidence 保存官方材料或金融数据的授权范围快照、来源、统计口径、查询时点、哈希。Verification 关联 ClaimVersion 而非最新 Claim；预测与观点独立；PredictionResult 关联具体预测版本和精确计算规则，条件不满足与不成立不同。Report 通过 report_key 固定日/周/内容身份，DocumentVersion 保存迟到内容修订；日/周边界半开区间，23:00 生成的是截至生成时的版本，随后追加当日剩余内容，不能将23:00后遗漏归为次日。业务问答模式由消息冻结，知识库模式不主动联网搜索，但云端模型仍可能接收必要上下文。

## 3. 事务与并发（已确认方向，待实现验证）

默认 READ COMMITTED + 明确行锁/唯一键；关键写操作短事务，不持锁等待 FFmpeg、外部 API、文件下载或 LLM。死锁/序列化失败有限重试。锁顺序固定：博主/作品 -> 文档 -> 任务 -> 媒体 -> 预算；一个事务内多个同类ID排序。SSE 游标最后锁定，立即提交。以下为逻辑事务边界，非已经实现的 SQLAlchemy 服务。

| 操作 | 同一事务内 | 外部副作用和恢复 |
|---|---|---|
| 新作品发现 | 插入/查找 platform+external_id，保存发布版本、任务、outbox、推进成功游标 | 分页失败不推进；重复发现不重复付费；重叠扫描补偿 |
| 直播租约 | 锁 Creator/Lease，校验无活动录制，增加 fence，写 Session/Run | FFmpeg 在事务外启动；重启查孤儿进程，旧 fence 写入拒绝；租约过期不证明进程退出 |
| 文件封存 | 文件先写入同卷临时区、关闭校验并原子 rename；事务登记 Blob/Artifact、分片和 Outbox | 崩溃残留扫描补登记或隔离；DB记录丢文件标 MISSING；fsync 与目录持久化按宿主机 POC |
| 归并/拆分 | 锁 Creator 及所有候选 Content（稳定排序），复查证据、阻止循环、记录 before/after、移动发布归属，标记旧作品指向、登记重建索引/统计任务 | 不修改历史 Anchor、Version 或原始发布快照；共享产物只建立兼容引用；拆分恢复关系，不承诺撤销已支付费用 |
| AI产物发布 | 锁 Document，校验输入版本、任务 attempt fence、预算结算状态；追加 Version 和结构化投影、输入依赖、引用；CAS 更新 current_version_id，写 Outbox/SSE | 旧输入迟到结果标为可查历史，不覆盖用户最新修订；外部调用重复只能用供应商幂等/核对降低风险，非 exactly-once |
| 任务投递 | 业务 Task + DAG + Outbox 同事务；dispatcher 领取持久 outbox，投递成功后标记 | Procrastinate 若能共享业务事务可原子投递；否则至少一次，消费方唯一执行键/attempt fence；发送成功但ACK前崩溃可重复投递，不重复应用结果 |
| 媒体释放 | 锁 Blob 和所有未释放 Artifact；检查 holds、pinned、期限和活动录制；先标记逻辑释放，所有引用释放才将 Blob 改 deleting | 事务外删除物理文件；后续标 deleted；恢复扫描重试；deleting 不允许新引用，必要时重新下载为新 Blob |
| 预算预留 | 按固定顺序锁日/月 BudgetPeriod，验证币种与窗口，有限额模式检查 spent+reserved+预计费用，长期账号模式按 ADR-179 登记费用 | 付费请求前持久标 submitted；结果未知标 unknown，不自动释放/盲重试；核对供应商账单；结算事务同时更新两期和 UsageLedger |
| 调度 | 插入唯一 schedule_id+scheduled_for occurrence、Task、outbox | 重启扫描缺失窗口；日报/周报同 report_key 追加版本而不是重复报告 |

Outbox 的领取使用 `FOR UPDATE SKIP LOCKED` 或队列库等效机制，更新 lease_until/attempts 后提交；发送后确认时须匹配领取代次（attempts）；过期后可重新领取。消息唯一键不等于任务唯一运行键，重跑使用新的运行意图键。任务依赖 DAG 不可成环，取消状态和媒体 hold 解绑定必须确认外部执行已停止。已完成外部请求可能超预算，因此预算为新请求准入硬门槛而非供应商最终账单绝对上限；未结算请求、估算和汇率单独显示。默认预算币种建议 CNY，真实价格与汇率快照持久保存；具体预算额与换汇策略尚未确认。

### 3.1 SSE 顺序与重连

普通自增序列并不能保证事务按序提交。`event_cursor` 单行计数器为本地低吞吐系统提供提交序：事务末尾 `UPDATE event_cursor SET last_id=last_id+1 RETURNING last_id`，插入 domain_events 后立即提交；多个事件可分配连续区间。单行锁保证后一个写事务在前一个提交后分配 ID。SSE 使用 event_id > Last-Event-ID 排序查询，通知仅作唤醒，轮询持久表兜底。快照采用一致读事务同时取得业务状态及游标。客户端按 event_id 去重、按版本拒绝陈旧更新。事件保留期限建议 30 天（待确认）；游标过旧触发全量快照而不是静默漏更新。Outbox 不是 SSE 事件表。锁持有时间、批量吞吐及恢复需 POC。

## 4. 版本管理和分析复用

| 资产 | 稳定ID | 不变版本 |
|---|---|---|
| 平台发布 | publication.id | publication_versions.revision |
| 文字及分析 | documents.id | document_versions.revision |
| 提示词 | prompt_templates.id | prompt_versions.revision |
| 财经词库 | 全局/博主 | glossary_versions.revision |
| 模型运行 | agent_runs.id | model_snapshot / compiled_prompt / 版本关联 |
| 媒体 | media_artifacts.id | Blob hash、录制分片映射 |
| 金融证据 | evidence.id | 每次查询独立快照 |
| 模型向量 | embedding_models.id | model_key + 维数/预处理版本 |

发布修订时锁 documents，分配 revision，插入 parent_version_id，检查预期 current_version_id（乐观版本校验）；冲突返回 409 或创建待审版本，不静默覆盖。回滚是新版本引用旧输入，不删除版本；旧报告引用旧 Anchor/证据。原始识别稿不能被人工编辑；重新 ASR 是新的原始版本，校对稿独立。 ADR-155 的语义阅读布局复用独立 `transcript` 文档与 `transcript-reading.v1` 派生版本，冻结来源及提示词版本；纯断点元数据不覆盖原稿或校对正文，也不创建估算的句级时间。版本输入依赖和下游任务失效由事务 outbox 驱动；重新生成不强制自动覆盖人工修订。Prompt draft 可以编辑；已发布正文/参数/Schema 冻结，回滚发布新版本，事务切换旧 published 到 retired 与新 published。运行中的任务锁定使用版本，不跟随模板变更。原文段落偏移采用 Unicode code point 0-based 半开范围；前端 UTF-16 索引需转换。

阶段复用以 canonical serialization 后的输入 SHA256 + stage + config signature 为键，配置必须包含实际模型、版本、参数、提示词、词库、Schema、上下文、时间/视觉映射等影响结果的要素；事实核验另包含时点和证据有效期。stage_reuse 只登记成功且兼容版本；并发首次执行需在 task 幂等键上预先认领，不能仅在产物完成后建立唯一键；显式重跑生成新意图键，允许切换复用索引而不抹去历史。

## 5. 检索与索引

PostgreSQL GIN tsvector + pg_trgm + 结构化过滤 + pgvector；中文由应用预分词（财经词库、证券代码、数值单位、简称）。简单配置 `simple` 避免英文词干误处理。精确代码匹配使用 financial_entities(namespace,external_key)；短词与股票代码不能只依赖 trgm。当前版本检索默认 join documents.current_version_id，排除归档及被归并的非当前逻辑作品，保留显式历史检索入口。归并时需确保目标作品可检索到被复用的原文：用关系映射或新投影版本建立目标索引，不简单丢弃旧作品的唯一信息。查询同时支持 origin_at/mentioned_at、published_at 和 event_at 的不同语义。索引由任务重建，不是事实源。

Embedding 用不定维 `vector` + model_id,dimensions 复合FK及维数CHECK，实现模型升级并行构建。初期精确余弦检索，禁止跨模型比较。BGE-small-zh-v1.5（512维）仍是候选，POC达标后为该模型增加 partial expression HNSW 索引；不要在未固定模型时硬编码维数。示例（占位模型ID必须替换，索引谓词与查询匹配）：

```sql
-- after POC; separate migration outside transaction if CONCURRENTLY
CREATE INDEX CONCURRENTLY ix_embed_bge512 ON finintel.chunk_embeddings
USING hnsw ((embedding::vector(512)) vector_cosine_ops)
WHERE model_id = '<verified-model-uuid>'::uuid;
```

混合排序建议 RRF（初始 k=60，待评测），同一 chunk 聚合候选；在应用层按来源去重、时间/实体过滤和重排。ANN 在过滤条件下可能少返回结果，需比较 exact baseline、考虑 iterative scan 或精确回退。测试包含 588000、科创50、金额百分比、政策简称、观点转向、跨平台重复、日期过滤，测 Recall@K/nDCG、引用准确率、P95 latency 与 CPU/内存。初期不分区，只有查询计划/数据量证明必要才新增索引；GIN/HNSW有写入和磁盘成本。基础索引见 schema.sql，使用 EXPLAIN (ANALYZE,BUFFERS) 核验真实负载。
## 6. 备份、恢复与升级

按 [ADR-314](../../adr/ADR-314.md) 规划每日北京时间 04:00 逻辑备份，保留 7 份日备份和 4 份周备份，每月在隔离环境演练，用户手动备份/恢复。备份目标应为不同磁盘/外部目录，不能仅存同一故障域。默认包含数据库全部业务文字、图片、配置、模型/Schema 版本、文件清单和密文；7天音视频按用户选择，默认不进入长期备份以免抵消清理策略，尚未转写的关键媒体建议纳入短期恢复包（待确认）。索引可重建；凭证主密钥独立离线备份，禁止写进同一明文包。无主密钥仍可恢复业务数据，平台需要重新扫码。

一致性协议：备份窗口冻结清理、归并与新媒体登记/版本写入的短暂边界，建立一致快照与媒体清单，对清单 Blob 持久 hold；恢复后台写入后复制不可变封存文件，pg_dump 使用一致快照（需实现并验证 pg_export_snapshot / pg_dump --snapshot 的生命周期，或维护窗口内完成 dump），核对每文件哈希，清单记录数据库迁移版本、时间、文件状态和是否包含音视频，最后释放 hold。录制可写独立 spool，但登记延迟须可恢复，不能长时间阻断采集。备份进行中失败清理临时包，不能标为成功。不要直接复制运行中 PG data 目录当作一致备份。

恢复必须在隔离目录及新数据库验证：扩展/版本兼容、pg_restore、文件哈希、引用完整性、媒体缺失标记、迁移、重建可重建索引、重新授权、队列/lease reconciliation（禁止恢复过期进程的活跃权），通过检查后再切换；失败保留原数据。日备份目标 RPO ≤24h（最后成功一致备份且包含的资产），RTO 候选 ≤2h，取决于数据库和媒体量；不保证尚未备份的直播或外部可用性。每次升级前备份，Alembic revisions 不改已发布 migration；扩展升级、Procrastinate schema 单独测试，破坏性迁移需明确审批与回滚/恢复策略。
## 7. POC / 验收

| ID | 验证 | 通过条件 |
|---|---|---|
| DB-01 | PostgreSQL17+扩展真实迁移 | 空库执行 DDL，SQLAlchemy/Alembic upgrade，字段/约束一致 |
| DB-02 | 双平台身份 | 同博主可双平台启用并同时录制；同账号活动场次与租约唯一；重复平台ID及跨博主错绑拒绝 |
| DB-03 | 并发归并及拆分 | 50组并发重复候选测试无错误自动合并、无重复逻辑付费意图，旧引用可访问 |
| DB-04 | 版本冲突 | 两个并发修订不得静默覆盖；旧报告仍引用旧版本，源稿不变 |
| DB-05 | 分片与缺口 | 重启/迟到分片可恢复并重新生成时间轴，缺口不伪造 |
| DB-06 | 队列故障 | 投递前/后杀进程，最终恢复，无重复应用结果；ARCH-08 POC仍保留 |
| DB-07 | SSE乱序 | 并发事务逆序提交及重连无漏事件；过期游标触发快照 |
| DB-08 | 媒体清理 | 活跃hold、共享blob、手动锁定保护；删除中断可恢复，引用可读 |
| DB-09 | 预算并发 | 50并发预留不超新请求准入预算；未知结算不盲释放，账本可对账 |
| DB-10 | 中文检索/Embedding | 与精确向量基线比较召回、延迟及资源，ARCH-13 POC仍保留 |
| DB-11 | 备份恢复 | 隔离恢复、哈希/引用验证、密钥缺失时安全降级，无重复运行旧lease |
| DB-12 | 安全与运维 | 业务role不能迁移/读取不必要凭证；日志无秘密；SQL注入由M0-02验证；路径逃逸由SEC-03/M2-04验证 |

## 7.1 M0-02 与 M0-03 历史验证

- 当时从空库按 9 个 Revision 从 `m002_0001` 升级至 `m003_0001`，该版 82 张业务表加
  `alembic_version` 共 83 张 `finintel` 表，另有 4 张 Procrastinate 表。
- Alembic `check` 无 ORM/Schema drift（仅忽略生成列 nullable 的 Alembic 已知比较项）。
- 在 Runtime V0.5 基线注入非法 Attempt 后，升级 DDL 修复 Revision 原子失败；清理异常
  数据后重试成功，重复 `upgrade head` 为 no-op。
- owner/migrate、app、backup 角色隔离通过；app 不可 DDL/扩展/角色管理，不可读取凭证
  ciphertext；backup 可读不可写。
- 历史真实 PostgreSQL 专项覆盖当时的直播平台唯一性（ADR-161 已取消该配置约束）、跨博主归属、版本指针、历史不可变、共享媒体、
  投递代次/fence、预算并发与 unknown 对账保护、Outbox/SSE、DAG/Barrier、全文与向量维数。
- M0-03 的 Session token/CSRF 只存摘要；密码模式使用 Argon2id并持久登录限速。API、Collector、
  Worker、Scheduler 的 Secret key scope 已按角色隔离。
- 按 ADR-034，M0-02 的真实库测试使用注入字符串验证 SQL 参数化；日志脱敏由 M0-03
  Compose 证据承接，媒体路径逃逸继续由 SEC-03/M2-04 验证，不能视为已通过。
- linux/amd64 数据库产物未实际运行；Alembic、SQLAlchemy/psycopg 依赖本身为架构无关，
  但 DEP-05 仍保留未验证。
## 8. 参考资料
- PostgreSQL 17 GIN: https://www.postgresql.org/docs/17/textsearch-indexes.html
- PostgreSQL 17 partial indexes: https://www.postgresql.org/docs/17/indexes-partial.html
- PostgreSQL 17 CREATE INDEX: https://www.postgresql.org/docs/17/sql-createindex.html
- pgvector: https://github.com/pgvector/pgvector
