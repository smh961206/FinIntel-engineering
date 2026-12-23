"""用户可见的直播处理阶段。

任务表保留原始 kind 与幂等键，避免改变历史记录和重试语义；展示与筛选按输入提示词
归类为六个业务阶段。最终时间轴（PT-004）与下播整场总结（PT-010）虽然在长期模式下
共用 live.summary，但属于不同阶段。
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import ColumnElement, case, or_

from finintel.db.models import Task

STAGE_LABELS: dict[str, str] = {
    "live_segment.asr": "直播转写",
    "live_segment.correct": "逐字稿校对",
    "transcript.reading_layout": "语义分段",
    "live.topics": "实时主题时间轴",
    "live.final_timeline": "最终时间轴",
    "live.summary": "下播整场总结",
}

STAGE_ORDER = tuple(STAGE_LABELS)

# 只有这三个阶段可能同时由多个原始 kind 承载，需要在 SQL 中按输入提示词归类。
_DERIVED_STAGES = frozenset({"live.topics", "live.final_timeline", "live.summary"})
_ANALYSIS_STAGE = {
    "PT-003": "live.topics",
    "PT-004": "live.final_timeline",
    "PT-010": "live.summary",
}
STAGE_SOURCE_KINDS = (
    "live_segment.asr",
    "live_segment.correct",
    "transcript.reading_layout",
    "timeline.delta",
    "live.topics",
    "live.analysis",
    "live.summary",
    "live.final_timeline",
)


def _manifest_code(manifest: object) -> str | None:
    if not isinstance(manifest, Mapping):
        return None
    inputs = manifest.get("semantic_inputs")
    if not isinstance(inputs, Mapping):
        return None
    code = inputs.get("code")
    return code if isinstance(code, str) else None


def task_stage(kind: str, manifest: object = None) -> str:
    """返回用户可见业务阶段；无法归类的历史任务保留原始 kind。"""
    if kind == "live.summary":
        return "live.final_timeline" if _manifest_code(manifest) == "PT-004" else "live.summary"
    if kind == "live.analysis":
        return _ANALYSIS_STAGE.get(_manifest_code(manifest) or "", kind)
    if kind == "timeline.delta":
        return "live.topics"
    return kind


def task_stage_expr(task: Any = Task) -> ColumnElement[str]:
    """与 task_stage 等价、可用于筛选或关联子查询的 SQL 表达式。"""
    code = task.input_manifest["semantic_inputs"]["code"].astext
    return case(
        (
            task.kind == "live.summary",
            case((code == "PT-004", "live.final_timeline"), else_="live.summary"),
        ),
        (task.kind == "timeline.delta", "live.topics"),
        (
            task.kind == "live.analysis",
            case(
                (code == "PT-003", "live.topics"),
                (code == "PT-004", "live.final_timeline"),
                (code == "PT-010", "live.summary"),
                else_=task.kind,
            ),
        ),
        else_=task.kind,
    )


def task_stage_clause(value: str, task: Any = Task) -> ColumnElement[bool]:
    """单个业务类型条件。已知一一对应的原始 kind 仍直接比较列，便于使用索引。"""
    if value in _DERIVED_STAGES:
        return task_stage_expr(task) == value
    return task.kind == value


def task_stages_clause(values: Sequence[str], task: Any = Task) -> ColumnElement[bool] | None:
    """多个业务类型取并集；简单类型合并为 IN，派生阶段按提示词输入归类。"""
    ordered = list(dict.fromkeys(values))
    if not ordered:
        return None
    direct = [value for value in ordered if value not in _DERIVED_STAGES]
    clauses: list[ColumnElement[bool]] = []
    if direct:
        clauses.append(task.kind.in_(direct))
    clauses.extend(task_stage_expr(task) == value for value in ordered if value in _DERIVED_STAGES)
    return clauses[0] if len(clauses) == 1 else or_(*clauses)
