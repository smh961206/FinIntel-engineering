"""直播分析请求与回放共用的阶段定义。保持无依赖，供任务展示和 AI 分别导入。"""

PROFILE_PHASES = {
    "chapter_page": "分章分页",
    "chapter_merge": "中间归并",
    "overview": "概览",
    "detail": "详述",
}

# 分章请求没有 edition。旧版综述和补充仍可原样回放，不能当作两种独立的模型配置。
LEGACY_EDITIONS = ("综述", "补充")
EDITIONS = (PROFILE_PHASES["overview"], PROFILE_PHASES["detail"], *LEGACY_EDITIONS)
REPLAY_PHASES = (*PROFILE_PHASES.values(), *LEGACY_EDITIONS)

# 仅在新自动场次第一单冻结。旧链、历史重算和提示词评测不使用该策略。
SYNTHESIS_POLICY = "bounded-editions-v1"

# 报告冻结的系统说明。任务列表只识别这些固定值，不展示任意模型说明。
LOCAL_CHAPTER_NOTE = "分章模型结果未通过校验，部分分章使用冻结逐字稿本地摘录。"
LOCAL_ASSEMBLY_NOTE = "概览或详述未完成，以下仅按已校验的分章和原文引用汇编。"

# 时间轴降级使用固定标题，任务结果同时核对版本与当批警告。
EXTRACTED_PREFIX = "摘录·"
LIVE_EXCERPT_HEADING = "逐字稿摘录（主题待重建）"
