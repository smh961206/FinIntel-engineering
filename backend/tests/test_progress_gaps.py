"""处理进度列出全部缺失区间，供前端折叠展开。"""

from finintel.ai.service_admin import UsageFilters
from finintel.runtime.service import TASK_KIND_LABELS
from finintel.timeline.progress import _gap_view


def test_gap_view_returns_every_missing_interval() -> None:
    covered = [(index * 20, index * 20 + 10) for index in range(12)]
    gaps, count = _gap_view([(0, 250)], covered)
    assert count == len(gaps)
    assert count > 8
    assert gaps[0].start_ms == 10
    assert gaps[-1].end_ms == 250


def test_usage_filters_accept_grouped_task_kinds() -> None:
    kinds = ",".join(TASK_KIND_LABELS)
    assert len(kinds) > 128
    assert UsageFilters.model_validate({"task_kind": kinds}).task_kind == kinds
    assert TASK_KIND_LABELS["live.partial_report"] == "阶段报告"
