-- FinIntel base schema V0.3, PostgreSQL 17: 73-table reviewed baseline.
-- M0-02 production migrations import this immutable baseline in dependency
-- order, then add runtime-extension-v0.6.sql / integrity-v0.6.sql safeguards.
-- Do not execute this file directly in production; use Alembic.
BEGIN;
CREATE EXTENSION IF NOT EXISTS vector;
CREATE EXTENSION IF NOT EXISTS pg_trgm;
CREATE SCHEMA IF NOT EXISTS finintel;
SET LOCAL search_path = finintel, public;

-- 真实博主，跨平台共享身份
CREATE TABLE creators (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    name text NOT NULL,
    active boolean NOT NULL DEFAULT true,
    config jsonb NOT NULL DEFAULT '{}',
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 自有平台授权凭证；不是博主账号
CREATE TABLE platform_credentials (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    platform text NOT NULL CHECK (platform IN ('bilibili','douyin')),
    ciphertext bytea NOT NULL,
    key_id text NOT NULL,
    state text NOT NULL,
    checked_at timestamptz,
    revoked_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 监控目标账号
CREATE TABLE platform_accounts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    creator_id uuid NOT NULL REFERENCES creators(id),
    platform text NOT NULL CHECK (platform IN ('bilibili','douyin')),
    external_uid text NOT NULL,
    room_id text,
    live_enabled boolean NOT NULL DEFAULT false,
    publication_enabled boolean NOT NULL DEFAULT true,
    profile jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (platform,external_uid),
    UNIQUE (creator_id,platform),
    UNIQUE (id,creator_id),
    UNIQUE (id,platform)
);

-- 短时扫码状态，不持久化二维码秘密
CREATE TABLE auth_sessions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    platform text NOT NULL,
    state text NOT NULL,
    expires_at timestamptz NOT NULL,
    credential_id uuid REFERENCES platform_credentials(id),
    error_code text,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 监控锚点及上次成功状态
CREATE TABLE monitor_cursors (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    account_id uuid NOT NULL REFERENCES platform_accounts(id),
    kind text NOT NULL CHECK (kind IN ('live','publication')),
    cursor_data jsonb NOT NULL DEFAULT '{}',
    last_success_at timestamptz,
    next_poll_at timestamptz,
    state text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (account_id,kind)
);

-- 逻辑作品，归并保留旧ID
CREATE TABLE contents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    creator_id uuid NOT NULL REFERENCES creators(id),
    kind text NOT NULL CHECK (kind IN ('live','video','image_text','article','text','repost')),
    title text NOT NULL,
    first_published_at timestamptz,
    origin_at timestamptz,
    capture_completed_at timestamptz,
    state text NOT NULL,
    merged_into_id uuid,
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (id,creator_id),
    FOREIGN KEY (merged_into_id,creator_id) REFERENCES contents(id,creator_id),
    CHECK (merged_into_id IS NULL OR merged_into_id <> id)
);

-- 独立平台发布记录；归属可逆变更
CREATE TABLE publications (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    creator_id uuid NOT NULL,
    content_id uuid NOT NULL,
    account_id uuid NOT NULL,
    platform text NOT NULL,
    external_id text NOT NULL,
    canonical_url text NOT NULL,
    published_at timestamptz,
    first_seen_at timestamptz NOT NULL DEFAULT now(),
    availability text NOT NULL DEFAULT 'available',
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (platform,external_id),
    FOREIGN KEY (account_id,creator_id) REFERENCES platform_accounts(id,creator_id),
    FOREIGN KEY (account_id,platform) REFERENCES platform_accounts(id,platform),
    FOREIGN KEY (content_id,creator_id) REFERENCES contents(id,creator_id)
);

-- 平台原文/文案/元数据快照，追加写
CREATE TABLE publication_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    publication_id uuid NOT NULL REFERENCES publications(id),
    revision integer NOT NULL CHECK (revision>0),
    title text NOT NULL,
    body_text text,
    source_hash text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}',
    observed_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (publication_id,revision),
    UNIQUE (id,publication_id)
);

