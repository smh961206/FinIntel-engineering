# M2 多 P 与系列关系：工作流、幂等与恢复设计

- 状态：提案，待任务运行时与 DAG 评审
- 依据：`docs/architecture/task-runtime.md`、ADR-037、ADR-038
- 正式落点：`config/workflows/dags.yaml`、`config/runtime/queues.yaml`、业务 Handler、恢复扫描

## 1. 拆分原则

现有 `publication_video` 以一次 `publication.discovered:video` 触发整份作品。目标模型需要
拆成“发布同步、单内容单元、投稿汇总、系列线索、系列候选、系列综合”，不能让一个任务
永久等待未来可能出现的分 P 或系列成员。

| 工作流 | 触发 | 输入边界 | 输出 |
|---|---|---|---|
| `publication_sync` | 周期复查、手动刷新、新作品发现 | 平台、发布 ID、授权租约、Adapter 版本 | 新清单版本或明确无变化；差异与 Outbox |
| `video_unit_pipeline` | `publication_unit.added` 或媒体版本变化 | 稳定 content unit、媒体版本 | 该单元独立转写、时间轴、报告、锚点和索引 |
| `publication_overview` | 用户请求或当前清单覆盖达到策略 | 冻结清单版本、所选单元分析版本 | 新的投稿级汇总版本 |
| `series_profile` | 单视频必要识别/分析版本完成 | content unit + 明示输入版本集 | 版本化正反系列线索和证据 |
| `series_candidate` | 新线索发布、关系状态改变、算法重跑 | 同博主候选、基线关系哈希、算法配置 | 新候选或变更提案；不修改确认关系 |
| `series_synthesis` | 用户确认/修订系列或成员分析新版本 | 确认关系版本 + 成员分析清单 | 系列综合新版本 |
| `review_apply` | 用户在 API 中提交确认/拒绝/修订 | 当前系列版本、If-Match、命令正文 | 复核并提交确认版本；不执行模型调用 |

`review_apply` 是同步领域事务，不强行为普通队列任务。它提交后通过 Outbox 唤醒
`series_synthesis` 或索引任务。若实现评审选择异步返回，也必须先在短事务登记命令和
期望版本，不能把“已接收”当作已确认。

## 2. `publication_sync`

### 2.1 节点

```text
claim_refresh
→ fetch_detail（平台 Adapter；外部调用）
→ normalize_and_validate（稳定单元 ID、清单完整性）
→ persist_observation（短事务：比较哈希、写版本/差异/Outbox）
→ fanout_units（只为新单元或已证实变化的媒体版本登记任务）
```

- 取详情前校验当前平台凭证租约与目标归属；不得在 DB 事务内等待网络。
- `fetch_detail` 可重试，但相同清单只落一个版本。Adapter Schema 异常不生成空清单。
- `persist_observation` 锁发布行的短事务内读取当前清单、复查 CAS、写入版本及差异；
  无需维护一个无约束的“最新分 P 数”字段。
- `fanout_units` 根据已提交差异生成确定性任务键；投递重复由业务任务唯一键吸收。

### 2.2 定时复查

- 调度器保存每个发布目标的 `next_refresh_at`、连续失败次数和退避；新作品发现与已有 BV
  详情复查使用同一持久调度，不依赖内存 timer。
- 详情复查不因作品很旧而永久停止。采用按活跃度/最近失败分层的错峰频率，具体间隔由平台
  限频和 POC 确认，不以一次列表扫描替代详情复查。
- 手动 API 刷新只创建一个有新运行意图的同步请求；同一幂等键重放返回原回执。对同一发布
  已有可兼容在途刷新时，可以合并唤醒，但必须记录对应请求，不能丢用户操作。
- 连续授权/网络失败保留上次成功清单和 `last_success_at`，只在 UI 标记新鲜度未知。

## 3. `video_unit_pipeline`

### 3.1 按内容单元执行

