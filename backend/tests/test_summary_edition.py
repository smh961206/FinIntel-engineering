"""整场综合只使用受证据支撑的主题块。"""

from typing import Any

import pytest

from finintel.timeline.edition import combined, validate_edition
from finintel.timeline.hierarchy import SummaryNode


def overview() -> dict[str, Any]:
    return {
        "title": "个人考核与消费选择",
        "brief": "对照个人经历讨论价格和价值。",
        "limitations": [],
        "sections": [
            {"heading": "结论｜定价", "text": "他把使用价值作为判断依据。"},
            {"heading": "专题｜经历", "text": "他用一次消费经历比较价格。"},
        ],
    }


def node(phase: str) -> SummaryNode:
    return SummaryNode(
        (),
        {"edition": phase, "timeline": [{"heading": "开场闲聊", "summary": "只讲了价格。"}]},
        True,
    )


@pytest.mark.parametrize(
    ("heading", "text"),
    [
        ("开场闲聊", "说了几句。"),
        ("结论｜开场闲聊", "不同正文。"),
        ("结论｜开场", "只讲了价格。"),
        ("结论｜判断", "逐字稿摘录 · 原句"),
        ("专题｜定价", "没有结论。"),
        ("回应｜问题", "他用一次消费经历比较价格。"),
    ],
)
def test_reject_positional_report(heading: str, text: str) -> None:
    value = overview()
    value["sections"][0] = {"heading": heading, "text": text}
    with pytest.raises(ValueError, match=r"专题格式|缺少核心结论"):
        validate_edition(value, node("综述"))


def test_merge_distinct_sections() -> None:
    first = overview()
    validate_edition(first, node("综述"))
    note = {**first, "sections": [{"heading": "回应｜价格如何判断", "text": "他举例说明差异。"}]}
    validate_edition(note, node("补充"))
    last = {
        **first,
        "sections": [
            {"heading": "详述｜消费选择｜比较方法", "text": "比较同类商品的具体使用场景。"}
        ],
    }
    validate_edition(last, node("详述"))
    result = combined(combined(first, note), last)
    assert len(result["sections"]) == 4
    assert len(first["sections"]) == 2
    with pytest.raises(ValueError, match="章节重复"):
        combined(result, note)