-- 独立作品之间的剪辑/改编/相关关系
CREATE TABLE content_relations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_id uuid NOT NULL REFERENCES contents(id),
    target_id uuid NOT NULL REFERENCES contents(id),
    relation_type text NOT NULL,
    mapping jsonb NOT NULL DEFAULT '{}',
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now() ,
    CHECK (source_id<>target_id),
    UNIQUE (source_id,target_id,relation_type)
);

-- 跨平台匹配候选及审核
CREATE TABLE dedup_reviews (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    left_id uuid NOT NULL REFERENCES contents(id),
    right_id uuid NOT NULL REFERENCES contents(id),
    algorithm_version text NOT NULL,
    signals jsonb NOT NULL,
    state text NOT NULL,
    resolved_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now() ,
    CHECK (left_id<right_id),
    UNIQUE (left_id,right_id,algorithm_version)
);

-- 归并/拆分审计及逆向映射
CREATE TABLE merge_operations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    review_id uuid REFERENCES dedup_reviews(id),
    source_id uuid NOT NULL REFERENCES contents(id),
    target_id uuid NOT NULL REFERENCES contents(id),
    operation text NOT NULL CHECK (operation IN ('merge','split')),
    reverse_of uuid REFERENCES merge_operations(id),
    before_after jsonb NOT NULL,
    actor text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    CHECK (source_id<>target_id)
);

-- 一次真实直播，独立于直播间
CREATE TABLE live_sessions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    content_id uuid NOT NULL UNIQUE,
    creator_id uuid NOT NULL,
    account_id uuid NOT NULL,
    external_session_key text,
    room_id text NOT NULL,
    platform_state text NOT NULL,
    state text NOT NULL CHECK (state IN ('ACTIVE','SUSPECT_END','FINALIZING','CLOSED','INTERRUPTED')),
    started_at timestamptz,
    detected_at timestamptz NOT NULL,
    ended_at timestamptz,
    clock_origin_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    FOREIGN KEY (content_id,creator_id) REFERENCES contents(id,creator_id),
    FOREIGN KEY (account_id,creator_id) REFERENCES platform_accounts(id,creator_id),
    UNIQUE (id,creator_id)
);

-- 唯一录制权及 fencing
CREATE TABLE recording_leases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    creator_id uuid NOT NULL UNIQUE,
    session_id uuid NOT NULL,
    owner_id text NOT NULL,
    fence bigint NOT NULL CHECK (fence>0),
    expires_at timestamptz NOT NULL,
    heartbeat_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    FOREIGN KEY (session_id,creator_id) REFERENCES live_sessions(id,creator_id)
);

-- 每次FFmpeg运行
CREATE TABLE recording_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id uuid NOT NULL REFERENCES live_sessions(id),
    run_no integer NOT NULL CHECK (run_no>0),
    fence bigint NOT NULL,
    state text NOT NULL,
    started_at timestamptz NOT NULL,
    ended_at timestamptz,
    process_info jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (session_id,run_no)
);