```text
resolve_unit_media
→ download（按媒体版本）
→ fingerprint
→ dedup_and_stage_reuse
→ extract_audio
→ asr
→ correct
→ visual_analysis（必要且获准）
→ coverage_barrier
→ final_timeline
→ claims_views_events
→ report（与 verify_all 并行）
→ supplement_after_verify
→ index
```

- B站每个 `cid`、抖音每个视频 ID 都对应一个 `content_unit_id`，任务只消费该单元的媒体。
- 标题或 P 号变化不改变任务输入；媒体字节或经确认版本变化才使媒体阶段失效。
- `per_part` 不再只是 DAG 内循环变量，而是持久业务任务的一个稳定作用域。
- 单 P 预算耗尽不等待其他 P；已有逐字稿、报告和引用继续可读。
- 同一逻辑内容的跨平台阶段复用以指纹/输入版本/配置签名为准，不能因标题相同复用。

### 3.2 不重复付费

- 下载成功但 ASR 超时：只按业务阶段重试/对账，不由队列再启动一份独立自动重试。
- 新 P 加入不使旧 P 的 ASR、OCR、总结或核验失效。
- `publication_overview` 失败不回滚单 P 成功产物；新汇总版本可单独重试。

## 4. `publication_overview`

- 输入固定为 `publication_id + manifest_version_id + member_analysis_manifest_hash +
  prompt/model/config versions`。
- 只等待该冻结清单内的单元达到终态或有明确缺失清单，不等待未来新 P。
- 新 P 产生新 manifest 后，旧汇总仍可读并标记覆盖到的清单；如用户需要完整汇总，再创建
  新运行，不偷偷改写旧版。
- 若旧汇总包含人工修订，新的自动汇总进入 `CANDIDATE`/待审，不自动切换到当前版本。

## 5. 系列工作流

### 5.1 `series_profile`

输入至少包含当前允许的：

- 发布标题/文案/封面等元数据版本；
- ASR/OCR/视觉识别与校对稿版本；
- 视频/图文分析、时间轴和可引用锚点清单；
- 明确的覆盖缺口。

输出为不可变 `series_profile_version`：结构化正反线索、每条证据对应真实 anchor 和输入
版本、模型/Prompt/Schema 版本。缺失某种识别时不制造对应线索。

任务键：

```text
series_profile:{content_unit_id}:{input_versions_hash}:{profile_contract_hash}
```

### 5.2 `series_candidate`

先按博主召回，再比较：

1. 本博主已有未关联内容、候选链、已确认系列；
2. 已确认但未匹配的平台合集线索（平台能力存在且已授权时）；
3. 标题族、明确集数/系列名、示例视频 ID/链接；
4. 实体、事件和主题相似；
5. 已确认系列末尾和中间缺口。

召回只确定比较范围。模型输出提案，程序校验同一博主、引用、同平台范围和重复/环；
候选写入时保存 `base_relation_state_hash`。执行期间系列被用户确认或修改，旧任务仍可记
诊断，但不得把竞争结果发布为当前关系。

任务键：

```text
series_candidate:{creator_id}:{profile_set_hash}:{relation_state_hash}:{algo_config_hash}
```

相同键重复投递不重复调用模型。新增一条视频只生成新的受影响运行，不把整位博主历史全部
标为失效。

### 5.3 用户决策与并发

- API 锁 `series` 行，校验 If-Match、提案版本、基确认版本、成员同博主同平台、无重复；
- `CONFIRM` 追加新的已确认版本和独立 `series_decisions`，原子切换当前指针；`REJECT`
  只追加拒绝决定，不修改候选状态；同一逻辑内容的重复来源不能成为两个成员；
- 两个用户/标签页同时确认不同提案时，后到者得到 412 并读最新状态，不覆盖先到者；
- 应用后在同一事务写 Outbox，由后台生成综合、更新索引和通知；
- 命令幂等回执包含原始结果，重试相同键不再次切换版本。

### 5.4 `series_synthesis`

```text
load_confirmed_relation_version
→ load/member coverage
→ per-member extraction（可复用已有产物）
→ cross-video reconciliation
→ derive missing/ordered gaps
→ synthesize version
→ verify citations and domain rules
→ index
```

