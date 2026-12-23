from uuid import uuid4

from finintel.timeline.coverage import Line
from finintel.timeline.hierarchy import SummaryNode
from finintel.timeline.summary_plan import (
    CHAPTER_REQUIREMENTS,
    chapter_payload,
    leaf_needs_prepartition,
)


def test_leaf_chapters_keep_concise_budget_without_mutating_input() -> None:
    original = {"timeline": [], "requirements": "完整综述和详述"}
    result = chapter_payload(original)

    assert original["requirements"] == "完整综述和详述"
    assert result["timeline"] is original["timeline"]
    assert result["requirements"] == CHAPTER_REQUIREMENTS
    assert "不超过150字" in result["requirements"]
    assert "不生成综述、补充或详述" in result["requirements"]
    assert "不扩写" in result["requirements"]


def test_leaf_requirements_preserve_validator_coverage_contract() -> None:
    assert "每条 timeline 至少有一个 anchor_refs" in CHAPTER_REQUIREMENTS
    assert "不得为了精简省略任何条目" in CHAPTER_REQUIREMENTS
    assert "只保留关键主题" not in CHAPTER_REQUIREMENTS
    assert "宁简勿全" not in CHAPTER_REQUIREMENTS


def line(text: str) -> Line:
    return Line(
        anchor_id=uuid4(),
        raw_version_id=uuid4(),
        corrected_version_id=None,
        start_ms=0,
        end_ms=1000,
        precision="SEGMENT",
        raw_text=text,
        text=text,
    )


def test_oversized_multi_topic_leaf_is_split_before_first_call() -> None:
    large = SummaryNode((line("甲" * 151), line("乙" * 151)), {"timeline": [{}, {}]}, False)
    small = SummaryNode((line("甲" * 150), line("乙" * 150)), {"timeline": [{}, {}]}, False)
    single = SummaryNode((line("甲" * 1000),), {"timeline": [{}]}, False)

    assert leaf_needs_prepartition(large)
    assert not leaf_needs_prepartition(small)
    assert not leaf_needs_prepartition(single)