-- 明确记录缺失区间
CREATE TABLE recording_gaps (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    session_id uuid NOT NULL REFERENCES live_sessions(id),
    start_ms bigint NOT NULL CHECK (start_ms>=0),
    end_ms bigint CHECK (end_ms>start_ms),
    reason text NOT NULL,
    precision text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 物理文件记录；保留删除墓碑
CREATE TABLE media_blobs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    sha256 text NOT NULL CHECK (sha256 ~ '^[0-9a-f]{64}$'),
    relative_path text NOT NULL UNIQUE,
    size_bytes bigint NOT NULL CHECK (size_bytes>=0),
    mime_type text NOT NULL,
    state text NOT NULL CHECK (state IN ('ready','deleting','deleted','missing','quarantined')),
    sealed_at timestamptz NOT NULL,
    deleted_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 逻辑媒体引用、保留策略和派生关系
CREATE TABLE media_artifacts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    content_id uuid NOT NULL REFERENCES contents(id),
    publication_version_id uuid REFERENCES publication_versions(id),
    blob_id uuid NOT NULL REFERENCES media_blobs(id),
    parent_id uuid REFERENCES media_artifacts(id),
    kind text NOT NULL,
    part_no integer CHECK (part_no>0),
    duration_ms bigint CHECK (duration_ms>=0),
    retention_class text NOT NULL CHECK (retention_class IN ('seven_days','permanent','temporary')),
    expires_at timestamptz,
    pinned boolean NOT NULL DEFAULT false,
    released_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 录像/ASR音频分片及实际时间映射
CREATE TABLE media_segments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    run_id uuid NOT NULL REFERENCES recording_runs(id),
    artifact_id uuid NOT NULL UNIQUE REFERENCES media_artifacts(id),
    track text NOT NULL CHECK (track IN ('video','audio')),
    sequence_no bigint NOT NULL CHECK (sequence_no>=0),
    start_ms bigint NOT NULL CHECK (start_ms>=0),
    end_ms bigint NOT NULL CHECK (end_ms>start_ms),
    source_pts jsonb NOT NULL DEFAULT '{}',
    precision text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (run_id,track,sequence_no)
);

-- 长期保留的指纹及算法版本
CREATE TABLE fingerprints (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    artifact_id uuid REFERENCES media_artifacts(id),
    publication_version_id uuid REFERENCES publication_versions(id),
    algorithm text NOT NULL,
    algorithm_version text NOT NULL,
    value text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now() ,
    CHECK (artifact_id IS NOT NULL OR publication_version_id IS NOT NULL)
);

-- 供应商/模型配置，不含明文密钥
CREATE TABLE provider_configs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    provider text NOT NULL,
    capability text NOT NULL,
    model_id text NOT NULL,
    secret_ref text,
    config jsonb NOT NULL DEFAULT '{}',
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (provider,capability,model_id)
);

-- 提示词逻辑模板
CREATE TABLE prompt_templates (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    code text NOT NULL UNIQUE,
    name text NOT NULL,
    layer text NOT NULL,
    creator_id uuid REFERENCES creators(id),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 提示词版本和变量/Schema冻结
CREATE TABLE prompt_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    template_id uuid NOT NULL REFERENCES prompt_templates(id),
    revision integer NOT NULL CHECK (revision>0),
    body text NOT NULL,
    variables jsonb NOT NULL DEFAULT '{}',
    output_schema jsonb NOT NULL DEFAULT '{}',
    state text NOT NULL CHECK (state IN ('draft','published','retired')),
    published_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (template_id,revision)
);

-- 财经词库快照
CREATE TABLE glossary_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    creator_id uuid REFERENCES creators(id),
    revision integer NOT NULL CHECK (revision>0),
    entries jsonb NOT NULL,
    checksum text NOT NULL,
    state text NOT NULL DEFAULT 'draft' CHECK (state IN ('draft','published','retired','discarded')),
    base_version_id uuid REFERENCES glossary_versions(id),
    published_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE NULLS NOT DISTINCT (creator_id,revision)
);
CREATE UNIQUE INDEX uq_glossary_published_scope ON glossary_versions (creator_id) NULLS NOT DISTINCT WHERE state = 'published';

-- 业务任务，不等于队列框架内部表
CREATE TABLE tasks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind text NOT NULL,
    content_id uuid REFERENCES contents(id),
    state text NOT NULL CHECK (state IN ('PENDING','QUEUED','RUNNING','WAITING_DEPENDENCY','WAITING_BUDGET','WAITING_AUTH','RETRY_WAITING','PARTIAL_SUCCESS','FAILED','CANCELLED','SUCCESS')),
    idempotency_key text NOT NULL UNIQUE,
    input_manifest jsonb NOT NULL DEFAULT '{}',
    priority integer NOT NULL DEFAULT 0,
    available_at timestamptz NOT NULL DEFAULT now(),
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 执行尝试，不覆盖历史
CREATE TABLE task_attempts (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL REFERENCES tasks(id),
    attempt_no integer NOT NULL CHECK (attempt_no>0),
    worker_id text,
    fence bigint NOT NULL CHECK (fence>0),
    state text NOT NULL,
    started_at timestamptz,
    heartbeat_at timestamptz,
    ended_at timestamptz,
    error jsonb,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (task_id,attempt_no)
);

