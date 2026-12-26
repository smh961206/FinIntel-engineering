# FinIntel 数据字典 V1.0
M0-02 的 80 张业务表加上本地会话与限速、通知证据与巡检观察各两张，至 `m109_0001` 为 84 张。Procrastinate 框架表另计。本文作检索索引，实际约束、字段及权限以 [ORM](../../../backend/src/finintel/db/models/) 与 [迁移链](../../../backend/alembic/versions/) 为准。
未标 NOT NULL 的字段可为空（未知不等于零）。`id` 为 UUID，所有时刻为 timestamptz；
金额用 numeric；状态的完整转换规则在后续工作流阶段锁定。

## creators — 真实博主，跨平台共享身份
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `name` | `text NOT NULL` | 显示名称 |
| `active` | `boolean NOT NULL DEFAULT true` | 监控总开关 |
| `config` | `jsonb NOT NULL DEFAULT '{}'` | 博主处理偏好（非凭证） |
| `archived_at` | `timestamptz` | 归档时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## platform_credentials — 自有平台授权凭证；不是博主账号
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `platform` | `text NOT NULL CHECK (platform IN ('bilibili','douyin'))` | 平台 |
| `ciphertext` | `bytea NOT NULL` | AEAD密文（包含封装版本及nonce） |
| `key_id` | `text NOT NULL` | 外部密钥标识 |
| `state` | `text NOT NULL` | 授权状态 |
| `checked_at` | `timestamptz` | 最近检查 |
| `revoked_at` | `timestamptz` | 本地撤销时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## platform_accounts — 监控目标账号
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `creator_id` | `uuid NOT NULL REFERENCES creators(id)` | 所属博主 |
| `platform` | `text NOT NULL CHECK (platform IN ('bilibili','douyin'))` | 平台 |
| `external_uid` | `text NOT NULL` | 平台稳定用户标识 |
| `room_id` | `text` | B站标准直播间号，非 B站为空；不是会话 ID |
| `platform_user_id` | `text` | 抖音数字主播 UID，非抖音为空；直播状态轮询键 |
| `web_rid` | `text` | 抖音长期直播标识，非抖音为空 |
| `room_binding_state` | `text NOT NULL DEFAULT 'UNRESOLVED'` | 长期绑定状态 |
| `room_id_source` | `text` | 自动解析来源或待核验的 MANUAL |
| `room_checked_at` | `timestamptz` | 最近检查时间 |
| `room_error_code` | `text` | 脱敏错误码 |
| `room_binding_revision` | `bigint NOT NULL DEFAULT 0` | 防止旧结果覆盖新版本 |
| `live_enabled` | `boolean NOT NULL DEFAULT false` | 当前账号直播监控开关 |
| `publication_enabled` | `boolean NOT NULL DEFAULT true` | 作品监控 |
| `profile` | `jsonb NOT NULL DEFAULT '{}'` | 脱敏平台资料 |
| `archived_at` | `timestamptz` | 归档时须关闭直播与作品监控 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `(platform,external_uid)` 与 `(creator_id,platform)` 分别只对 `archived_at IS NULL` 的当前绑定唯一（`m101_0004`）
- `UNIQUE (id,creator_id)`
- `UNIQUE (id,platform)`
- `CHECK (platform = 'douyin' OR platform_user_id IS NULL)`

按平台互斥保存房间标识。自动绑定未命中时可录入待核验值，成功后锁定。抖音数字 UID 用于发现，首方 reflow 校验成功后才能确认或更新长期 `web_rid`。已有可信绑定的每轮探测优先检查长期房间。查询失败不清空绑定或回退版本。见[长期绑定规格](../live-room-binding-v2.md)。

## auth_sessions — 短时扫码状态，不持久化二维码秘密
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `platform` | `text NOT NULL` | 平台 |
| `state` | `text NOT NULL` | 登录状态 |
| `expires_at` | `timestamptz NOT NULL` | 到期时间 |
| `credential_id` | `uuid REFERENCES platform_credentials(id)` | 成功凭证 |
| `error_code` | `text` | 脱敏异常 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

部分唯一索引 `uq_auth_active_platform` 限制每个平台最多一条 pending 或 scanned。

## monitor_cursors — 监控锚点及上次成功状态
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `account_id` | `uuid NOT NULL REFERENCES platform_accounts(id)` | 监控账号 |
| `kind` | `text NOT NULL CHECK (kind IN ('live','publication'))` | 监控类型 |
| `cursor_data` | `jsonb NOT NULL DEFAULT '{}'` | 分页锚点、重叠扫描基线 |
| `last_success_at` | `timestamptz` | 最后成功检查 |
| `next_poll_at` | `timestamptz` | 下次检查 |
| `state` | `text NOT NULL` | 监控状态 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (account_id,kind)`

`contents.kind=article` 继续用于抖音等明确区分文章的平台。B站 Opus 不写入 `article`：
旧专栏形态和普通图文统一写入 `image_text`，`opus_type`、`legacy_article_id` 和
`source_major_type` 保留在来源快照。

## contents — 逻辑作品，归并保留旧ID
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `creator_id` | `uuid NOT NULL REFERENCES creators(id)` | 所属博主 |
| `kind` | `text NOT NULL CHECK (kind IN ('live','video','image_text','article','text','repost'))` | 内容类型 |
| `title` | `text NOT NULL` | 展示标题 |
| `first_published_at` | `timestamptz` | 最早已知发布时间 |
| `origin_at` | `timestamptz` | 原始创作/发表时间，未知为空 |
| `capture_completed_at` | `timestamptz` | 采集完成时间 |
| `state` | `text NOT NULL` | 业务状态 |
| `merged_into_id` | `uuid` | 当前重定向作品，旧ID仍保留 |
| `archived_at` | `timestamptz` | 归档时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (id,creator_id)`
- `FOREIGN KEY (merged_into_id,creator_id) REFERENCES contents(id,creator_id)`
- `CHECK (merged_into_id IS NULL OR merged_into_id <> id)`

## publications — 独立平台发布记录；归属可逆变更
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `creator_id` | `uuid NOT NULL` | 所属博主 |
| `content_id` | `uuid NOT NULL` | 当前逻辑作品 |
| `account_id` | `uuid NOT NULL` | 发布账号 |
| `platform` | `text NOT NULL` | 平台 |
| `external_id` | `text NOT NULL` | 平台内容ID，必要时含类型命名空间 |
| `canonical_url` | `text NOT NULL` | 规范来源链接（无授权参数） |
| `published_at` | `timestamptz` | 平台发布时间 |
| `first_seen_at` | `timestamptz NOT NULL DEFAULT now()` | 首次发现时间 |
| `availability` | `text NOT NULL DEFAULT 'available'` | 来源可用状态 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (platform,external_id)`
- `FOREIGN KEY (account_id,creator_id) REFERENCES platform_accounts(id,creator_id)`
- `FOREIGN KEY (account_id,platform) REFERENCES platform_accounts(id,platform)`
- `FOREIGN KEY (content_id,creator_id) REFERENCES contents(id,creator_id)`

## publication_versions — 平台原文/文案/元数据快照，追加写
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `publication_id` | `uuid NOT NULL REFERENCES publications(id)` | 发布记录 |
| `revision` | `integer NOT NULL CHECK (revision>0)` | 版本号 |
| `title` | `text NOT NULL` | 平台标题 |
| `body_text` | `text` | 原文及文案 |
| `source_hash` | `text NOT NULL` | 规范输入SHA256 |
| `metadata` | `jsonb NOT NULL DEFAULT '{}'` | 脱敏元数据 |
| `observed_at` | `timestamptz NOT NULL` | 观测时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (publication_id,revision)`
- `UNIQUE (id,publication_id)`

