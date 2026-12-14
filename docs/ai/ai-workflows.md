# AI Workflows V0.4

> V0.5 状态同步：ARCH-43～56 已确认，所有 AI POC 与阈值实测要求保留；以下 V0.4 技术内容保持不变，任务/API 参见 V0.5 架构文档。

## 1. 直播实时与最终工作流

```mermaid
flowchart TD
  A[AudioSegment finalized] --> B[ASR provider]
  B --> C[Immutable raw_asr]
  C --> D[PT-001/002 correction]
  D --> E[PT-006 tags + PT-007 entity resolution]
  E --> F[PT-003 delta per session]
  F --> G[PT-005 claims and PT-014 views]
  G --> H[S/A verification queue]
  F --> UI[Persisted event / SSE]
  H --> UI
  Z[Live session closed] --> J[Coverage and finalization]
  J --> K[PT-004 final timeline]
  K --> L[PT-005/014/024 reconcile]
  L --> M[PT-010 report]
  L --> N[Full verification]
  N --> O[Report revision]
  M --> P[Index]
  O --> P
```

采集独立于 AI。ASR 30s PCM WAV 候选，按照 ARCH-21/22 实际 PTS/采样数/录制 run 生成 start/end/precision，不用模型推断时间；保存原始输出、request id、duration 和真实媒体映射。可并行转写（全局8、单场2候选，限流 POC）；同一逻辑场次主题写入串行、真实序列及连续水位。ASR 分片成功后可显示乱序逐字稿但标注缺口；90s 缺口等待候选，超时按 missing_ranges 继续，迟到分片触发局部重建并生成修订。音视频删除必须检查未完成依赖。

### 增量上下文

每次 PT-003 输入：base timeline version ref，当前活跃主题/最近3～5主题（候选），过去3～5分钟校对稿（候选），新增分片及锚点，历史压缩摘要、连续水位、缺口和待核验事实。默认输入预算12k tokens（包含模板/工具定义）、输出2500，30～60s 更新节奏，目标语音发生至可用主题摘要 P95 90s（正常负载，待测）；如果连续到达速度超过处理能力，合并尚未处理的相邻分片批次而不丢弃内容，记录 backlog 和实际延迟。历史压缩摘要不当作原始证据，必要时召回原文。每约10分钟/主题结束可 checkpoint，冻结版本及水位；不要每次提交整场逐字稿。上下文溢出优先删重复、关闭旧主题摘要、减少非必要检索，不丢失新增内容、原文引用和 gap。

### Delta application

`timeline-delta.schema.json` 使用 oneOf 明确 APPEND/UPDATE/EXTEND/MERGE/SPLIT/CLOSE/ADD_CLAIM/ADD_PREDICTION/REQUEST_VERIFY。事务中校验 base_version、session fence、entry_ref 存在与当前版本、操作按序应用、local_key 唯一、anchor 在本场/分P且未伪造；APPEND 由 host 生成 entry_key，MERGE/SPLIT 记录旧键映射；时间取引用真实范围，不把跨 gap 标成连续覆盖；UPDATE 不删除原证据，CLOSE 状态单调，历史回看不影响写入。ADD_CLAIM/ADD_PREDICTION 是提案，走同一提取/去重规则；REQUEST_VERIFY 引用已登记 claim 或本批前序 local_key。一个批次任一非法操作整批不晋升；可修复一次，失败保存诊断。旧 base 冲突不盲目重放，以最新版本重编译或进入候选修订。事务写 timeline DocumentVersion、timeline_entries、其他合法投影及 outbox；迟到/重复分片由 input hash 幂等处理。

### 下播后

等待最后分片与已封存媒体、统计 coverage、ASR/校对缺失、媒体 gap；不能无限等待预算或上游失败，先产 partial report。PT-004 按全局顺序重建，长直播按章节分层（局部完整主题→全局合并→抽样原文校验），PT-005/014 重提取并与实时版本按原文 anchor/语义归并、PT-024 事件匹配；全量核验针对全部可核验陈述而非所有观点，已有证据按时点/有效性复用；PT-010 自动标准报告+速览，后续核验完成生成补充修订。人工编辑不覆盖；最终报告清楚显示缺失、待核验。深度报告按需触发 PT-019/022。实时报告及最终报告历史版本都保留。

## 2. 视频 / 图文 / 文章

采集、去重、指纹与阶段复用先执行；确认等价输入与配置签名才可复用。B站视频每个稳定
分 P 是独立内容单元，分别 ASR、校对和建立本地时间轴；投稿汇总以冻结分 P 清单为输入，
新增 P 产生新修订。同一 BV 不自动连续，跨 P/跨 BV 的系列候选须有原文证据并经用户
确认，模型不得把成员拼接成无间隔的全局时间。必要图片/图表按 PT-012（不默认逐帧采集；
候选关键帧选取、预算与图表识别率需 POC）。平台字幕独立 source，质量验证后才允许可配置
替代 ASR；默认 ASR 不变。视频 PT-011，图文 OCR+Vision PT-012 后汇总、文章 PT-013；
均执行 PT-005/014/024 和核验、索引。图片与段落使用稳定 anchor，不伪造秒级时间戳；
OCR length 标记不完整，图表看不清则不填数字。相同音频不同画面时只复用 ASR，新增图文
独立分析。所有自动过滤仅影响分析结果不删除原文。

抖音跨视频系列按 ADR-038 处理：单条视频先提取带原文锚点的系列线索，再与同一博主的
候选视频比较。标题、话题、相邻时间、平台合集线索和语义相似只负责召回；模型提出追加、
插入、合并、移除或独立候选，程序校验来源、锚点和无环，用户确认后才成为正式关系。
重复、切片与系列分开判断；系列综合只针对已确认关系，并保留各视频 ID 与本地时间。

## 3. 研究与报告

用户消息冻结 mode/scope/cutoff，knowledge: PT-020 本地检索；web: PT-021 本地+搜索与抓取；deep: PT-023 有限研究计划→受控工具、数据、计算→PT-022 / PT-019 报告。研究计划节点和结果 checkpoint 写 research_runs.plan，独立任务额度，用户可取消/暂停后续新调用，已发调用可能收费；重新开始复用合法证据而非盲目重复。研究 UI 展示计划、工具、证据、费用、失败原因，非内部推理。计划允许12~24步骤候选，绝对截止、调用轮数与成本取配置最严，预算不足交付 partial。所有结论标注来源、截止、缺失和方法。

日报 PT-017 / 周报 PT-018：北京时间每日/周日23:00 可配置。自然日/周半开区间，初版截至生成时，23点后迟到数据补充修订；按原始表达时间和事件时间分别组织，不用转载时间重复计数。调度 occurrence 幂等，内容和证据 snapshot 固定；跨博主聚合同一事件保留各自观点，PT-016 对比。未完成核验显示状态，报告补跑不覆盖人工编辑。预测验证按数据实际可获得时间调度 PT-015。SSE 只发布持久产物、进度与草稿 delta，正式结果需事务提交。
