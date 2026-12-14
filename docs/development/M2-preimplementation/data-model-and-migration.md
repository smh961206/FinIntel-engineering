# M2 多 P 与系列关系：数据模型和迁移设计

- 状态：提案，待 M2 迁移评审
- 目标：在不破坏现有内容引用的前提下，让一个平台发布容器能映射多个内容单元，并为
  跨视频系列提供候选、确认和不可变版本
- 不是可直接执行的 Alembic Revision

## 1. 现有模型的问题

当前 `publications` 只有一个 `content_id`。`media_artifacts`、`transcript_segments` 和
`source_anchors` 可以用 `part_no` 区分分 P，但 `part_no` 会随平台调序变化，不能承担稳定
身份。`content_relations` 只有源/目标、关系类型和 JSON 映射，不能表达多成员顺序、候选与
确认分离、证据版本、并发修改和待审变更。

因此不应继续扩充 `part_no` 的含义，也不应把系列直接塞入 `content_relations` 的 JSON。

## 2. 目标逻辑模型

```text
Publication（平台发布容器）
  └─ PublicationUnit（稳定内容单元）
       ├─ content_id → Content（现有逻辑作品及全部下游产物）
       ├─ provider_unit_id：B站 cid / 抖音视频 ID
       └─ 每次观测由 PublicationVersion + UnitSnapshot 固化

Series（稳定系列容器）
  ├─ SeriesVersion（不可变候选/确认/拒绝/变更版本）
  │    ├─ SeriesMemberVersion(position, content_unit_id)
  │    └─ SeriesEvidence(anchor, support/contradict, source version)
  └─ current_confirmed_version_id（只有用户确认后可切换）
```

### 2.1 `publication_units`

统一表示可独立分析的内容单元。B站一个 P 一行；抖音一个视频一行。

| 列 | 类型与约束 | 语义 |
|---|---|---|
| `id` | UUID PK | 内部稳定内容单元 ID |
| `publication_id` | UUID NOT NULL FK | 所属平台发布 |
| `creator_id` | UUID NOT NULL | 与发布一致，便于复合外键校验 |
| `content_id` | UUID NOT NULL FK | 逻辑内容及现有下游产物的所有者 |
| `unit_kind` | text CHECK | `bilibili_part` 或 `douyin_video` |
| `provider_unit_id` | text NULL | B站稳定 `cid` 或抖音视频 ID；未验证旧数据为空 |
| `identity_state` | text CHECK | `VERIFIED`、`UNRESOLVED`、`CONFLICT` |
| `availability` | text CHECK | `AVAILABLE`、`UNAVAILABLE`、`UNKNOWN` |
| `first_seen_at` | timestamptz | 首次确认身份的观测时间 |
| `last_observed_at` | timestamptz | 最近一次成功观测时间 |
| `created_at` | timestamptz | 创建时间 |

约束：

- `UNIQUE (publication_id, unit_kind, provider_unit_id)`，`provider_unit_id IS NULL` 不参与
  唯一比较；同一发布容器内同一稳定标识只能绑定一个内容单元。
- `UNRESOLVED` 必须有稳定内部 ID、`content_id` 为空或指向保留历史内容，但不得伪造
  `provider_unit_id`；推荐旧数据占位仍保留原 `content_id`，把 `provider_unit_id` 设为空。
- `VERIFIED` 必须非空稳定 ID；`CONFLICT` 不得绑定到新的正式内容单元。
- `publication_id, creator_id` 必须与 `publications` 一致；`content_id, creator_id` 必须与
  `contents` 一致。
- `unit_kind` 与发布平台匹配：B站仅 `bilibili_part`，抖音仅 `douyin_video`。若以后平台
  出现多 P，必须先改能力矩阵和迁移，不动态猜类型。
- 抖音内容单元可不另建重复的 `douyin_video` 业务概念，但统一表中的一行使系列成员、任务
  幂等和跨平台阶段复用使用同一内部内容单元 ID。

### 2.2 清单快照

复用现有 `publication_versions` 保存不可变发布元数据，再增加：

#### `unit_snapshots`

| 列 | 类型与约束 | 语义 |
|---|---|---|
| `id` | UUID PK | 快照 ID |
| `publication_id` | UUID NOT NULL | 发布容器 |
| `publication_version_id` | UUID NOT NULL UNIQUE | 对应不可变发布版本 |
| `manifest_hash` | text NOT NULL | 规范化、稳定排序后的单元清单哈希 |
| `observed_at` | timestamptz NOT NULL | 成功观测时间 |
| `schema_version` | text NOT NULL | Adapter 归一化版本 |

#### `unit_snapshot_items`