## content_relations — 独立作品之间的剪辑/改编/相关关系
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `source_id` | `uuid NOT NULL REFERENCES contents(id)` | 源作品 |
| `target_id` | `uuid NOT NULL REFERENCES contents(id)` | 关联作品 |
| `relation_type` | `text NOT NULL` | clip、variant、related等 |
| `mapping` | `jsonb NOT NULL DEFAULT '{}'` | 时间/章节对应及精度 |
| `active` | `boolean NOT NULL DEFAULT true` | 关系是否生效 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `CHECK (source_id<>target_id)`
- `UNIQUE (source_id,target_id,relation_type)`

## dedup_reviews — 跨平台匹配候选及审核
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `left_id` | `uuid NOT NULL REFERENCES contents(id)` | 候选A |
| `right_id` | `uuid NOT NULL REFERENCES contents(id)` | 候选B |
| `algorithm_version` | `text NOT NULL` | 指纹算法版本 |
| `signals` | `jsonb NOT NULL` | 匹配依据及各模态差异 |
| `state` | `text NOT NULL` | 待审、已确认、拒绝等 |
| `resolved_at` | `timestamptz` | 审核时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `CHECK (left_id<right_id)`
- `UNIQUE (left_id,right_id,algorithm_version)`

## merge_operations — 归并/拆分审计及逆向映射
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `review_id` | `uuid REFERENCES dedup_reviews(id)` | 候选审核 |
| `source_id` | `uuid NOT NULL REFERENCES contents(id)` | 原作品 |
| `target_id` | `uuid NOT NULL REFERENCES contents(id)` | 目标作品 |
| `operation` | `text NOT NULL CHECK (operation IN ('merge','split'))` | 操作类型 |
| `reverse_of` | `uuid REFERENCES merge_operations(id)` | 撤销目标 |
| `before_after` | `jsonb NOT NULL` | 发布归属、产物与统计变更映射 |
| `actor` | `text NOT NULL` | 系统或用户 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `CHECK (source_id<>target_id)`

## live_sessions — 一次真实直播，独立于直播间
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `content_id` | `uuid NOT NULL UNIQUE` | 对应直播作品 |
| `creator_id` | `uuid NOT NULL` | 博主 |
| `account_id` | `uuid NOT NULL` | 实际直播平台账号 |
| `external_session_key` | `text` | 可靠平台会话标识 |
| `platform_title` | `text` | 本场首次核验取得的平台直播标题，历史缺失为空；ADR-093、m102_0001 |
| `room_id` | `text NOT NULL` | 当时 B站标准房间号或抖音长期 `web_rid` 快照 |
| `provider_room_id` | `text` | 抖音单次开播房间 ID，例如 `data.data[0].id_str` |
| `platform_state` | `text NOT NULL` | LIVE/OFFLINE/UNKNOWN |
| `state` | `text NOT NULL CHECK (state IN ('ACTIVE','SUSPECT_END','FINALIZING','CLOSED','INTERRUPTED'))` | 会话状态 |
| `started_at` | `timestamptz` | 平台可信开播时间 |
| `detected_at` | `timestamptz NOT NULL` | 本地发现时间 |
| `ended_at` | `timestamptz` | 确认结束时间 |
| `clock_origin_at` | `timestamptz NOT NULL` | 本地统一会话时间原点 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `FOREIGN KEY (content_id,creator_id) REFERENCES contents(id,creator_id)`
- `FOREIGN KEY (account_id,creator_id) REFERENCES platform_accounts(id,creator_id)`
- `UNIQUE (id,creator_id)`
- `UNIQUE (id,account_id)`（ADR-162）
- 活动场次部分唯一索引按 `account_id` 约束（`m102_0003`）。

## recording_leases — 唯一录制权及 fencing
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `creator_id` | `uuid NOT NULL` | 所属博主 |
| `account_id` | `uuid NOT NULL UNIQUE` | 平台账号互斥键（ADR-162） |
| `session_id` | `uuid NOT NULL` | 对应会话 |
| `owner_id` | `text NOT NULL` | 进程实例ID |
| `fence` | `bigint NOT NULL CHECK (fence>0)` | 单调增长代次（不删除重置） |
| `expires_at` | `timestamptz NOT NULL` | 租约到期 |
| `heartbeat_at` | `timestamptz NOT NULL` | 心跳 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `FOREIGN KEY (session_id,creator_id) REFERENCES live_sessions(id,creator_id)`
- `FOREIGN KEY (session_id,account_id) REFERENCES live_sessions(id,account_id)`（ADR-162）

## recording_runs — 每次FFmpeg运行
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `session_id` | `uuid NOT NULL REFERENCES live_sessions(id)` | 直播会话 |
| `run_no` | `integer NOT NULL CHECK (run_no>0)` | 运行序号 |
| `fence` | `bigint NOT NULL` | 启动时租约代次 |
| `state` | `text NOT NULL` | 录制状态 |
| `started_at` | `timestamptz NOT NULL` | 启动时间 |
| `ended_at` | `timestamptz` | 结束时间 |
| `process_info` | `jsonb NOT NULL DEFAULT '{}'` | 脱敏进程标识和诊断 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (session_id,run_no)`

## recording_gaps — 明确记录缺失区间
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `session_id` | `uuid NOT NULL REFERENCES live_sessions(id)` | 会话 |
| `start_ms` | `bigint NOT NULL CHECK (start_ms>=0)` | 会话相对开始毫秒 |
| `end_ms` | `bigint CHECK (end_ms>start_ms)` | 结束毫秒，未知为空 |
| `reason` | `text NOT NULL` | 断流、重启或其他原因 |
| `precision` | `text NOT NULL` | 时间精度 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## media_blobs — 物理文件记录；保留删除墓碑
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `sha256` | `text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$')` | 字节哈希 |
| `relative_path` | `text NOT NULL UNIQUE` | 受控相对路径 |
| `size_bytes` | `bigint NOT NULL CHECK (size_bytes>=0)` | 文件大小 |
| `mime_type` | `text NOT NULL` | 验证后类型 |
| `state` | `text NOT NULL CHECK (state IN ('ready','deleting','deleted','missing','quarantined'))` | 物理状态 |
| `sealed_at` | `timestamptz NOT NULL` | 封存时间 |
| `deleted_at` | `timestamptz` | 清理时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## media_artifacts — 逻辑媒体引用、保留策略和派生关系
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `content_id` | `uuid NOT NULL REFERENCES contents(id)` | 历史所属逻辑作品 |
| `publication_version_id` | `uuid REFERENCES publication_versions(id)` | 具体发布快照 |
| `blob_id` | `uuid NOT NULL REFERENCES media_blobs(id)` | 物理文件 |
| `parent_id` | `uuid REFERENCES media_artifacts(id)` | 派生来源 |
| `kind` | `text NOT NULL` | video/audio/image/cover/hls/temp等 |
| `part_no` | `integer CHECK (part_no>0)` | 分P/图片序号 |
| `duration_ms` | `bigint CHECK (duration_ms>=0)` | 实际时长 |
| `retention_class` | `text NOT NULL CHECK (retention_class IN ('seven_days','permanent','temporary'))` | 保留类别 |
| `expires_at` | `timestamptz` | 可清理时间 |
| `pinned` | `boolean NOT NULL DEFAULT false` | 用户锁定 |
| `released_at` | `timestamptz` | 逻辑引用已释放 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## media_segments — 录像/ASR音频分片及实际时间映射
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `run_id` | `uuid NOT NULL REFERENCES recording_runs(id)` | 录制运行 |
| `artifact_id` | `uuid NOT NULL UNIQUE REFERENCES media_artifacts(id)` | 分片媒体 |
| `track` | `text NOT NULL CHECK (track IN ('video','audio'))` | 分片轨道 |
| `sequence_no` | `bigint NOT NULL CHECK (sequence_no>=0)` | 轨道内序号 |
| `start_ms` | `bigint NOT NULL CHECK (start_ms>=0)` | 会话相对开始 |
| `end_ms` | `bigint NOT NULL CHECK (end_ms>start_ms)` | 实际结束 |
| `source_pts` | `jsonb NOT NULL DEFAULT '{}'` | PTS、时基、采样数及映射 |
| `precision` | `text NOT NULL` | 映射精度 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (run_id,track,sequence_no)`

## fingerprints — 长期保留的指纹及算法版本
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `artifact_id` | `uuid REFERENCES media_artifacts(id)` | 媒体来源 |
| `publication_version_id` | `uuid REFERENCES publication_versions(id)` | 正文/发布来源 |
| `algorithm` | `text NOT NULL` | sha256/chromaprint/phash等 |
| `algorithm_version` | `text NOT NULL` | 算法版本 |
| `value` | `text NOT NULL` | 指纹值 |
| `metadata` | `jsonb NOT NULL DEFAULT '{}'` | 模态与采样信息 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `CHECK (artifact_id IS NOT NULL OR publication_version_id IS NOT NULL)`

## provider_configs — 供应商/模型配置，不含明文密钥
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `provider` | `text NOT NULL` | 服务商 |
| `capability` | `text NOT NULL` | chat/asr/ocr/search等 |
| `model_id` | `text NOT NULL` | 供应商模型名 |
| `secret_ref` | `text` | 外部密钥引用 |
| `config` | `jsonb NOT NULL DEFAULT '{}'` | 非敏感参数 |
| `active` | `boolean NOT NULL DEFAULT true` | 启用 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (provider,capability,model_id)`

