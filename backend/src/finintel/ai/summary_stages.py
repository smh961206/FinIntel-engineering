"""PT-010 共享一个冻结修订，每轮仅加载当前阶段和公共规则。"""

import re
from collections.abc import Mapping

from finintel.ai.errors import PromptTemplateUnsafe, PromptVariableError

STAGES = ("综述", "补充", "详述", "分章", "输出")
MARKERS = re.compile(r"^【(综述|补充|详述|分章|输出)】[ \t]*\r?$", re.MULTILINE)


def full_chapter_page(payload: Mapping[str, object]) -> bool:
    """只识别新版分章分页。旧版、归并和专题引用范围不变。"""
    meta = payload.get("content_meta")
    return (
        "edition" not in payload
        and isinstance(meta, dict)
        and meta.get("anchor_coverage") == "all-v1"
    )


def compact_summary_refs(payload: Mapping[str, object]) -> bool:
    return "edition" in payload or full_chapter_page(payload)


def stage_body(body: str, phase: object) -> str:
    parts = MARKERS.split(body)
    if len(parts) == 1 and "专题版 v1.2.4" not in body:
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
