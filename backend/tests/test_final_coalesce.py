from datetime import UTC, datetime
from itertools import pairwise
from typing import Any
from uuid import uuid4

import pytest

from finintel.timeline.coverage import Coverage, Line, Missing, summarize
from finintel.timeline.final_coalesce import coalesce_final_timeline, final_timeline_entries


def _coverage(
    spans: list[tuple[int, int]], gaps: tuple[tuple[int, int], ...] = ()
) -> tuple[Coverage, list[Line]]:
    lines = [
        Line(
            anchor_id=anchor,
            raw_version_id=uuid4(),
            corrected_version_id=uuid4(),
            raw_text="样本",
            text="样本",
            precision="SEGMENT",
            start_ms=start,
            end_ms=end,
        )
        for anchor, (start, end) in ((uuid4(), span) for span in spans)
    ]
    missing = [
        Missing(start_ms=start, end_ms=end, reason="断流", precision="SEGMENT")
        for start, end in gaps
    ]
    now = datetime.now(UTC)
    return summarize(
        session_id=uuid4(),
        content_id=uuid4(),
        ended_at=now,
        sealed_at=now,
        extent=spans[-1][1],
        audio=[(0, spans[-1][1])],
        silent=[(a, b) for (_, a), (b, _) in pairwise(spans) if a < b and (a, b) not in gaps],
        lines=lines,
        gaps=missing,
    ), lines


def _entry(line: Line, heading: str) -> dict[str, Any]:
    return {
        "heading": heading,
        "summary": f"{heading}摘要",
        "anchor_refs": [str(line.anchor_id)],
        "state": "closed",
    }


def test_coalesces_contiguous_entries_into_three_minute_topics() -> None:
    # 句间自然停顿没有登记为媒体缺失，不拆开同一个大主题。
    coverage, lines = _coverage([(i * 61_000, i * 61_000 + 60_000) for i in range(6)])
    pages = [
        {"entries": [_entry(line, f"主题{i}") for i, line in enumerate(lines[:3])]},
        {"entries": [_entry(line, f"主题{i}") for i, line in enumerate(lines[3:], 3)]},
    ]

    result = coalesce_final_timeline(coverage, pages)

    assert len(result) == 2
    assert result[0]["heading"] == "主题0；主题1；主题2"
    assert result[0]["summary"] == "主题0摘要；主题1摘要；主题2摘要"
    assert result[0]["anchor_refs"] == [str(line.anchor_id) for line in lines[:3]]
    assert result[1]["anchor_refs"] == [str(line.anchor_id) for line in lines[3:]]


def test_never_coalesces_across_media_gap() -> None:
    coverage, lines = _coverage(
        [(0, 60_000), (60_000, 120_000), (180_000, 240_000), (240_000, 300_000)],
        gaps=((120_000, 180_000),),
    )
    pages = [{"entries": [_entry(line, f"主题{i}") for i, line in enumerate(lines)]}]

    result = coalesce_final_timeline(coverage, pages)

    assert len(result) == 2
    assert [entry["heading"] for entry in result] == ["主题0；主题1", "主题2；主题3"]


def test_rejects_missing_or_out_of_order_evidence() -> None:
    coverage, lines = _coverage([(0, 60_000), (60_000, 120_000)])
    out = _entry(lines[1], "后")
    first = _entry(lines[0], "前")
    out["anchor_refs"].append(str(uuid4()))
    with pytest.raises(ValueError, match="冻结覆盖"):
        coalesce_final_timeline(coverage, [{"entries": [first, out]}])


def test_new_policy_keeps_distinct_major_topics_even_when_short() -> None:
    coverage, lines = _coverage([(i * 60_000, (i + 1) * 60_000) for i in range(4)])
    first = {
        **_entry(lines[0], "政策转向"),
        "anchor_refs": [str(lines[0].anchor_id), str(lines[1].anchor_id)],
    }
    second = {
        **_entry(lines[2], "业绩预告"),
        "anchor_refs": [str(lines[2].anchor_id), str(lines[3].anchor_id)],
    }

    result = final_timeline_entries(coverage, [{"entries": [first, second]}])

    assert result == (first, second)
    assert result[0]["summary"] == "政策转向摘要"
    assert result[1]["heading"] == "业绩预告"


def test_new_policy_keeps_one_major_topic_longer_than_five_minutes() -> None:
    coverage, lines = _coverage([(i * 60_000, (i + 1) * 60_000) for i in range(6)])
    topic = {
        **_entry(lines[0], "完整降息路径"),
        "anchor_refs": [str(line.anchor_id) for line in lines],
    }

    result = final_timeline_entries(coverage, [{"entries": [topic]}])

    assert result == (topic,)
    assert lines[-1].end_ms - lines[0].start_ms == 360_000


def test_new_policy_persists_only_the_short_topic_name() -> None:
    coverage, lines = _coverage([(0, 60_000), (60_000, 120_000)])
    topic = {
        **_entry(lines[0], "政策转向：降准与降息预期升温；市场讨论资金面"),
        "anchor_refs": [str(line.anchor_id) for line in lines],
    }

    result = final_timeline_entries(coverage, [{"entries": [topic]}])

    assert result[0]["heading"] == "政策转向"
    assert topic["heading"].startswith("政策转向：")


def test_new_policy_still_rejects_a_topic_across_a_real_gap() -> None:
    coverage, lines = _coverage([(0, 60_000), (120_000, 180_000)], gaps=((60_000, 120_000),))
    topic = {
        **_entry(lines[0], "跨缺口"),
        "anchor_refs": [str(line.anchor_id) for line in lines],
    }

    with pytest.raises(ValueError, match="缺失区间"):
        final_timeline_entries(coverage, [{"entries": [topic]}])