## prompt_templates — 提示词逻辑模板
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `code` | `text NOT NULL UNIQUE` | PT编号 |
| `name` | `text NOT NULL` | 模板名称 |
| `layer` | `text NOT NULL` | 分层类别 |
| `creator_id` | `uuid REFERENCES creators(id)` | 可选博主范围 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## prompt_versions — 提示词版本和变量/Schema冻结
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `template_id` | `uuid NOT NULL REFERENCES prompt_templates(id)` | 所属模板 |
| `revision` | `integer NOT NULL CHECK (revision>0)` | 版本号 |
| `body` | `text NOT NULL` | 模板文本 |
| `variables` | `jsonb NOT NULL DEFAULT '{}'` | 变量定义 |
| `output_schema` | `jsonb NOT NULL DEFAULT '{}'` | 输出Schema快照 |
| `state` | `text NOT NULL CHECK (state IN ('draft','published','retired','discarded'))` | 生命周期 |
| `published_at` | `timestamptz` | 发布时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (template_id,revision)`

## glossary_versions — 财经词库快照
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `creator_id` | `uuid REFERENCES creators(id)` | 空为全局 |
| `revision` | `integer NOT NULL CHECK (revision>0)` | 版本号 |
| `entries` | `jsonb NOT NULL` | 词条及来源 |
| `checksum` | `text NOT NULL` | 规范快照哈希 |
| `state` | `text NOT NULL DEFAULT 'draft'` | draft/published/retired/discarded |
| `base_version_id` | `uuid REFERENCES glossary_versions(id)` | 草稿建立时的已发布版本 |
| `published_at` | `timestamptz` | 确认发布时间；迁移旧版无记录保持空 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE NULLS NOT DISTINCT (creator_id,revision)`
- 每作用域至多一个 published 版本（包含全局空作用域）

## tasks — 业务任务，不等于队列框架内部表
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `kind` | `text NOT NULL` | 处理阶段 |
| `content_id` | `uuid REFERENCES contents(id)` | 所属作品 |
| `state` | `text NOT NULL CHECK (state IN ('PENDING','QUEUED','RUNNING','WAITING_DEPENDENCY','WAITING_BUDGET','WAITING_AUTH','RETRY_WAITING','PARTIAL_SUCCESS','FAILED','CANCELLED','SUCCESS'))` | 业务状态 |
| `idempotency_key` | `text NOT NULL UNIQUE` | 一次逻辑执行键 |
| `input_manifest` | `jsonb NOT NULL DEFAULT '{}'` | 冻结输入版本及运行配置 |
| `priority` | `integer NOT NULL DEFAULT 0` | 任务优先级 |
| `available_at` | `timestamptz NOT NULL DEFAULT now()` | 最早运行时间 |
| `updated_at` | `timestamptz NOT NULL DEFAULT now()` | 最后变更时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |
| `dispatch_generation` | `bigint NOT NULL DEFAULT 0 CHECK >=0` | 当前投递代次 |
| `control` | `text NOT NULL DEFAULT 'none'` | 暂停/取消控制标记 |
| `control_reason` | `text` | 控制原因 |
| `progress` | `numeric(7,6) CHECK BETWEEN 0 AND 1` | 进度报告 |
| `revision` | `bigint NOT NULL DEFAULT 0` | 业务结果修订号 |
| `rerun_of_task_id` | `uuid REFERENCES tasks(id)` | 显式重跑来源 |
| `result_manifest` | `jsonb NOT NULL DEFAULT '{}'` | 正式结果清单 |
| `workflow_key` / `workflow_version` | `text` | 工作流定义及版本 |
| `deadline_at` | `timestamptz` | 截止/checkpoint时间 |
| `workflow_run_id` | `uuid REFERENCES workflow_runs(id)` | 持久工作流实例 |

## task_attempts — 执行尝试，不覆盖历史
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `task_id` | `uuid NOT NULL REFERENCES tasks(id)` | 业务任务 |
| `attempt_no` | `integer NOT NULL CHECK (attempt_no>0)` | 尝试编号 |
| `worker_id` | `text` | 执行者 |
| `fence` | `bigint NOT NULL CHECK (fence>0)` | 执行代次 |
| `state` | `text NOT NULL CHECK (state IN ('RUNNING','SUCCEEDED','FAILED','LOST','CANCELLED','ABORTED'))` | 执行状态 |
| `started_at` | `timestamptz` | 开始时间 |
| `heartbeat_at` | `timestamptz` | 执行心跳 |
| `ended_at` | `timestamptz` | 结束时间 |
| `error` | `jsonb` | 脱敏错误 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |
| `lease_expires_at` | `timestamptz` | 当前业务租约到期 |
| `dispatch_generation` | `bigint NOT NULL DEFAULT 0` | 消费的投递代次 |

表级约束：
- `UNIQUE (task_id,attempt_no)`
- `UNIQUE (task_id,fence)`
- `FOREIGN KEY (task_id,dispatch_generation) REFERENCES task_dispatch_generations`
- `CHECK (state<>'RUNNING' OR (heartbeat_at IS NOT NULL AND lease_expires_at IS NOT NULL))`
- 部分唯一索引：每个 Task 最多一个 `RUNNING` Attempt

## task_dependencies — 任务DAG边
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `task_id` | `uuid NOT NULL REFERENCES tasks(id)` | 下游任务 |
| `depends_on_id` | `uuid NOT NULL REFERENCES tasks(id)` | 上游任务 |
| `join_policy` | `text NOT NULL DEFAULT 'success' CHECK IN ('success','terminal_available','finally')` | 依赖释放语义 |

表级约束：
- `PRIMARY KEY (task_id,depends_on_id)`
- `CHECK (task_id<>depends_on_id)`