- 只消费 `CONFIRMED` 版本；候选仅用于审核界面，不进入正式系列综合或知识库默认答案。
- 综合输入使用 `(series_version_id, sorted member analysis versions, config hash)` 冻结。
- 新成员或成员分析更新生成新综合版本；旧版本、人工编辑和旧引用不覆盖。
- 模型缺失、预算等待只暂停综合，不阻塞单视频报告和已确认关系查看。

## 6. 幂等与并发键

| 阶段 | 业务幂等键（规范 JSON 哈希） | 说明 |
|---|---|---|
| 平台详情观测 | `publication_id + normalized_manifest_hash + adapter_version` | 只有新清单才写版本 |
| 差异展开 | `to_snapshot_id + unit_id + change_kind` | 同一差异不重复 fanout |
| 单单元媒体阶段 | `unit_id + media_version_hash + workflow_version + config_sig` | P 号不参与 |
| 阶段复用 | `stage + canonical_inputs + config_sig` | 与现有阶段复用规则一致 |
| 系列线索 | `unit_id + input_versions_hash + profile_contract_hash` | 输入不全记录缺口 |
| 候选 | `creator_id + profile_set_hash + relation_state_hash + algo_config_hash` | 并发改变则重编译 |
| 投稿汇总 | `publication_id + manifest_version_id + analysis_manifest_hash + config_sig` | 不等待未来 P |
| 系列综合 | `series_version_id + member_analysis_manifest_hash + config_sig` | 只针对确认版本 |
| API 命令 | actor scope + operationId + Idempotency-Key + 请求 HMAC | 与命令/回执同事务 |

快速哈希用于队列去重，发布前仍比较精确输入版本与已存配置，不能只凭哈希碰撞结果复用。

## 7. 错误、等待和恢复

| 情况 | 行为 |
|---|---|
| 详情鉴权/限流/网络/Schema 异常 | 不写清单、不清空已有单元；按类别等待授权或有限退避 |
| 部分分 P 下载失败 | 只阻塞该单元；其它 P 和已有汇总可读，缺失清单明确 |
| 媒体是否变化无法确认 | 保留旧正式媒体与结果，生成待核对状态；不盲重跑付费阶段 |
| 模型输出引用无效/跨博主/环 | 整份候选不发布，保存脱敏诊断；不部分晋升 |
| 用户命令版本冲突 | 返回 412 和最新版本；不自动重放旧命令 |
| Worker 崩溃/lease 过期 | 旧 fence 不可发布；恢复扫描按业务 Task 重建唤醒与 uncheckpointed attempt |
| 外部模型请求结果未知 | 按预算未知费用对账，不自动再付费；已确认结果以 checkpoint 重放事务 |
| 系列成员媒体清理 | 关系、成员顺序、文字锚点和历史综合保留；标记媒体不可用 |
| 取消系列综合 | 停止后续工具/晋升；不改已确认关系、单视频报告或其它共享任务 |

## 8. 观测指标与测试

至少记录：详情复查成功率/新鲜度、清单差异类型和数量、新增 P 到处理的延迟、旧单元重复
任务数、候选创建/确认/拒绝率、待审变更年龄、陈旧提案冲突数、系列综合失败/部分完成、
未知费用和取消泄漏。

故障注入必须覆盖：

- 详情请求成功但提交前/后进程崩溃；
- 新 P 与用户手动刷新并发、两个 Worker 写同发布清单；
- 候选生成期间用户确认另一个版本；
- Outbox 已提交但队列投递/ACK 丢失；
- 模型已响应但事务失败、预算等待、部分引用无效；
- 用户确认后 Worker 迟到结果、系列合并/拆分并发；
- 媒体清理同时生成系列综合、成员被删除/恢复。

离线 fixture/Fake 只能证明任务和事务语义；真实抖音平台合集字段、B站新 P 复查和外部分类
效果必须另获授权并记录证据。