| 列 | 类型与约束 | 语义 |
|---|---|---|
| `snapshot_id` | UUID NOT NULL FK | 所属清单快照 |
| `unit_id` | UUID NOT NULL FK | 稳定内容单元 |
| `observed_position` | integer > 0 | 本次观测的 1-based 顺序，不作为身份 |
| `title` | text NULL | 本次观测标题 |
| `duration_ms` | bigint >= 0 NULL | 平台声明时长 |
| `availability` | text NOT NULL | 本次观测可用性 |
| `media_identity` | jsonb NOT NULL | 已授权取得的非敏感版本线索 |
- `UNIQUE (snapshot_id, unit_id)`、`UNIQUE (snapshot_id, observed_position)`。
- `media_identity` 只包含大小、时长、校验值或稳定版本号等已允许字段；不存签名媒体 URL。
- 响应缺稳定标识、重复位置、部分解析或字段冲突时整个清单不发布；不生成半份快照。

### 2.3 `unit_snapshot_changes`

差异是持久审计和任务来源，不从当前投影临时推导：

| 列 | 语义 |
|---|---|
| `id` | UUID PK |
| `from_snapshot_id` / `to_snapshot_id` | 可空的前后快照；首次采集 `from` 为空 |
| `unit_id` | 受影响的稳定内容单元 |
| `change_kind` | `ADDED`、`TITLE_CHANGED`、`REORDERED`、`UNAVAILABLE`、`RESTORED`、`MEDIA_CHANGED`、`CONFLICT` |
| `before_json` / `after_json` | 仅含允许的展示和媒体版本线索，不含媒体 URL 或凭证 |
| `created_at` | UTC 时间 |

`CONFLICT` 或 `UNVERIFIED_MEDIA_CHANGE` 不自动触发付费阶段。`ADDED` 以
`(unit_id, media_identity_hash)` 生成单 P 任务；仅顺序/标题变化不生成媒体任务。

### 2.4 系列与不可变版本

#### `series`

- `id` UUID PK；`creator_id` 同博主；`created_at`；
- `current_confirmed_version_id` 可空，只能指向同一系列 `status=CONFIRMED` 的版本；
- 候选首次出现时可创建 `series` 行但当前确认指针为空；对外只在专属 candidate 资源或
  `candidate` 视图中展示，不把它算作已确认系列。

#### `series_versions`

- `id` UUID PK，`series_id`，`revision` 正整数，`status`：
  `CANDIDATE | CONFIRMED | CHANGE_PROPOSED`；
- `change_kind`：`NEW`、`APPEND`、`INSERT`、`REORDER`、`REMOVE`、`RESTORE`、`MERGE`、
  `SPLIT`；拒绝由独立决策记录表达，不是版本变更类型；
- `base_confirmed_version_id` 可空；变更提案必须绑定当时已确认版本；
- `source_proposal_version_id` 可空，已确认版本可记录它来自哪个候选/变更提案；
- `input_manifest_hash`、`algorithm_version`、`model_config_hash` 可空；用户手工修订可空；
- `created_by`：`MODEL_PROPOSAL | USER | SYSTEM_MIGRATION`；`created_at`；
- `reason` 可空；`UNIQUE (series_id, revision)`；版本正文和状态均只追加不更新。

确认候选时不在原候选上把 `CANDIDATE` 改成 `CONFIRMED`，而是在同一事务新建一个
`CONFIRMED` 版本，复制模型提案或用户确认后的顺序与证据，并写下来源提案 ID；拒绝只写
独立决策，不修改候选。并发确认锁 `series` 行，校验 `If-Match`、当前确认版本和提案基
版本。旧 Worker 或过期页面不能把确认指针切到竞争版本。

#### `series_decisions`

- `id` UUID PK、`series_id`、`proposal_version_id`、`decision`：`CONFIRM | REJECT`；
- `result_version_id` 可空；`CONFIRM` 必须指向新建的 `CONFIRMED` 版本，`REJECT` 为空；
- `actor`、`reason`、`created_at`；
- `UNIQUE (proposal_version_id)`：一个不可变提案最多被决定一次；用户改变主意或出现新证据
  时创建新提案版本，不能重写旧决定；
- 决策记录、结果版本、当前确认指针、Outbox 与索引失效登记在同一短事务提交。

#### `series_version_members`

- `series_version_id`、`position`（1-based）、`unit_id`；
- `UNIQUE (series_version_id, position)`、`UNIQUE (series_version_id, unit_id)`；
- 成员只能来自同一 `creator_id`；程序拒绝重复成员和有环顺序；
- 已归并到同一 canonical `Content` 的多个来源单元不得作为两个独立成员；系列成员必须
  解析为不同的等价判定后逻辑内容，重复发布只增加来源，不增加集数；
- 成员是内部内容单元，不等同于平台发布；引用证据时另保存实际发布版本与锚点。

#### `series_evidence`

- `series_version_id`、`unit_id`、`anchor_id` 或 `publication_version_id`；
- `polarity`：`SUPPORTS | CONTRADICTS`；`reason_code`、可选脱敏说明；
- `anchor_id` 必须属于同一内容单元及其声明的输入版本；程序不信任模型生成的 ID；
- 同一条原文可支持某关系又被反驳时保留双向证据，不删除冲突证据。

#### `series_supersessions`

- `result_version_id`、`superseded_series_id`；
- 用于合并/拆分提案明确覆盖哪些原确认系列；应用前原系列和确认版本继续有效；
- 应用、拆分或合并必须在同一短事务中创建/更新目标系列版本与确认指针，再写 Outbox；
  低层系列分析任务在事务外运行。