## media_holds — 任务/导出对媒体的保护
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `artifact_id` | `uuid NOT NULL REFERENCES media_artifacts(id)` | 被保护产物 |
| `task_id` | `uuid REFERENCES tasks(id)` | 依赖任务 |
| `reason` | `text NOT NULL` | 转写、导出等原因 |
| `released_at` | `timestamptz` | 解除保护时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## agent_runs — 冻结的模型执行记录
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `task_attempt_id` | `uuid REFERENCES task_attempts(id)` | 任务尝试 |
| `provider_config_id` | `uuid REFERENCES provider_configs(id)` | 配置来源 |
| `agent_kind` | `text NOT NULL` | Agent角色 |
| `model_snapshot` | `jsonb NOT NULL` | 模型ID、参数及供应商版本 |
| `compiled_prompt` | `text` | 已脱敏编译文本 |
| `input_manifest` | `jsonb NOT NULL` | 输入版本/工具上下文 |
| `state` | `text NOT NULL` | 运行状态 |
| `finished_at` | `timestamptz` | 完成时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## agent_prompt_versions — 一次模型运行实际使用的提示词版本
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `agent_run_id` | `uuid NOT NULL REFERENCES agent_runs(id)` | 运行 |
| `prompt_version_id` | `uuid NOT NULL REFERENCES prompt_versions(id)` | 版本 |
| `position` | `integer NOT NULL CHECK (position>=0)` | 编译次序 |

表级约束：
- `PRIMARY KEY (agent_run_id,position)`

## tool_calls — 受控工具调用日志
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `agent_run_id` | `uuid NOT NULL REFERENCES agent_runs(id)` | 运行 |
| `call_no` | `integer NOT NULL CHECK (call_no>0)` | 调用序号 |
| `tool_name` | `text NOT NULL` | 工具名 |
| `tool_version` | `text NOT NULL` | 工具契约版本 |
| `arguments` | `jsonb NOT NULL` | 脱敏参数 |
| `result` | `jsonb` | 脱敏结构化结果 |
| `state` | `text NOT NULL` | 运行状态 |
| `finished_at` | `timestamptz` | 完成时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (agent_run_id,call_no)`

## documents — 可版本化文字资产/分析对象的稳定身份
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `content_id` | `uuid REFERENCES contents(id)` | 所属原始作品；跨内容报告可空 |
| `kind` | `text NOT NULL CHECK (kind IN ('raw_asr','platform_caption','raw_ocr','article','transcript','timeline','intelligence','claim','verification','view','prediction','prediction_result','event','report','answer','note'))` | 资产类型 |
| `state` | `text NOT NULL DEFAULT 'active'` | 有效或归档 |
| `current_version_id` | `uuid` | 当前已发布版本，后置FK |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (id,kind)`

## document_versions — 不可变文字及结构化输出版本
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `document_id` | `uuid NOT NULL REFERENCES documents(id)` | 稳定资产 |
| `revision` | `integer NOT NULL CHECK (revision>0)` | 版本号 |
| `parent_version_id` | `uuid` | 上一版本或修订基线 |
| `origin` | `text NOT NULL CHECK (origin IN ('source','ai','human','system'))` | 来源 |
| `body` | `text NOT NULL DEFAULT ''` | 完整文本或Markdown |
| `payload` | `jsonb NOT NULL DEFAULT '{}'` | 任务Schema结构化数据 |
| `schema_version` | `text NOT NULL` | Schema版本 |
| `input_hash` | `text NOT NULL` | 规范输入及配置指纹 |
| `agent_run_id` | `uuid REFERENCES agent_runs(id)` | 模型执行来源 |
| `change_reason` | `text` | 人工修订或重跑原因 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (document_id,revision)`
- `UNIQUE (id,document_id)`
- `FOREIGN KEY (parent_version_id,document_id) REFERENCES document_versions(id,document_id)`

## version_inputs — 产物版本依赖图（冻结版本）
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid NOT NULL REFERENCES document_versions(id)` | 输出版本 |
| `input_version_id` | `uuid NOT NULL REFERENCES document_versions(id)` | 输入版本 |
| `role` | `text NOT NULL` | 依赖用途 |

表级约束：
- `PRIMARY KEY (version_id,input_version_id,role)`
- `CHECK (version_id<>input_version_id)`

## source_anchors — 永久原文位置；与当前作品归并状态解耦
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `source_version_id` | `uuid NOT NULL REFERENCES document_versions(id)` | 原文版本 |
| `publication_version_id` | `uuid REFERENCES publication_versions(id)` | 具体发布快照 |
| `artifact_id` | `uuid REFERENCES media_artifacts(id)` | 媒体记录，可已清理 |
| `media_segment_id` | `uuid REFERENCES media_segments(id)` | 具体分片 |
| `part_no` | `integer CHECK (part_no>0)` | 分P/图片编号 |
| `start_ms` | `bigint CHECK (start_ms>=0)` | 源时间起点 |
| `end_ms` | `bigint` | 源时间终点 |
| `paragraph_key` | `text` | 段落/章节定位 |
| `char_start` | `integer CHECK (char_start>=0)` | Unicode字符起点 |
| `char_end` | `integer` | Unicode字符终点 |
| `precision` | `text NOT NULL` | segment/word/paragraph/image等 |
| `quote_text` | `text NOT NULL` | 冻结引用文字 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `CHECK (end_ms IS NULL OR (start_ms IS NOT NULL AND end_ms>start_ms))`
- `CHECK (char_end IS NULL OR (char_start IS NOT NULL AND char_end>char_start))`

## version_citations — 报告/情报等输出引用原文位置
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid NOT NULL REFERENCES document_versions(id)` | 输出版本 |
| `anchor_id` | `uuid NOT NULL REFERENCES source_anchors(id)` | 原文引用 |
| `position` | `integer NOT NULL CHECK (position>=0)` | 显示顺序 |

表级约束：
- `PRIMARY KEY (version_id,position)`

## transcript_segments — 转写分片对应原始稿和校对稿
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `content_id` | `uuid NOT NULL REFERENCES contents(id)` | 作品 |
| `artifact_id` | `uuid REFERENCES media_artifacts(id)` | 实际音频分片 |
| `raw_document_id` | `uuid NOT NULL UNIQUE REFERENCES documents(id)` | 原始ASR或平台字幕 |
| `corrected_document_id` | `uuid UNIQUE REFERENCES documents(id)` | 校对稿 |
| `part_no` | `integer NOT NULL DEFAULT 1 CHECK (part_no>0)` | 分P |
| `sequence_no` | `bigint NOT NULL CHECK (sequence_no>=0)` | 作品分P内序号 |
| `start_ms` | `bigint NOT NULL CHECK (start_ms>=0)` | 真实时间起点 |
| `end_ms` | `bigint NOT NULL CHECK (end_ms>start_ms)` | 真实时间终点 |
| `precision` | `text NOT NULL` | 时间戳精度 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (content_id,part_no,sequence_no)`

## timeline_entries — 主题时间轴投影，每一版本独立
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `timeline_version_id` | `uuid NOT NULL REFERENCES document_versions(id)` | 完整时间轴版本 |
| `entry_key` | `uuid NOT NULL` | 跨修订主题稳定键 |
| `position` | `integer NOT NULL CHECK (position>=0)` | 排序 |
| `part_no` | `integer` | 分P |
| `start_ms` | `bigint CHECK (start_ms>=0)` | 开始时间 |
| `end_ms` | `bigint` | 结束时间 |
| `anchor_id` | `uuid REFERENCES source_anchors(id)` | 来源定位 |
| `heading` | `text NOT NULL` | 主题 |
| `summary` | `text NOT NULL` | 摘要 |
| `state` | `text NOT NULL` | 开放、关闭、缺失等 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (timeline_version_id,entry_key)`
- `UNIQUE (timeline_version_id,position)`
- `CHECK (end_ms IS NULL OR (start_ms IS NOT NULL AND end_ms>start_ms))`

## financial_entities — 证券/指数/机构/政策等实体
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `kind` | `text NOT NULL` | 实体类别 |
| `namespace` | `text NOT NULL` | 市场/交易所/实体命名空间 |
| `external_key` | `text NOT NULL` | 稳定代码或内部实体键 |
| `name` | `text NOT NULL` | 标准名称 |
| `metadata` | `jsonb NOT NULL DEFAULT '{}'` | 来源及扩展字段 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (kind,namespace,external_key)`

