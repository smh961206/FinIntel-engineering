# M2 多 P 与系列关系：OpenAPI 和 DTO 契约草案

- 状态：提案，待接口评审；不得作为现行 API 文档发布
- 机器草案：[openapi-proposal.yaml](openapi-proposal.yaml)
- 样本：[contract-samples.json](contract-samples.json)
- 正式落点：评审通过后合入根目录 `openapi.yaml`，生成 TS 类型并补后端 DTO/契约测试

## 1. 公开资源

### 发布内容单元

`GET /api/v1/publications/{publication_id}/units`

- 返回该发布当前已识别的稳定内容单元。
- B站多 P 返回每个 `cid` 对应的一行；抖音视频返回一个 `douyin_video` 单元。
- `observed_position` 是当前快照的展示序号，不是 ID。
- 未验证旧记录可返回 `identity_state=UNRESOLVED`，不返回伪造 `provider_unit_id`。
- 不返回媒体签名 URL、Cookie 或平台原始响应。

`POST /api/v1/publications/{publication_id}/refresh`

- 登记一次自动详情复查，返回 `202 Accepted + task_id`；不在 HTTP 请求内访问平台。
- 必填 `Idempotency-Key`；相同键与相同请求返回原回执，不同请求返回 409。
- 429/授权/结构失败由任务状态和后续通知展示，不影响已有清单。

### 系列读取

`GET /api/v1/series`

- 按 `creator_id`、`status` 和稳定 keyset cursor 筛选，默认只看当前可审核/可展示版本。
- `status` 表示请求视图：`CANDIDATE` 返回待审候选，`CONFIRMED` 返回已确认系列；
  `CHANGE_PROPOSED` 返回存在待审变更的已确认系列。
- 不返回虚假的总数。

`GET /api/v1/series/{series_id}`

- 返回系列稳定 ID、当前确认版本、最新未决候选/变更提案、成员及证据；已拒绝提案不
  作为可审核提案返回，但可通过决策历史读取。
- 响应 `ETag` 由系列修订号与关系版本生成；所有修改必须发送 `If-Match`。
- 证据只包含公开/授权内容 ID、冻结原文、本地时间范围和版本 ID，不包含模型隐藏推理。

## 2. 用户命令

所有命令要求同源 session、CSRF、`Idempotency-Key`；改变已有资源时还要求 `If-Match`。
相同幂等键与不同规范化正文发生冲突返回 409；过期 ETag 返回 412；Schema/领域校验返回
422。确认、拒绝和修订是同步短事务，成功后返回新 `SeriesDetail`；系列摘要和知识索引
由事务 Outbox 异步更新，不在请求内调用模型。

### 候选或变更决策

`POST /api/v1/series-proposals/{proposal_id}/decision`

请求：

```json
{
  "decision": "CONFIRM",
  "ordered_content_unit_ids": ["...", "..."],
  "reason": "内容明确承接"
}
```

- `CONFIRM` 确认该具体候选/变更版本；`REJECT` 拒绝。
- `ordered_content_unit_ids` 可省略表示接受提案顺序；提供时必须与原提案成员集合一致，
  只允许用户调整顺序。增删成员必须走新修订命令。
- 确认 `CHANGE_PROPOSED` 时，服务端在同一事务验证基确认版本仍是当前版本，创建新的
  `CONFIRMED` 版本并切换 `current_confirmed_version_id`；原提案不可变。
- 确认新系列候选时同样创建首个 `CONFIRMED` 版本。`REJECT` 只追加决策记录，不修改
  候选、不删除证据；同一候选不能被再次决定。
- 响应 `SeriesDecisionResult` 包含决策 ID、结果版本 ID 和更新后的系列详情。
- 陈旧页面、已被另一提案改变的系列或当前版本不一致返回 412；不会覆盖新结果。

### 手动创建与修订

`POST /api/v1/series`

- 用户明确创建同一博主的系列；正文提供至少两个内容单元的有序 ID 与理由。
- 初始即为用户确认版本，不伪装是模型候选。

`POST /api/v1/series/{series_id}/revisions`

- 用户基于已确认版本追加、插入、重排、移除或恢复成员；必须带 `base_version_id` 与
  `If-Match`。
- 新版本直接成为用户确认版本；旧确认版本与证据保留。
- 新建系列至少两个成员；用户移除或拆分后允许留下一个成员的历史系列容器，但 UI 不再把
  单成员容器描述为“连续多视频系列”。以后加入第二个成员仍沿用原系列 ID。
