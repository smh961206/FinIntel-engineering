from pathlib import Path
from typing import Any

from finintel.timeline.heading import concise_timeline_heading, concise_timeline_output


def test_concise_heading_keeps_topic_name_and_drops_argument_list() -> None:
    heading = "开篇闲谈：建议留后路，心理压力更小；市场大幅调整、情绪冰点；博主复盘追高者被反复套"
    assert concise_timeline_heading(heading) == "开篇闲谈"
    assert concise_timeline_heading("市场大幅调整、情绪冰点；博主复盘追高者被反复套") == (
        "市场大幅调整、情绪冰点"
    )
    assert concise_timeline_heading("黑寡妇的坚守") == "黑寡妇的坚守"


def test_concise_heading_caps_unbroken_title_at_fifteen_characters_without_ellipsis() -> None:
    heading = "这是一个没有任何标点但是明显超过进度条展示长度的完整标题"
    result = concise_timeline_heading(heading)
    assert result == "这是一个没有任何标点但是明显超"
    assert len(result) == 15
    assert "…" not in result


def test_concise_heading_drops_existing_ellipsis_and_unclosed_parenthetical() -> None:
    assert concise_timeline_heading("直播房间布置与灯光讨论（含节日布置与互动）") == (
        "直播房间布置与灯光讨论"
    )
    assert concise_timeline_heading("直播房间布置与灯光讨论（含节日…") == "直播房间布置与灯光讨论"
    assert concise_timeline_heading("市场复盘...") == "市场复盘"
    assert concise_timeline_heading("完整主题（含案例）") == "完整主题（含案例）"
    assert concise_timeline_heading("……") == ""


def test_timeline_source_prompts_share_fifteen_character_no_ellipsis_rule() -> None:
    root = Path(__file__).resolve().parents[2]
    for relative, version in (
        ("prompts/tasks/pt-003.md", "1.3.2"),
        ("prompts/tasks/pt-004.md", "1.2.2"),
    ):
        body = (root / relative).read_text(encoding="utf-8")
        assert f"v{version}" in body.splitlines()[0]
        assert "最多 15 个字符" in body
        assert "不得用省略号截断或补足标题" in body


def test_pt003_and_pt004_outputs_are_copied_without_mutating_raw_model_output() -> None:
    long = "多空逻辑对比：看阳线连阳与看资金投入；博主称兴奋不恐惧"
    delta: dict[str, Any] = {
        "base_version_ref": None,
        "operations": [{"op": "APPEND", "entry": {"heading": long, "summary": "摘要"}}],
        "continuity_notes": [],
    }
    final: dict[str, Any] = {
        "entries": [{"heading": long, "summary": "摘要", "anchor_refs": ["a"]}],
        "coverage_notes": [],
    }
    assert concise_timeline_output("PT-003", delta)["operations"][0]["entry"]["heading"] == (
        "多空逻辑对比"
    )
    assert concise_timeline_output("PT-004", final)["entries"][0]["heading"] == "多空逻辑对比"
    assert delta["operations"][0]["entry"]["heading"] == long
    assert final["entries"][0]["heading"] == long
    assert concise_timeline_output("PT-010", final) is final