## entity_aliases — 历史简称及别名
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `entity_id` | `uuid NOT NULL REFERENCES financial_entities(id)` | 标准实体 |
| `alias` | `text NOT NULL` | 名称/别名 |
| `valid_from` | `date` | 有效开始 |
| `valid_until` | `date` | 有效结束 |
| `source` | `text` | 来源 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## version_entities — 版本与实体关联
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid NOT NULL REFERENCES document_versions(id)` | 版本 |
| `entity_id` | `uuid NOT NULL REFERENCES financial_entities(id)` | 实体 |
| `role` | `text NOT NULL` | 关联语义 |

表级约束：
- `PRIMARY KEY (version_id,entity_id,role)`

## financial_events — 财经事件版本投影
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid PRIMARY KEY REFERENCES document_versions(id)` | 事件版本 |
| `event_at` | `timestamptz` | 发生时间 |
| `category` | `text NOT NULL` | 分类 |
| `canonical_key` | `text` | 候选归并键，非唯一事实标识 |

## intelligence_items — 情报版本投影
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid PRIMARY KEY REFERENCES document_versions(id)` | 情报版本 |
| `creator_id` | `uuid NOT NULL REFERENCES creators(id)` | 博主 |
| `category` | `text NOT NULL` | 分类 |
| `importance` | `text NOT NULL CHECK (importance IN ('S','A','B','C','D'))` | 重要等级 |
| `mentioned_at` | `timestamptz` | 原始表达时间 |

## event_members — 事件版本与博主情报版本的多对多关系
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `event_version_id` | `uuid NOT NULL REFERENCES financial_events(version_id)` | 事件版本 |
| `intelligence_version_id` | `uuid NOT NULL REFERENCES intelligence_items(version_id)` | 独立情报版本 |

表级约束：
- `PRIMARY KEY (event_version_id,intelligence_version_id)`

## claims — 最小事实陈述版本
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid PRIMARY KEY REFERENCES document_versions(id)` | 事实版本 |
| `intelligence_version_id` | `uuid REFERENCES intelligence_items(version_id)` | 情报来源 |
| `claim_type` | `text NOT NULL` | 事实/观点/传闻等 |
| `mentioned_at` | `timestamptz` | 表达时间 |
| `event_at` | `timestamptz` | 事件时间 |
| `data_as_of` | `timestamptz` | 数据截止 |
| `quantity` | `numeric(38,12)` | 标准化数值 |
| `unit` | `text` | 单位 |
| `scope` | `jsonb NOT NULL DEFAULT '{}'` | 统计口径 |

## evidence — 外部证据快照，不覆盖旧查询
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `tool_call_id` | `uuid REFERENCES tool_calls(id)` | 工具调用 |
| `provider` | `text NOT NULL` | 数据源 |
| `source_url` | `text` | 公开原链接 |
| `title` | `text NOT NULL` | 证据名称 |
| `published_at` | `timestamptz` | 原始发布时间 |
| `data_as_of` | `timestamptz` | 数据时点 |
| `retrieved_at` | `timestamptz NOT NULL` | 查询时间 |
| `excerpt` | `text` | 引用片段 |
| `payload` | `jsonb NOT NULL DEFAULT '{}'` | 许可范围内的数据及口径 |
| `checksum` | `text NOT NULL` | 内容哈希 |
| `source_level` | `smallint CHECK (source_level BETWEEN 1 AND 5)` | 来源级别 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## verifications — 核验版本、事实与时间模式
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid PRIMARY KEY REFERENCES document_versions(id)` | 核验结论版本 |
| `claim_version_id` | `uuid NOT NULL REFERENCES claims(version_id)` | 被核验事实版本 |
| `verdict` | `text NOT NULL` | 证实/不符/证据不足等 |
| `mode` | `text NOT NULL CHECK (mode IN ('as_of','retrospective'))` | 当时可知或事后验证 |
| `knowledge_cutoff` | `timestamptz` | 当时信息边界 |
| `verified_at` | `timestamptz NOT NULL` | 核验时间 |

## verification_evidence — 核验与证据关系
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `verification_version_id` | `uuid NOT NULL REFERENCES verifications(version_id)` | 核验结论 |
| `evidence_id` | `uuid NOT NULL REFERENCES evidence(id)` | 证据 |
| `role` | `text NOT NULL` | 支持、反证、背景 |

表级约束：
- `PRIMARY KEY (verification_version_id,evidence_id,role)`

## creator_views — 博主观点版本投影
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid PRIMARY KEY REFERENCES document_versions(id)` | 观点版本 |
| `creator_id` | `uuid NOT NULL REFERENCES creators(id)` | 真实博主 |
| `entity_id` | `uuid REFERENCES financial_entities(id)` | 观点对象 |
| `mentioned_at` | `timestamptz` | 原始表达时间 |
| `direction` | `text NOT NULL CHECK (direction IN ('bullish','bearish','neutral','unclear'))` | 观点方向 |

## predictions — 明确预测及可验证规则版本
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid PRIMARY KEY REFERENCES document_versions(id)` | 预测版本 |
| `view_version_id` | `uuid NOT NULL REFERENCES creator_views(version_id)` | 观点来源 |
| `target_value` | `numeric(38,12)` | 明确目标 |
| `unit` | `text` | 目标单位 |
| `window_start` | `timestamptz` | 验证窗口起点 |
| `window_end` | `timestamptz` | 验证窗口终点 |
| `conditions` | `jsonb NOT NULL DEFAULT '{}'` | 成立和失效条件 |
| `rule` | `jsonb` | 可执行且经确认的验证规则 |
| `verifiable` | `boolean NOT NULL DEFAULT false` | 是否可验证 |

表级约束：
- `CHECK (window_end IS NULL OR window_start IS NULL OR window_end>=window_start)`

## prediction_results — 到期验证结果版本
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `version_id` | `uuid PRIMARY KEY REFERENCES document_versions(id)` | 结果版本 |
| `prediction_version_id` | `uuid NOT NULL REFERENCES predictions(version_id)` | 被验证预测版本 |
| `outcome` | `text NOT NULL` | 成立/不符/条件未满足/不可验证等 |
| `verified_at` | `timestamptz NOT NULL` | 验证时间 |
| `actual_value` | `numeric(38,12)` | 实际值 |
| `calculation` | `jsonb NOT NULL DEFAULT '{}'` | 计算口径及程序版本 |

## prediction_evidence — 预测验证证据
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `result_version_id` | `uuid NOT NULL REFERENCES prediction_results(version_id)` | 验证结果 |
| `evidence_id` | `uuid NOT NULL REFERENCES evidence(id)` | 原始数据 |

表级约束：
- `PRIMARY KEY (result_version_id,evidence_id)`

## conversations — AI研究会话
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `title` | `text NOT NULL` | 会话标题 |
| `archived_at` | `timestamptz` | 归档时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## messages — 用户消息及助手答案身份
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `conversation_id` | `uuid NOT NULL REFERENCES conversations(id)` | 会话 |
| `position` | `bigint NOT NULL CHECK (position>=0)` | 消息顺序 |
| `role` | `text NOT NULL CHECK (role IN ('user','assistant'))` | 角色 |
| `mode` | `text NOT NULL CHECK (mode IN ('knowledge','web','deep'))` | 本轮模式 |
| `body` | `text` | 用户原文 |
| `answer_document_id` | `uuid REFERENCES documents(id)` | 助手答案版本对象 |
| `scope` | `jsonb NOT NULL DEFAULT '{}'` | 检索范围 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (conversation_id,position)`

