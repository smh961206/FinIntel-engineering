"""把已校验的最终分窗结果按连续区间归并为 3～5 分钟大主题。"""

from collections.abc import Sequence
from typing import Any

from .coverage import Coverage
from .final_policy import FINAL_TIMELINE_MIN_SPAN_MS


def coalesce_final_timeline(
    coverage: Coverage, pages: Sequence[dict[str, Any]]
) -> tuple[dict[str, Any], ...]:
    """只在真实连续区间内归并，保留每个模型的标题、摘要和全部有序引用。"""
    bounds = {str(line.anchor_id): (line.start_ms, line.end_ms) for line in coverage.lines}
    order = {str(line.anchor_id): index for index, line in enumerate(coverage.lines)}
    entries = [entry for page in pages for entry in page["entries"]]
    grouped: list[dict[str, Any]] = []
    current: list[dict[str, Any]] = []
    current_start = current_end = 0

    def flush() -> None:
        nonlocal current
        if not current:
            return
        if len(current) == 1:
            grouped.append(current[0])
        else:
            grouped.append(
                {
                    "heading": "；".join(dict.fromkeys(e["heading"] for e in current)),
                    "summary": "；".join(dict.fromkeys(e["summary"] for e in current)),
                    "anchor_refs": [ref for entry in current for ref in entry["anchor_refs"]],
                    "state": "closed",
                }
            )
        current = []

    previous_index = -1
    for entry in entries:
        refs = entry["anchor_refs"]
        if not refs or any(ref not in bounds for ref in refs):
            raise ValueError("最终时间轴引用不属于冻结覆盖")
        indexes = [order[ref] for ref in refs]
        if indexes != sorted(indexes) or len(set(indexes)) != len(indexes):
            raise ValueError("最终时间轴引用未按原始顺序排列")
        start = min(bounds[ref][0] for ref in refs)
        end = max(bounds[ref][1] for ref in refs)
        crosses_gap = any(
            gap.start_ms < start and (gap.end_ms is None or (current and gap.end_ms > current_end))
            for gap in coverage.gaps
        )
        # 普通说话停顿仍属同一内容区间；只有宿主登记的媒体缺失会断开大主题。
        continuous = current and indexes[0] == previous_index + 1 and not crosses_gap
        if current and not continuous:
            flush()
        if not current:
            current_start = start
        current.append(entry)
        current_end = max(current_end if len(current) > 1 else 0, end)
        previous_index = indexes[-1]
        if current_end - current_start >= FINAL_TIMELINE_MIN_SPAN_MS:
            flush()
    flush()
    return tuple(grouped)