-- 任务DAG边
CREATE TABLE task_dependencies (
    task_id uuid NOT NULL REFERENCES tasks(id),
    depends_on_id uuid NOT NULL REFERENCES tasks(id) ,
    PRIMARY KEY (task_id,depends_on_id),
    CHECK (task_id<>depends_on_id)
);

-- 任务/导出对媒体的保护
CREATE TABLE media_holds (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    artifact_id uuid NOT NULL REFERENCES media_artifacts(id),
    task_id uuid REFERENCES tasks(id),
    reason text NOT NULL,
    released_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 冻结的模型执行记录
CREATE TABLE agent_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_attempt_id uuid REFERENCES task_attempts(id),
    provider_config_id uuid REFERENCES provider_configs(id),
    agent_kind text NOT NULL,
    model_snapshot jsonb NOT NULL,
    compiled_prompt text,
    input_manifest jsonb NOT NULL,
    state text NOT NULL,
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 一次模型运行实际使用的提示词版本
CREATE TABLE agent_prompt_versions (
    agent_run_id uuid NOT NULL REFERENCES agent_runs(id),
    prompt_version_id uuid NOT NULL REFERENCES prompt_versions(id),
    position integer NOT NULL CHECK (position>=0) ,
    PRIMARY KEY (agent_run_id,position)
);

-- 受控工具调用日志
CREATE TABLE tool_calls (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_run_id uuid NOT NULL REFERENCES agent_runs(id),
    call_no integer NOT NULL CHECK (call_no>0),
    tool_name text NOT NULL,
    tool_version text NOT NULL,
    arguments jsonb NOT NULL,
    result jsonb,
    state text NOT NULL,
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (agent_run_id,call_no)
);

-- 可版本化文字资产/分析对象的稳定身份
CREATE TABLE documents (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    content_id uuid REFERENCES contents(id),
    kind text NOT NULL CHECK (kind IN ('raw_asr','platform_caption','raw_ocr','article','transcript','timeline','intelligence','claim','verification','view','prediction','prediction_result','event','report','answer','note')),
    state text NOT NULL DEFAULT 'active',
    current_version_id uuid,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (id,kind)
);

-- 不可变文字及结构化输出版本
CREATE TABLE document_versions (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid NOT NULL REFERENCES documents(id),
    revision integer NOT NULL CHECK (revision>0),
    parent_version_id uuid,
    origin text NOT NULL CHECK (origin IN ('source','ai','human','system')),
    body text NOT NULL DEFAULT '',
    payload jsonb NOT NULL DEFAULT '{}',
    schema_version text NOT NULL,
    input_hash text NOT NULL,
    agent_run_id uuid REFERENCES agent_runs(id),
    change_reason text,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (document_id,revision),
    UNIQUE (id,document_id),
    FOREIGN KEY (parent_version_id,document_id) REFERENCES document_versions(id,document_id)
);

-- 产物版本依赖图（冻结版本）
CREATE TABLE version_inputs (
    version_id uuid NOT NULL REFERENCES document_versions(id),
    input_version_id uuid NOT NULL REFERENCES document_versions(id),
    role text NOT NULL ,
    PRIMARY KEY (version_id,input_version_id,role),
    CHECK (version_id<>input_version_id)
);

-- 永久原文位置；与当前作品归并状态解耦
CREATE TABLE source_anchors (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    source_version_id uuid NOT NULL REFERENCES document_versions(id),
    publication_version_id uuid REFERENCES publication_versions(id),
    artifact_id uuid REFERENCES media_artifacts(id),
    media_segment_id uuid REFERENCES media_segments(id),
    part_no integer CHECK (part_no>0),
    start_ms bigint CHECK (start_ms>=0),
    end_ms bigint,
    paragraph_key text,
    char_start integer CHECK (char_start>=0),
    char_end integer,
    precision text NOT NULL,
    quote_text text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    CHECK (end_ms IS NULL OR (start_ms IS NOT NULL AND end_ms>start_ms)),
    CHECK (char_end IS NULL OR (char_start IS NOT NULL AND char_end>char_start))
);

-- 报告/情报等输出引用原文位置
CREATE TABLE version_citations (
    version_id uuid NOT NULL REFERENCES document_versions(id),
    anchor_id uuid NOT NULL REFERENCES source_anchors(id),
    position integer NOT NULL CHECK (position>=0) ,
    PRIMARY KEY (version_id,position)
);

-- 转写分片对应原始稿和校对稿
CREATE TABLE transcript_segments (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    content_id uuid NOT NULL REFERENCES contents(id),
    artifact_id uuid REFERENCES media_artifacts(id),
    raw_document_id uuid NOT NULL UNIQUE REFERENCES documents(id),
    corrected_document_id uuid UNIQUE REFERENCES documents(id),
    part_no integer NOT NULL DEFAULT 1 CHECK (part_no>0),
    sequence_no bigint NOT NULL CHECK (sequence_no>=0),
    start_ms bigint NOT NULL CHECK (start_ms>=0),
    end_ms bigint NOT NULL CHECK (end_ms>start_ms),
    precision text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (content_id,part_no,sequence_no)
);

-- 主题时间轴投影，每一版本独立
CREATE TABLE timeline_entries (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    timeline_version_id uuid NOT NULL REFERENCES document_versions(id),
    entry_key uuid NOT NULL,
    position integer NOT NULL CHECK (position>=0),
    part_no integer,
    start_ms bigint CHECK (start_ms>=0),
    end_ms bigint,
    anchor_id uuid REFERENCES source_anchors(id),
    heading text NOT NULL,
    summary text NOT NULL,
    state text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (timeline_version_id,entry_key),
    UNIQUE (timeline_version_id,position),
    CHECK (end_ms IS NULL OR (start_ms IS NOT NULL AND end_ms>start_ms))
);

-- 证券/指数/机构/政策等实体
CREATE TABLE financial_entities (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind text NOT NULL,
    namespace text NOT NULL,
    external_key text NOT NULL,
    name text NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (kind,namespace,external_key)
);

-- 历史简称及别名
CREATE TABLE entity_aliases (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    entity_id uuid NOT NULL REFERENCES financial_entities(id),
    alias text NOT NULL,
    valid_from date,
    valid_until date,
    source text,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 版本与实体关联
CREATE TABLE version_entities (
    version_id uuid NOT NULL REFERENCES document_versions(id),
    entity_id uuid NOT NULL REFERENCES financial_entities(id),
    role text NOT NULL ,
    PRIMARY KEY (version_id,entity_id,role)
);

-- 财经事件版本投影
CREATE TABLE financial_events (
    version_id uuid PRIMARY KEY REFERENCES document_versions(id),
    event_at timestamptz,
    category text NOT NULL,
    canonical_key text
);

-- 情报版本投影
CREATE TABLE intelligence_items (
    version_id uuid PRIMARY KEY REFERENCES document_versions(id),
    creator_id uuid NOT NULL REFERENCES creators(id),
    category text NOT NULL,
    importance text NOT NULL CHECK (importance IN ('S','A','B','C','D')),
    mentioned_at timestamptz
);

-- 事件版本与博主情报版本的多对多关系
CREATE TABLE event_members (
    event_version_id uuid NOT NULL REFERENCES financial_events(version_id),
    intelligence_version_id uuid NOT NULL REFERENCES intelligence_items(version_id) ,
    PRIMARY KEY (event_version_id,intelligence_version_id)
);

-- 最小事实陈述版本
CREATE TABLE claims (
    version_id uuid PRIMARY KEY REFERENCES document_versions(id),
    intelligence_version_id uuid REFERENCES intelligence_items(version_id),
    claim_type text NOT NULL,
    mentioned_at timestamptz,
    event_at timestamptz,
    data_as_of timestamptz,
    quantity numeric(38,12),
    unit text,
    scope jsonb NOT NULL DEFAULT '{}'
);

-- 外部证据快照，不覆盖旧查询
CREATE TABLE evidence (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    tool_call_id uuid REFERENCES tool_calls(id),
    provider text NOT NULL,
    source_url text,
    title text NOT NULL,
    published_at timestamptz,
    data_as_of timestamptz,
    retrieved_at timestamptz NOT NULL,
    excerpt text,
    payload jsonb NOT NULL DEFAULT '{}',
    checksum text NOT NULL,
    source_level smallint CHECK (source_level BETWEEN 1 AND 5),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 核验版本、事实与时间模式
CREATE TABLE verifications (
    version_id uuid PRIMARY KEY REFERENCES document_versions(id),
    claim_version_id uuid NOT NULL REFERENCES claims(version_id),
    verdict text NOT NULL,
    mode text NOT NULL CHECK (mode IN ('as_of','retrospective')),
    knowledge_cutoff timestamptz,
    verified_at timestamptz NOT NULL
);

-- 核验与证据关系
CREATE TABLE verification_evidence (
    verification_version_id uuid NOT NULL REFERENCES verifications(version_id),
    evidence_id uuid NOT NULL REFERENCES evidence(id),
    role text NOT NULL ,
    PRIMARY KEY (verification_version_id,evidence_id,role)
);

-- 博主观点版本投影
CREATE TABLE creator_views (
    version_id uuid PRIMARY KEY REFERENCES document_versions(id),
    creator_id uuid NOT NULL REFERENCES creators(id),
    entity_id uuid REFERENCES financial_entities(id),
    mentioned_at timestamptz,
    direction text NOT NULL CHECK (direction IN ('bullish','bearish','neutral','unclear'))
);

-- 明确预测及可验证规则版本
CREATE TABLE predictions (
    version_id uuid PRIMARY KEY REFERENCES document_versions(id),
    view_version_id uuid NOT NULL REFERENCES creator_views(version_id),
    target_value numeric(38,12),
    unit text,
    window_start timestamptz,
    window_end timestamptz,
    conditions jsonb NOT NULL DEFAULT '{}',
    rule jsonb,
    verifiable boolean NOT NULL DEFAULT false ,
    CHECK (window_end IS NULL OR window_start IS NULL OR window_end>=window_start)
);

-- 到期验证结果版本
CREATE TABLE prediction_results (
    version_id uuid PRIMARY KEY REFERENCES document_versions(id),
    prediction_version_id uuid NOT NULL REFERENCES predictions(version_id),
    outcome text NOT NULL,
    verified_at timestamptz NOT NULL,
    actual_value numeric(38,12),
    calculation jsonb NOT NULL DEFAULT '{}'
);

-- 预测验证证据
CREATE TABLE prediction_evidence (
    result_version_id uuid NOT NULL REFERENCES prediction_results(version_id),
    evidence_id uuid NOT NULL REFERENCES evidence(id) ,
    PRIMARY KEY (result_version_id,evidence_id)
);

-- AI研究会话
CREATE TABLE conversations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    title text NOT NULL,
    archived_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 用户消息及助手答案身份
CREATE TABLE messages (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id uuid NOT NULL REFERENCES conversations(id),
    position bigint NOT NULL CHECK (position>=0),
    role text NOT NULL CHECK (role IN ('user','assistant')),
    mode text NOT NULL CHECK (mode IN ('knowledge','web','deep')),
    body text,
    answer_document_id uuid REFERENCES documents(id),
    scope jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (conversation_id,position)
);

-- 研究运行及取消/恢复状态
CREATE TABLE research_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id uuid NOT NULL REFERENCES messages(id),
    task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
    plan jsonb NOT NULL DEFAULT '{}',
    state text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 报告身份及统计边界
CREATE TABLE reports (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    document_id uuid NOT NULL UNIQUE REFERENCES documents(id),
    kind text NOT NULL,
    content_id uuid REFERENCES contents(id),
    period_start timestamptz,
    period_end timestamptz,
    timezone text NOT NULL DEFAULT 'Asia/Shanghai',
    report_key text NOT NULL UNIQUE,
    created_at timestamptz NOT NULL DEFAULT now() ,
    CHECK (period_end IS NULL OR period_start IS NULL OR period_end>period_start)
);

-- 可重建的中文分词及检索块
CREATE TABLE search_chunks (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    version_id uuid NOT NULL REFERENCES document_versions(id),
    anchor_id uuid REFERENCES source_anchors(id),
    chunk_no integer NOT NULL CHECK (chunk_no>=0),
    body text NOT NULL,
    segmented_text text NOT NULL,
    search_vector tsvector GENERATED ALWAYS AS (to_tsvector('simple'::regconfig, segmented_text)) STORED,
    index_revision text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (version_id,index_revision,chunk_no)
);

-- 模型及向量规格；未锁定POC候选
CREATE TABLE embedding_models (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    model_key text NOT NULL UNIQUE,
    dimensions integer NOT NULL CHECK (dimensions>0),
    config jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (id,dimensions)
);

-- 按模型隔离向量；初始精确搜索
CREATE TABLE chunk_embeddings (
    chunk_id uuid NOT NULL REFERENCES search_chunks(id),
    model_id uuid NOT NULL,
    dimensions integer NOT NULL,
    embedding vector NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    PRIMARY KEY (chunk_id,model_id),
    FOREIGN KEY (model_id,dimensions) REFERENCES embedding_models(id,dimensions),
    CHECK (vector_dims(embedding)=dimensions)
);

-- 按币种和北京时间窗口的额度
CREATE TABLE budget_periods (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind text NOT NULL CHECK (kind IN ('day','month')),
    period_start timestamptz NOT NULL,
    period_end timestamptz NOT NULL,
    currency char(3) NOT NULL,
    limit_amount numeric(24,8) NOT NULL CHECK (limit_amount>=0),
    reserved_amount numeric(24,8) NOT NULL DEFAULT 0 CHECK (reserved_amount>=0),
    spent_amount numeric(24,8) NOT NULL DEFAULT 0 CHECK (spent_amount>=0),
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (kind,period_start,currency),
    CHECK (period_end>period_start)
);

-- 每次付费请求预算预留及未知结果保护
CREATE TABLE usage_reservations (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    agent_run_id uuid REFERENCES agent_runs(id),
    tool_call_id uuid REFERENCES tool_calls(id),
    request_key text NOT NULL UNIQUE,
    day_budget_id uuid NOT NULL REFERENCES budget_periods(id),
    month_budget_id uuid NOT NULL REFERENCES budget_periods(id),
    estimated_amount numeric(24,8) NOT NULL CHECK (estimated_amount>=0),
    state text NOT NULL CHECK (state IN ('reserved','submitted','unknown','settled','released')),
    expires_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now() ,
    CHECK (day_budget_id<>month_budget_id)
);

-- 追加式费用与调账账本
CREATE TABLE usage_ledger (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    reservation_id uuid NOT NULL REFERENCES usage_reservations(id),
    entry_key text NOT NULL UNIQUE,
    provider_request_id text,
    provider text NOT NULL,
    native_amount numeric(24,8) NOT NULL,
    native_currency char(3) NOT NULL,
    budget_amount numeric(24,8) NOT NULL,
    budget_currency char(3) NOT NULL,
    fx_rate numeric(24,12) NOT NULL CHECK (fx_rate>0),
    pricing_snapshot jsonb NOT NULL,
    usage jsonb NOT NULL,
    quality text NOT NULL CHECK (quality IN ('estimated','reported','reconciled')),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 持久调度配置
CREATE TABLE schedules (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind text NOT NULL,
    config jsonb NOT NULL,
    timezone text NOT NULL DEFAULT 'Asia/Shanghai',
    active boolean NOT NULL DEFAULT true,
    next_run_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 计划触发实例，重启不重复执行
CREATE TABLE schedule_occurrences (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    schedule_id uuid NOT NULL REFERENCES schedules(id),
    scheduled_for timestamptz NOT NULL,
    task_id uuid REFERENCES tasks(id),
    state text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now() ,
    UNIQUE (schedule_id,scheduled_for)
);

-- 事务性任务投递及重试
CREATE TABLE outbox (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dedup_key text NOT NULL UNIQUE,
    topic text NOT NULL,
    payload jsonb NOT NULL,
    available_at timestamptz NOT NULL DEFAULT now(),
    lease_until timestamptz,
    attempts integer NOT NULL DEFAULT 0 CHECK (attempts>=0),
    published_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 串行提交的SSE游标计数器
CREATE TABLE event_cursor (
    singleton boolean PRIMARY KEY DEFAULT true CHECK (singleton),
    last_id bigint NOT NULL DEFAULT 0 CHECK (last_id>=0)
);

-- SSE持久事件，不与队列ACK混淆
CREATE TABLE domain_events (
    event_id bigint PRIMARY KEY,
    topic text NOT NULL,
    object_id uuid,
    payload jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 站内通知
CREATE TABLE notifications (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    dedup_key text NOT NULL UNIQUE,
    severity text NOT NULL,
    title text NOT NULL,
    body text NOT NULL,
    object_id uuid,
    read_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 非敏感系统配置
CREATE TABLE settings (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    key text NOT NULL UNIQUE,
    value jsonb NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 用户与系统关键变更审计
CREATE TABLE audit_log (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    actor text NOT NULL,
    operation text NOT NULL,
    object_id uuid,
    changes jsonb NOT NULL DEFAULT '{}',
    created_at timestamptz NOT NULL DEFAULT now()
);

-- 备份恢复作业及清单
CREATE TABLE backup_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    kind text NOT NULL CHECK (kind IN ('backup','restore')),
    state text NOT NULL,
    manifest jsonb NOT NULL DEFAULT '{}',
    finished_at timestamptz,
    created_at timestamptz NOT NULL DEFAULT now()
);

ALTER TABLE documents ADD CONSTRAINT fk_document_current_version FOREIGN KEY (current_version_id,id) REFERENCES document_versions(id,document_id);
CREATE UNIQUE INDEX uq_active_credential ON platform_credentials(platform) WHERE revoked_at IS NULL;
-- 历史基线索引，正式迁移 m101_0005（ADR-161）移除。
CREATE UNIQUE INDEX uq_creator_live_platform ON platform_accounts(creator_id) WHERE live_enabled;
-- 历史基线索引，正式迁移 m102_0003（ADR-162）改为 account_id。
CREATE UNIQUE INDEX uq_open_live_session ON live_sessions(creator_id) WHERE state IN ('ACTIVE','SUSPECT_END','FINALIZING');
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

CREATE TABLE version_evidence (
    version_id uuid NOT NULL REFERENCES document_versions(id),
    evidence_id uuid NOT NULL REFERENCES evidence(id),
    position integer NOT NULL CHECK (position>=0),
    PRIMARY KEY (version_id,position)
);
CREATE TABLE stage_reuse (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    stage text NOT NULL,
    input_signature text NOT NULL,
    config_signature text NOT NULL,
    version_id uuid NOT NULL REFERENCES document_versions(id),
    active boolean NOT NULL DEFAULT true,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE UNIQUE INDEX uq_stage_reuse ON stage_reuse(stage,input_signature,config_signature) WHERE active;
CREATE TABLE export_runs (
    id uuid PRIMARY KEY DEFAULT gen_random_uuid(),
    task_id uuid NOT NULL UNIQUE REFERENCES tasks(id),
    manifest jsonb NOT NULL,
    relative_path text,
    expires_at timestamptz,
    state text NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX ix_export_expiry ON export_runs(expires_at);

COMMIT;