## research_runs — 研究运行及取消/恢复状态
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `message_id` | `uuid NOT NULL REFERENCES messages(id)` | 触发消息 |
| `task_id` | `uuid NOT NULL UNIQUE REFERENCES tasks(id)` | 执行任务 |
| `plan` | `jsonb NOT NULL DEFAULT '{}'` | 外显研究计划 |
| `state` | `text NOT NULL` | 研究状态 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## reports — 报告身份及统计边界
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `document_id` | `uuid NOT NULL UNIQUE REFERENCES documents(id)` | 报告版本对象 |
| `kind` | `text NOT NULL` | 直播/单篇/日报/周报/专题 |
| `content_id` | `uuid REFERENCES contents(id)` | 单内容报告对象 |
| `period_start` | `timestamptz` | 统计起点（含） |
| `period_end` | `timestamptz` | 统计终点（不含） |
| `timezone` | `text NOT NULL DEFAULT 'Asia/Shanghai'` | 业务时区 |
| `report_key` | `text NOT NULL UNIQUE` | 报告逻辑唯一键 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `CHECK (period_end IS NULL OR period_start IS NULL OR period_end>period_start)`

## search_chunks — 可重建的中文分词及检索块
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `version_id` | `uuid NOT NULL REFERENCES document_versions(id)` | 被索引版本 |
| `anchor_id` | `uuid REFERENCES source_anchors(id)` | 原文位置 |
| `chunk_no` | `integer NOT NULL CHECK (chunk_no>=0)` | 块顺序 |
| `body` | `text NOT NULL` | 检索文字 |
| `segmented_text` | `text NOT NULL` | 财经词库预分词 |
| `search_vector` | `tsvector GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, segmented_text)) STORED` | 全文检索向量 |
| `index_revision` | `text NOT NULL` | 切块和分词配置版本 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (version_id,index_revision,chunk_no)`

## embedding_models — 模型及向量规格；未锁定POC候选
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `model_key` | `text NOT NULL UNIQUE` | 模型+版本+预处理唯一键 |
| `dimensions` | `integer NOT NULL CHECK (dimensions>0)` | 向量维数 |
| `config` | `jsonb NOT NULL DEFAULT '{}'` | 归一化及推理设置 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (id,dimensions)`

## chunk_embeddings — 按模型隔离向量；初始精确搜索
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `chunk_id` | `uuid NOT NULL REFERENCES search_chunks(id)` | 检索块 |
| `model_id` | `uuid NOT NULL` | 模型版本 |
| `dimensions` | `integer NOT NULL` | 声明维数 |
| `embedding` | `vector NOT NULL` | 向量 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 向量生成时间 |

表级约束：
- `PRIMARY KEY (chunk_id,model_id)`
- `FOREIGN KEY (model_id,dimensions) REFERENCES embedding_models(id,dimensions)`
- `CHECK (vector_dims(embedding)=dimensions)`

## budget_periods — 按币种和北京时间窗口的额度
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `kind` | `text NOT NULL CHECK (kind IN ('day','month'))` | 日/月 |
| `period_start` | `timestamptz NOT NULL` | 窗口起点 |
| `period_end` | `timestamptz NOT NULL` | 窗口终点 |
| `currency` | `char(3) NOT NULL` | 预算币种 |
| `limit_amount` | `numeric(24,8) NOT NULL CHECK (limit_amount>=0)` | 预算 |
| `reserved_amount` | `numeric(24,8) NOT NULL DEFAULT 0 CHECK (reserved_amount>=0)` | 未结算预留 |
| `spent_amount` | `numeric(24,8) NOT NULL DEFAULT 0 CHECK (spent_amount>=0)` | 已结算金额 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (kind,period_start,currency)`
- `CHECK (period_end>period_start)`

## usage_reservations — 每次付费请求预算预留及未知结果保护
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `agent_run_id` | `uuid REFERENCES agent_runs(id)` | AI运行 |
| `tool_call_id` | `uuid REFERENCES tool_calls(id)` | 工具调用 |
| `request_key` | `text NOT NULL UNIQUE` | 外部请求幂等键 |
| `day_budget_id` | `uuid NOT NULL REFERENCES budget_periods(id)` | 日预算 |
| `month_budget_id` | `uuid NOT NULL REFERENCES budget_periods(id)` | 月预算 |
| `estimated_amount` | `numeric(24,8) NOT NULL CHECK (estimated_amount>=0)` | 估算预留（预算币种） |
| `state` | `text NOT NULL CHECK (state IN ('reserved','submitted','unknown','settled','released'))` | 预算状态 |
| `expires_at` | `timestamptz` | 仅未提交预留可自动释放 |
| `prompt_snapshot` | `jsonb` | 适用的模型请求消息快照，历史记录可空（`m301_0002`） |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `CHECK (day_budget_id<>month_budget_id)`

## usage_ledger — 追加式费用与调账账本
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `reservation_id` | `uuid NOT NULL REFERENCES usage_reservations(id)` | 预算请求 |
| `entry_key` | `text NOT NULL UNIQUE` | 账目幂等键 |
| `provider_request_id` | `text` | 供应商请求ID |
| `provider` | `text NOT NULL` | 供应商 |
| `native_amount` | `numeric(24,8) NOT NULL` | 原币金额，调账可负 |
| `native_currency` | `char(3) NOT NULL` | 原币种 |
| `budget_amount` | `numeric(24,8) NOT NULL` | 预算币种金额 |
| `budget_currency` | `char(3) NOT NULL` | 预算币种 |
| `fx_rate` | `numeric(24,12) NOT NULL CHECK (fx_rate>0)` | 折算汇率 |
| `pricing_snapshot` | `jsonb NOT NULL` | 价格、计量、汇率来源和时间 |
| `usage` | `jsonb NOT NULL` | Token/时长/搜索次数等 |
| `quality` | `text NOT NULL CHECK (quality IN ('estimated','reported','reconciled'))` | 估算或实报 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## schedules — 持久调度配置
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `kind` | `text NOT NULL` | 日报/周报/清理等 |
| `config` | `jsonb NOT NULL` | 调度规则及参数 |
| `timezone` | `text NOT NULL DEFAULT 'Asia/Shanghai'` | 业务时区 |
| `active` | `boolean NOT NULL DEFAULT true` | 启用 |
| `next_run_at` | `timestamptz` | 下次运行 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## schedule_occurrences — 计划触发实例，重启不重复执行
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `schedule_id` | `uuid NOT NULL REFERENCES schedules(id)` | 计划 |
| `scheduled_for` | `timestamptz NOT NULL` | 计划触发时间 |
| `task_id` | `uuid REFERENCES tasks(id)` | 执行任务 |
| `state` | `text NOT NULL` | 触发状态 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

表级约束：
- `UNIQUE (schedule_id,scheduled_for)`

## outbox — 事务性任务投递及重试
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `dedup_key` | `text NOT NULL UNIQUE` | 消息幂等键 |
| `topic` | `text NOT NULL` | 事件/任务类型 |
| `payload` | `jsonb NOT NULL` | 不含秘密的必要ID |
| `available_at` | `timestamptz NOT NULL DEFAULT now()` | 可领取时间 |
| `lease_until` | `timestamptz` | 领取租约 |
| `lease_token` | `uuid` | 投递回执 fencing token |
| `attempts` | `integer NOT NULL DEFAULT 0 CHECK (attempts>=0)` | 尝试次数 |
| `published_at` | `timestamptz` | 投递完成 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## event_cursor — 串行提交的SSE游标计数器
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `singleton` | `boolean PRIMARY KEY DEFAULT true CHECK (singleton)` | 唯一计数器 |
| `last_id` | `bigint NOT NULL DEFAULT 0 CHECK (last_id>=0)` | 已分配事件号 |
| `epoch` | `uuid NOT NULL DEFAULT gen_random_uuid()` | 恢复时旋转的事件纪元 |

## domain_events — SSE持久事件，不与队列ACK混淆
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `event_id` | `bigint PRIMARY KEY` | 事务串行分配的事件ID |
| `topic` | `text NOT NULL` | 事件类型 |
| `object_id` | `uuid` | 业务对象 |
| `payload` | `jsonb NOT NULL` | ID、版本及非敏感摘要 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 记录时间 |

## notifications — 站内通知
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `dedup_key` | `text NOT NULL UNIQUE` | 去重键 |
| `severity` | `text NOT NULL` | 级别 |
| `title` | `text NOT NULL` | 标题 |
| `body` | `text NOT NULL` | 内容 |
| `object_id` | `uuid` | 关联对象 |
| `read_at` | `timestamptz` | 阅读时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

[通知迁移](../../../backend/alembic/versions/m109_0001_notices.py)保留历史记录，新增以下字段。已读与解除独立。

| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `incident_key` | `text` | 非空且未解除时唯一 |
| `reason`、`target` | `text NOT NULL` | 原因与定位目标 |
| `platform` | `text` | 关联平台 |
| `occurrences`、`revision` | `bigint NOT NULL` | 正数，分别为发生次数和修订号 |
| `last_seen_at`、`changed_at` | `timestamptz NOT NULL` | 最近发现及变更时间 |
| `resolved_at`、`resolution` | `timestamptz`、`text` | 解除时间与说明 |

## notification_evidence — 通知证据去重

`notification_id` 引用 `notifications.id`，与 `evidence_digest`（`char(64)`）组成联合主键。

## notice_observations — 业务巡检观察

`key` 为文本主键，`data` 为非空 JSONB 对象，`observed_at` 为非空 timestamptz，按观察时间建索引。

## settings — 系统配置与加密托管记录
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `key` | `text NOT NULL UNIQUE` | 配置键 |
| `value` | `jsonb NOT NULL` | 配置值 |
| `updated_at` | `timestamptz NOT NULL DEFAULT now()` | 最后修改 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## audit_log — 用户与系统关键变更审计
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `actor` | `text NOT NULL` | 用户或系统 |
| `operation` | `text NOT NULL` | 操作名 |
| `object_id` | `uuid` | 关联对象 |
| `changes` | `jsonb NOT NULL DEFAULT '{}'` | 脱敏变更及原因 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## backup_runs — 备份恢复作业及清单
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 内部稳定标识 |
| `kind` | `text NOT NULL CHECK (kind IN ('backup','restore'))` | 作业类型 |
| `state` | `text NOT NULL` | 状态 |
| `manifest` | `jsonb NOT NULL DEFAULT '{}'` | 数据库版本、文件哈希及外部备份位置 |
| `finished_at` | `timestamptz` | 完成时间 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 UTC |

## local_sessions — 本地同源会话摘要
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY DEFAULT gen_random_uuid()` | 会话内部ID |
| `token_key_id` | `text NOT NULL` | HMAC Session key版本 |
| `token_hash` | `bytea NOT NULL UNIQUE` | 高熵 Cookie token的HMAC摘要 |
| `csrf_hash` | `bytea NOT NULL` | 当前CSRF token的SHA-256摘要 |
| `authenticated` | `boolean NOT NULL DEFAULT false` | 是否为已认证会话 |
| `password_authenticated` | `boolean NOT NULL DEFAULT false` | 是否通过Argon2id密码登录 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 |
| `last_seen_at` | `timestamptz NOT NULL` | 最近有效访问 |
| `idle_expires_at` | `timestamptz NOT NULL` | 闲置到期 |
| `absolute_expires_at` | `timestamptz NOT NULL` | 绝对到期 |
| `revoked_at` | `timestamptz` | 注销/轮换撤销时间 |
| `replaced_by_id` | `uuid REFERENCES local_sessions(id)` | 登录轮换后的新会话 |