- 模型后续发现冲突只创建 `CHANGE_PROPOSED`，不得修改该用户版本。

`POST /api/v1/series/{series_id}/split`

- 请求带基确认版本、至少两个新成员组与理由。
- 服务端验证所有原成员恰好出现在一个组中，在同一事务创建目标系列确认版本、使原系列
  旧版成为历史并写审计；返回来源系列和新建系列。

`POST /api/v1/series/merge`

- 请求带两个以上待合并系列、各自当前确认版本、合并后有序成员和理由。
- 服务端校验版本未变化、全部成员属于同一博主且没有重复，创建/更新目标确认版本并保留
  被合并系列的旧版本与来源映射。是否为被合并系列保留只读 alias 由实现报告记录，不能
  删除历史链接。

## 3. DTO 约束

- 所有 UUID、时间为字符串；时间为带时区 RFC 3339 UTC，媒体偏移为非负安全整数。
- `local_start_ms` 与 `local_end_ms` 必须成对或同时为空，结束大于开始；它们只属于一个
  内容单元，不是系列总时间。
- `SeriesVersion.status` 只允许 `CANDIDATE`、`CONFIRMED`、`CHANGE_PROPOSED`；确认和拒绝
  都追加独立记录，不修改原版本状态。历史确认版本仍为 `CONFIRMED`，由当前指针区分。
- `change_kind` 只允许 `NEW`、`APPEND`、`INSERT`、`REORDER`、`REMOVE`、`RESTORE`、
  `MERGE`、`SPLIT`；拒绝由独立决策记录表达。
- 证据 `polarity` 只有 `SUPPORTS` 或 `CONTRADICTS`；模型置信小数不作为 API 事实或概率。
- `SeriesDetail.latest_proposal` 与 `confirmed_version` 分开，UI 不得把候选当作当前系列。
- 所有写请求 `additionalProperties: false`；未知字段不能被静默忽略。
- 当前草案只验收同平台关系：B站系列成员来自 B站，抖音系列成员来自抖音。服务端在命令
  校验阶段执行，不能只依赖前端过滤；已归并到同一逻辑内容的多个来源也不能成为两个成员。

## 4. 错误语义

| 状态 | `code` 示例 | 场景 |
|---|---|---|
| 400 | `INVALID_REQUEST` | 缺少幂等键、If-Match 或非法基础参数 |
| 404 | `SERIES_NOT_FOUND`、`PROPOSAL_NOT_FOUND` | 资源不存在或无权查看 |
| 409 | `IDEMPOTENCY_CONFLICT`、`RELATION_CONFLICT` | 同键异参、重复成员或并发改变后需重新候选 |
| 412 | `VERSION_CONFLICT` | ETag、基确认版本或提案版本已过期 |
| 422 | `EVIDENCE_INVALID`、`CROSS_CREATOR_RELATION`、`CROSS_PLATFORM_RELATION_UNSUPPORTED` | 领域规则失败 |
| 429 | `RATE_LIMITED` | 按 `Retry-After` 退避 |
| 503 | `DEPENDENCY_UNAVAILABLE` | 数据库不可用或服务未就绪 |

错误使用既有 `application/problem+json`，不回传模型原始输出、真实平台 URL 或内部堆栈。

## 5. 事件与生成类型

评审通过后应新增版本化事件主题：

- `publication.units.updated`：新清单版本和差异已提交。
- `series.candidate.created`：候选可供审核。
- `series.change.proposed`：已确认系列出现待审变更。
- `series.version.confirmed`：用户确认或手动修订已提交。
- `series.synthesis.updated`：新系列综合版本可读。

事件只携带资源 ID、版本和 revision，不携带完整逐字稿或证据正文；前端按授权 GET 获取。
OpenAPI 合入正式文件后必须重新生成 TS 类型、更新契约样本并验证服务端响应，不能手写
第二套同名类型。

## 6. 本草案仍需在正式契约评审确认

1. 拆分/合并返回同步 `200` 还是异步 `202`。本草案推荐同步提交关系变更、异步生成摘要，
   因为确认关系是短事务，摘要才需要模型和处理时间。
2. 手动创建是否允许只有一个成员。本草案要求至少两个，避免把单视频误叫系列。
3. `series` 列表是否提供平台筛选。当前按博主和状态即可，平台可由成员来源投影。

无论采用哪种选项，都不改变 ADR-037/038 的身份、审核、不可变版本和并发边界。
