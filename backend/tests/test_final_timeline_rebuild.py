"""关场报告发布后，机器时间轴仍可本地重建并去掉直播摘录标题。"""

from types import SimpleNamespace
from typing import cast
from uuid import uuid4

from finintel.timeline.coverage import Coverage
from finintel.timeline.final_store import (
    FINAL_EXCERPT_HEADING,
    LEGACY_REBUILD_NOTE,
    LIVE_EXCERPT_HEADING,
    REBUILD_NOTE,
    closed_timeline_entry,
    has_complete_timeline_inputs,
    timeline_needs_final,
)


def test_closed_timeline_entry_only_renames_live_excerpt() -> None:
    live = {
        "heading": LIVE_EXCERPT_HEADING,
        "summary": "原文",
        "anchor_refs": ["a"],
        "state": "closed",
    }
    topic = {**live, "heading": "利率路径"}
    renamed = closed_timeline_entry(live)
    assert renamed["heading"] == FINAL_EXCERPT_HEADING
    assert renamed["summary"] == "原文"
    assert renamed["anchor_refs"] == ["a"]
    assert closed_timeline_entry(topic) == topic


def test_published_report_rebuilds_until_final_timeline() -> None:
    live_notes = ["直播收尾"]
    assert timeline_needs_final(
        live_notes, ("主题", LIVE_EXCERPT_HEADING), origin="ai", schema="timeline-live-v1"
    )
    assert timeline_needs_final(
        [REBUILD_NOTE],
        (FINAL_EXCERPT_HEADING, LIVE_EXCERPT_HEADING),
        origin="ai",
        schema="timeline-live-v1",
    )
    assert not timeline_needs_final(
        [REBUILD_NOTE], (FINAL_EXCERPT_HEADING, "主题"), origin="ai", schema="timeline-live-v1"
    )
    assert not timeline_needs_final(
        [LEGACY_REBUILD_NOTE],
        (FINAL_EXCERPT_HEADING, "主题"),
        origin="ai",
        schema="timeline-live-v1",
    )
    assert not timeline_needs_final(
        live_notes, (LIVE_EXCERPT_HEADING,), origin="human", schema="timeline-live-v1"
    )


def test_summary_only_report_without_pt004_timeline_cannot_start_local_rebuild() -> None:
    first, second = uuid4(), uuid4()
    coverage = cast(
        Coverage,
        SimpleNamespace(
            lines=(
                SimpleNamespace(anchor_id=first),
                SimpleNamespace(anchor_id=second),
            )
        ),
    )
    complete = [
        {"heading": "前段", "anchor_refs": [str(first)]},
        {"heading": "后段", "anchor_refs": [str(second)]},
    ]

    # transcript_final_v1 的报告没有 PT-004 条目时，不能把空数组当成完整输入。
    assert not has_complete_timeline_inputs(coverage, [])
    assert not has_complete_timeline_inputs(coverage, complete[:1])
    assert not has_complete_timeline_inputs(coverage, list(reversed(complete)))
    assert not has_complete_timeline_inputs(coverage, None)
    assert has_complete_timeline_inputs(coverage, complete)