表级约束：`idle_expires_at <= absolute_expires_at`；原始 Session token、CSRF token 和密码
均不写入数据库。

## login_throttle — 本地登录失败限速
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `scope` | `text PRIMARY KEY CHECK (scope='local')` | 单用户本地作用域 |
| `failure_count` | `integer NOT NULL DEFAULT 0 CHECK >=0` | 当前窗口失败次数 |
| `window_started_at` | `timestamptz` | 失败窗口起点 |
| `blocked_until` | `timestamptz` | 限速截止 |
| `updated_at` | `timestamptz NOT NULL DEFAULT now()` | 最近更新 |

## task_dispatch_generations — 不可变投递代次登记
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `task_id` | `uuid NOT NULL REFERENCES tasks(id)` | 业务任务 |
| `dispatch_generation` | `bigint NOT NULL CHECK >=0` | 曾发生的投递代次 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 登记时间 UTC |

表级约束：`PRIMARY KEY(task_id,dispatch_generation)`。Attempt 的
`(task_id,dispatch_generation)` 必须引用此表，Task 当前代次变化不会破坏历史 Attempt。
Task INSERT/UPDATE 触发器自动登记新代次。

## resource_revisions — API资源级 ETag 修订
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `resource_type` | `text NOT NULL` | 资源类型 |
| `resource_key` | `text NOT NULL` | 稳定资源键 |
| `revision` | `bigint NOT NULL DEFAULT 0 CHECK >=0` | 单调整数版本 |
| `updated_at` | `timestamptz NOT NULL DEFAULT now()` | 最后更新时间 |

表级约束：`PRIMARY KEY(resource_type,resource_key)`。

## api_idempotency — 写接口幂等回执
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `actor_scope` | `text NOT NULL` | 安装内操作者作用域 |
| `operation_id` | `text NOT NULL` | 稳定操作标识 |
| `idempotency_key` | `text NOT NULL` | 客户端幂等键 |
| `request_digest` | `text NOT NULL` | keyed canonical request 摘要 |
| `response_status` | `integer` | 已完成回执状态 |
| `response_body` | `jsonb` | 脱敏回执 |
| `location` | `text` | 可安全返回的资源位置 |
| `expires_at` | `timestamptz NOT NULL` | 回执到期 |
| `created_at` | `timestamptz NOT NULL DEFAULT now()` | 创建时间 |

表级约束：`PRIMARY KEY(actor_scope,operation_id,idempotency_key)`；响应状态和响应体必须同时
为空或同时非空；持有原始请求与秘密的字段被禁止。

