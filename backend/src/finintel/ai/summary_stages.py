"""PT-010 共享一个冻结修订，每轮仅加载当前阶段和公共规则。"""

import re
from collections.abc import Mapping

from finintel.ai.errors import PromptTemplateUnsafe, PromptVariableError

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
STAGES = (*LEGACY_EDITIONS, "详述", "分章", "输出")
MARKERS = re.compile(r"^【(综述|补充|详述|分章|输出)】[ \t]*\r?$", re.MULTILINE)


def full_chapter_page(payload: Mapping[str, object]) -> bool:
    """只识别新版分章分页。旧版、归并和专题引用范围不变。"""
    meta = payload.get("content_meta")
    return (
        "edition" not in payload
        and isinstance(meta, dict)
        and meta.get("anchor_coverage") == "all-v1"
    )


def summary_profile(payload: Mapping[str, object], recorded: object) -> str:
    """优先使用正式请求的画像。仅旧输入缺少结构化标记时兼容导航标题。"""
    if recorded is not None:
        if not isinstance(recorded, str) or recorded not in PROFILE_PHASES:
            raise ValueError("未知总结画像")
        return recorded
    if payload.get("edition") == "详述":
        return "detail"
    if payload.get("edition") in ("概览", *LEGACY_EDITIONS):
        return "overview"
    if full_chapter_page(payload):
        return "chapter_page"
    timeline = payload.get("timeline")
    if isinstance(timeline, list) and any(
        isinstance(entry, dict) and entry.get("heading") == "最终逐字稿窗口" for entry in timeline
    ):
        return "chapter_page"
    return "chapter_merge"


def edition_sources(payload: Mapping[str, object]) -> set[str]:
    """短引用输入移除了 timeline.summary，仍需核对采用文本和分章摘要。"""
    sources: set[str] = set()
    for key, field in (("timeline", "summary"), ("final_transcript", "text"), ("chapters", None)):
        rows = payload.get(key)
        if not isinstance(rows, list):
            continue
        for row in rows:
            value = row.get(field) if field and isinstance(row, dict) else row
            if isinstance(value, str) and value.strip():
                sources.add(value.strip())
    return sources


def compact_summary_refs(payload: Mapping[str, object]) -> bool:
    return "edition" in payload or full_chapter_page(payload)


def stage_body(body: str, phase: object) -> str:
    parts = MARKERS.split(body)
    if len(parts) == 1 and "专题版 v1.2.4" not in body and "专题版 v1.3." not in body:
        return body
    if tuple(parts[1::2]) != STAGES or not all(p.strip() for p in parts[::2]):
        raise PromptTemplateUnsafe("总结模板须按顺序保留综述、补充、详述、分章和输出，每段不能为空")
    if phase is None:
        phase = "分章"
    if phase == "概览" and "专题版 v1.3." in body:
        return "\n\n".join(p.strip() for p in (parts[0], parts[2], parts[4], parts[-1]))
    if phase not in STAGES[:-1]:
        raise PromptVariableError("未知的整场总结阶段")
    index = STAGES.index(str(phase))
    return "\n\n".join(p.strip() for p in (parts[0], parts[2 + index * 2], parts[-1]))