### 2.5 系列线索

`series_profile_versions` 保存每个内容单元的版本化派生线索：输入识别/分析版本清单哈希、
模型/Prompt/Schema 版本、结构化正反线索。线索不是永久事实，不直接代替系列关系；只有
经证据校验并被版本引用的锚点可进入正式审核界面。

## 3. 与现有表的关系

- `publications.content_id` 在扩展阶段保留但不作为多 P 权威映射。新代码只通过
  `publication_units` 解析内容单元；单 P 发布对应一行，兼容现有读取路径。
- `Content`、`Document`、`DocumentVersion`、`MediaArtifact`、`TranscriptSegment`、
  `SourceAnchor` 继续使用 `content_id`。由于每个内容单元有自己的 `content_id`，无需把
  `part_no` 扩散成新的主键。
- `part_no`/`observed_position` 仅作为快照投影，可由历史 `unit_snapshot_items` 还原某次
  报告中看到的 P 号。
- 归并后把内容单元的 `content_id` 指向 canonical logical content 时，必须保留原内容单元
  映射和 alias；不能因归并让两个 P 变成同一 P。
- 现有 `publication_versions`、媒体和锚点不可变约束不放松；系列版本也必须不可变。
- `series.current_confirmed_version_id` 与版本记录存在循环外键，迁移时先建表与版本 FK，
  再以可延迟约束或独立 `ALTER TABLE` 添加指针 FK；确认事务先插入新版本与决策，再更新
  指针，任何一步失败全部回滚。

## 4. 扩展迁移步骤

建议采用 expand/contract，不在一个 Revision 中删除旧字段或跨表重写：

### 4.1 Expand

1. 新建 `publication_units`、快照、差异、系列、系列版本、成员、证据、覆盖和线索表。
2. 增加外键、CHECK、唯一索引和按 `creator_id/status`、`unit`、`snapshot` 查询所需索引。
3. 不改现有 `publications.content_id`、`part_no`、`content_relations` 的语义和约束。
4. 所有新功能由代码配置关闭，旧读写路径不受影响。

### 4.2 Backfill

1. 每个现有发布创建一个 `publication_units` 占位记录并保留原 `content_id`。
2. 抖音的 `provider_unit_id` 可由已校验 `publications.external_id` 回填为 `VERIFIED`；
   仍须核对平台为 `douyin` 且类型为视频。
3. B站只有已有真实、可追溯的稳定 `cid` 证据时才绑定 `VERIFIED`。只有 `part_no`、
   标题或旧人工数据时保持 `UNRESOLVED`，不猜造 `cid`。
4. 只有现有 `publication_versions.metadata` 中存在经过 Adapter 校验的分 P 清单，才能回填
   对应快照；历史手工/未知 JSON 不转换。
5. 旧内容默认不建立任何系列关系或候选。

回填必须可重复运行，按稳定业务键 upsert 或 skip；每批记录数量、跳过原因和哈希，不读取
真实凭证，不调用外部平台，不在数据库事务中做外部 I/O。

### 4.3 Dual-read 与 Contract

1. 新业务代码先写/读新映射，同时验证单 P 结果与原路径一致。
2. 观测结果确认无旧读者后再停止使用 `publications.content_id` 作为权威指针；该列在
   过渡期保留为只读兼容字段或由单 P 映射维护。
3. 删除旧列、迁移 `part_no` 或改变旧 DTO 必须另立 Alembic Revision 和兼容性评审；
   不在 M2 初次迁移中执行。

## 5. 约束与并发测试

正式迁移必须用真实 PostgreSQL 17 证明：

- 同一发布不能出现两个相同稳定 `provider_unit_id`；
- 一个 `VERIFIED` 内容单元不能跨博主或关联错误平台；
- 同一快照不能有重复成员或重复位置；
- 一个系列的当前确认指针不能指向候选、变更提案或其他系列版本；
- 同一候选版本不能产生两条决策，也不能在拒绝后把原版本重新确认；
- 已归并到同一 canonical logical content 的来源不能重复成为两个系列成员；
- 两个事务并发确认同一系列不同版本时只有一个成功，另一个得到 412/409；
- 新 P 快照、单元、差异与 Outbox 同事务提交；中途失败全部回滚；
- 列表/分页查询不因 `UNRESOLVED` 历史记录产生重复内容单元；
- 回填重复执行幂等，缺失稳定标识的旧记录不被伪造；
- 系列/快照版本不能被 UPDATE 或 DELETE 修改；修正追加新版本。

## 6. 回滚

- 扩展阶段代码关闭后，新表可保留但不再写入，不需要破坏性删除。
- 不得以 `downgrade` 删除有用户确认、证据或票证的系列版本。生产回滚是停止新功能并恢复
  已验证备份；开发/临时库删除新 Revision 仅按迁移测试流程。
- 若发现映射错误，把受影响内容单元置 `CONFLICT` 并保留旧映射与审计，重新观测后追加
  修正；不得静默改绑 `cid`、删除报告或清空历史锚点。
