"""整场综合只使用受证据支撑的主题块。"""

from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from finintel.runtime.service import TaskDraft
from finintel.timeline.edition import (
    assembly_fallback,
    combined,
    phase_requirements,
    plan_edition,
    validate_edition,
)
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


def root_node() -> SummaryNode:
    return SummaryNode(
        (),
        {
            "timeline": [{"heading": "分章", "summary": "已校验摘要", "anchor_refs": ["a"]}],
            "content_meta": {"scope": "整场"},
            "coverage_notes": [],
        },
        True,
    )


def edition_draft() -> TaskDraft:
    return TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="transcript_final_v1",
        workflow_version="1",
        scope_key="session",
        node_id="PT-010",
        semantic_inputs={"code": "PT-010", "digest": "d", "page": 0},
        config_signature="v",
        external_side_effects=True,
    )


def edition_frozen() -> Mock:
    return Mock(
        coverage=SimpleNamespace(lines=()),
        summary=SimpleNamespace(
            task=SimpleNamespace(body="专题版 v1.2", variables={}),
        ),
    )


def test_settled_invalid_edition_becomes_local_assembly() -> None:
    initial = plan_edition(edition_frozen(), edition_draft(), root_node(), (), {}, set())
    failed_key = initial.pending.job.idempotency_key()

    planned = plan_edition(
        edition_frozen(),
        edition_draft(),
        root_node(),
        (),
        {},
        set(),
        {failed_key},
    )

    assert planned.local_fallback
    assert planned.pending.job.idempotency_key() == failed_key
    fallback = assembly_fallback(planned.pending.job)
    assert fallback.external_side_effects is False
    assert fallback.semantic_inputs["assemble_from"] == failed_key
    assert fallback.idempotency_key() != failed_key


def test_compact_truncation_also_ends_in_local_assembly() -> None:
    initial = plan_edition(edition_frozen(), edition_draft(), root_node(), (), {}, set())
    regular_key = initial.pending.job.idempotency_key()
    compact = plan_edition(edition_frozen(), edition_draft(), root_node(), (), {}, {regular_key})
    compact_key = compact.pending.job.idempotency_key()

    assert compact.pending.job.semantic_inputs["compact"] is True
    assert not compact.local_fallback

    planned = plan_edition(
        edition_frozen(),
        edition_draft(),
        root_node(),
        (),
        {},
        {regular_key, compact_key},
    )
    assert planned.local_fallback
    assert planned.pending.job.idempotency_key() == compact_key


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


@pytest.mark.parametrize(("compact", "mode"), [(False, "常规详述"), (True, "精简详述")])
def test_detail_depth_uses_published_template(compact: bool, mode: str) -> None:
    template = (Path(__file__).resolve().parents[2] / "prompts/tasks/pt-010.md").read_text()
    owned = {"business_rules_source": "prompt"}
    assert phase_requirements("详述", compact, template, owned) is None
    assert mode in template
    assert "原文" in template
    assert "关键细节" in template
    assert "三到五句" in template
    assert "不能只写一句概括" in template
    assert "不预设主题数或小节数" in template
    assert "每个独立、值得单独说明的主题" in template
    assert "两到三个主题" not in template
    assert "三到五个小节" not in template
    assert "kind 固定为 creator_statement" in template
    assert "brief_evidence_refs 固定为空数组" in template
    assert "避免每句重复“博主表示”" in template
    assert "无法由原文确认的单位、标的和涨跌原因不推断" in template
    assert "不写阿拉伯数字，也不改用汉字或大写规避" in template
    assert "同一事实、例子或论据只在一个详述小节充分展开" in template
    assert "概览不按时间顺序罗列过程" in template
    old = "专题版 v1.2.2"
    legacy = phase_requirements("详述", compact, old)
    assert legacy is not None
    if compact:
        assert "40字" in legacy
    else:
        assert "主题数和小节数由内容决定" in legacy
        assert "不预设或压成固定章节数" in legacy
        assert "不能只写一句概括" in legacy
        assert "三到五个小节" not in legacy
        assert "70字" not in legacy
    for phase in ("综述", "补充"):
        assert phase_requirements(phase, compact, template, owned) is None
        legacy_phase = phase_requirements(phase, compact, old)
        assert legacy_phase is not None
        assert "只写" in legacy_phase
