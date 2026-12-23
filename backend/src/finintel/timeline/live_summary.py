"""直播实时时间轴的单窗总结输出约束。

窗口由宿主按连续证据选择；模型只把一个窗口整理成一个主题单元，
不能在同一窗口内继续拆分短主题。历史版本和最终重建不受此约束。
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from finintel.ai.models import AgentRequest
from finintel.ai.prompt_governance import (
    SINGLE_LIVE_WINDOW_MARKER,
    SINGLE_LIVE_WINDOW_POLICY,
    SINGLE_LIVE_WINDOW_REQUIREMENTS,
)


def single_live_window_payload(payload: Mapping[str, Any], template_body: str) -> dict[str, Any]:
    """冻结单窗输出协议；旧已发布模板由 Worker 补充兼容要求。"""

    result = dict(payload)
    result["allowed_operations"] = ["APPEND"]
    result["window_output_policy"] = SINGLE_LIVE_WINDOW_POLICY
    if SINGLE_LIVE_WINDOW_MARKER not in template_body:
        existing = str(result.get("requirements") or "").strip()
        result["requirements"] = "\n".join(
            item for item in (existing, SINGLE_LIVE_WINDOW_REQUIREMENTS) if item
        )
    return result


def apply_single_live_window(request: AgentRequest, template_body: str) -> AgentRequest:
    """让新任务使用单窗协议，包括尚未发布新版提示词的兼容路径。"""

    envelope = request.envelope.model_copy(
        update={"payload": single_live_window_payload(request.envelope.payload, template_body)}
    )
    return request.model_copy(update={"envelope": envelope})


__all__ = [
    "SINGLE_LIVE_WINDOW_MARKER",
    "SINGLE_LIVE_WINDOW_POLICY",
    "SINGLE_LIVE_WINDOW_REQUIREMENTS",
    "apply_single_live_window",
    "single_live_window_payload",
]