## workflow_runs — 持久工作流/动态 fan-out 检查点
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY` | 工作流实例 |
| `workflow_key` / `workflow_version` | `text NOT NULL` | 冻结工作流定义 |
| `scope_key` | `text NOT NULL` | session/content/research/occurrence 作用域 |
| `run_key` | `text NOT NULL UNIQUE` | 幂等运行键 |
| `state` | `text NOT NULL` | 工作流状态 |
| `manifest` | `jsonb NOT NULL DEFAULT '{}'` | 输入、检查点与覆盖信息 |
| `created_at` / `updated_at` | `timestamptz NOT NULL` | UTC 时间 |

`tasks(id,workflow_run_id)` 具有唯一约束，供 Barrier 成员复合外键使用。

## workflow_barriers — 动态 fan-in 屏障
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `id` | `uuid PRIMARY KEY` | 屏障 |
| `workflow_run_id` | `uuid NOT NULL REFERENCES workflow_runs(id)` | 所属运行 |
| `barrier_key` | `text NOT NULL` | 工作流内稳定键 |
| `sealed` | `boolean NOT NULL DEFAULT false` | child 集合已冻结 |
| `deadline_at` | `timestamptz` | checkpoint 截止 |
| `coverage_manifest` | `jsonb NOT NULL DEFAULT '{}'` | 可用/缺失输入清单 |
| `released_at` | `timestamptz` | 下游释放时间 |

表级约束：`UNIQUE(workflow_run_id,barrier_key)`、`UNIQUE(id,workflow_run_id)`；
`released_at IS NULL OR sealed`。旧 `expected_task_ids uuid[]` 已由规范化成员表替代。

## workflow_barrier_members — Barrier 与 Task 的同工作流成员
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `barrier_id` | `uuid NOT NULL` | 屏障 |
| `workflow_run_id` | `uuid NOT NULL` | 共同工作流实例 |
| `task_id` | `uuid NOT NULL` | child Task |
| `role` | `text NOT NULL DEFAULT 'required'` | 成员语义 |
| `position` | `integer NOT NULL CHECK >=0` | 稳定展示/回放顺序 |

表级约束：`PRIMARY KEY(barrier_id,task_id)`、`UNIQUE(barrier_id,position)`；
`(barrier_id,workflow_run_id)` 与 `(task_id,workflow_run_id)` 分别引用 Barrier 和 Task，
数据库拒绝不存在或跨 workflow 的 child。

## runtime_slots — 跨 Worker 共享并发槽
| 字段 | SQL 类型及约束 | 语义 |
|---|---|---|
| `scope_key` | `text NOT NULL` | provider/capability 等限流作用域 |
| `slot_no` | `integer NOT NULL CHECK >=0` | 槽号 |
| `owner_attempt_id` | `uuid REFERENCES task_attempts(id)` | 当前拥有者 |
| `fence` | `bigint NOT NULL DEFAULT 0 CHECK >=0` | 陈旧拥有者拒绝 token |
| `expires_at` | `timestamptz` | 槽租约到期 |

表级约束：`PRIMARY KEY(scope_key,slot_no)`。

## 迁移期完整性触发器

- `publication_versions`、`document_versions`、`source_anchors`、
  `version_citations`、`evidence`、`usage_ledger`、`version_evidence` 拒绝普通
  UPDATE/DELETE，历史只能追加。
- `task_dependencies` 在写入前以递归查询拒绝直接或间接环。
- `media_blobs` 拒绝物理 DELETE，保留 `deleting/deleted` 墓碑；活动 Hold、
  Artifact 和下游 FK 继续阻止逻辑释放错误。
- Task 投递代次触发器只向 `task_dispatch_generations` 追加，不修改历史 Attempt。

## 后置约束及索引（历史参考，不用于正式迁移）
```sql
ALTER TABLE documents ADD CONSTRAINT fk_document_current_version FOREIGN KEY (current_version_id,id) REFERENCES document_versions(id,document_id);
CREATE UNIQUE INDEX uq_active_credential ON platform_credentials(platform) WHERE revoked_at IS NULL;
-- 历史基线索引 uq_creator_live_platform 于 ADR-161 的 m101_0005 迁移移除。
-- ADR-162 将正式库活动场次唯一索引从 creator_id 切换为 account_id。
CREATE UNIQUE INDEX uq_open_live_session ON live_sessions(account_id) WHERE state IN ('ACTIVE','SUSPECT_END','FINALIZING');
CREATE UNIQUE INDEX uq_external_session ON live_sessions(account_id,external_session_key) WHERE external_session_key IS NOT NULL;
CREATE UNIQUE INDEX uq_ready_blob_hash ON media_blobs(sha256) WHERE state='ready';
CREATE UNIQUE INDEX uq_published_prompt ON prompt_versions(template_id) WHERE state='published';
CREATE INDEX ix_contents_feed ON contents(first_published_at DESC,id) WHERE merged_into_id IS NULL AND archived_at IS NULL;
CREATE INDEX ix_contents_creator ON contents(creator_id,first_published_at DESC);
CREATE INDEX ix_publications_content ON publications(content_id,published_at DESC);
CREATE INDEX ix_publications_account ON publications(account_id,published_at DESC);
CREATE INDEX ix_cursor_poll ON monitor_cursors(next_poll_at);
CREATE INDEX ix_media_expiry ON media_artifacts(expires_at) WHERE released_at IS NULL AND NOT pinned;
CREATE INDEX ix_media_blob ON media_artifacts(blob_id) WHERE released_at IS NULL;
CREATE INDEX ix_media_holds ON media_holds(artifact_id) WHERE released_at IS NULL;
CREATE INDEX ix_media_content ON media_artifacts(content_id);
CREATE INDEX ix_fingerprint_value ON fingerprints(algorithm,algorithm_version,value);
CREATE INDEX ix_tasks_ready ON tasks(priority DESC,available_at,id) WHERE state IN ('PENDING','QUEUED','RETRY_WAITING');
CREATE INDEX ix_tasks_content ON tasks(content_id,created_at DESC);
CREATE INDEX ix_tasks_wait ON tasks(state,updated_at);
CREATE INDEX ix_dependency_reverse ON task_dependencies(depends_on_id);
CREATE INDEX ix_documents_content ON documents(content_id,kind);
CREATE INDEX ix_version_inputs_reverse ON version_inputs(input_version_id);
CREATE INDEX ix_anchors_source ON source_anchors(source_version_id);
CREATE INDEX ix_citations_anchor ON version_citations(anchor_id);
CREATE INDEX ix_entity_aliases ON entity_aliases(alias);
CREATE INDEX ix_version_entities_reverse ON version_entities(entity_id,version_id);
CREATE INDEX ix_event_time ON financial_events(event_at DESC);
CREATE INDEX ix_intel_time ON intelligence_items(mentioned_at DESC,creator_id);
CREATE INDEX ix_views_entity_time ON creator_views(entity_id,mentioned_at DESC,creator_id);
CREATE INDEX ix_prediction_due ON predictions(window_end) WHERE verifiable;
CREATE INDEX ix_verification_claim ON verifications(claim_version_id,verified_at DESC);
CREATE INDEX ix_search_fts ON search_chunks USING gin(search_vector);
CREATE INDEX ix_search_trgm ON search_chunks USING gin(body gin_trgm_ops);
CREATE INDEX ix_embedding_model ON chunk_embeddings(model_id);
CREATE INDEX ix_outbox_pending ON outbox(available_at,id) WHERE published_at IS NULL;
CREATE INDEX ix_notifications_unread ON notifications(created_at DESC) WHERE read_at IS NULL;
CREATE INDEX ix_ledger_time ON usage_ledger(created_at,provider);
CREATE INDEX ix_schedule_due ON schedules(next_run_at) WHERE active;
INSERT INTO event_cursor(singleton,last_id) VALUES (true,0);
COMMIT;
```

## 附加关联表
| 表 | 字段及语义 | 约束 |
|---|---|---|
| version_evidence | version_id 输出版本 UUID；evidence_id 外部证据 UUID；position 显示序号 integer | FK；PK(version_id,position)；position≥0 |
| stage_reuse | id UUID；stage 阶段 text；input_signature 输入指纹 text；config_signature 配置指纹 text；version_id 产物版本 UUID；active boolean；created_at timestamptz | 活跃阶段/输入/配置唯一，版本 FK |
| export_runs | id UUID；task_id 任务 UUID；manifest 导出清单 JSONB；relative_path 路径 text；expires_at 到期 timestamptz；state 状态 text；created_at timestamptz | task_id 唯一且 FK；路径、到期允许 NULL |

精确字段定义和默认值见 `schema.sql` 中对应三表及索引。
