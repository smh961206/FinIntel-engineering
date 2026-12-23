from types import SimpleNamespace
from uuid import uuid4

import pytest

from finintel.timeline.final_coalesce import coalesce_final_timeline


def _coverage(spans: list[tuple[int, int]]):
    lines = [
        SimpleNamespace(
            anchor_id=anchor,
            start_ms=start,
            end_ms=end,
        )
        for anchor, (start, end) in ((uuid4(), span) for span in spans)
    ]
    return SimpleNamespace(lines=tuple(lines)), lines


def _entry(line, heading: str):
    return {
        "heading": heading,
        "summary": f"{heading}摘要",
        "anchor_refs": [str(line.anchor_id)],
        "state": "closed",
    }


def test_coalesces_contiguous_entries_into_three_minute_topics() -> None:
    coverage, lines = _coverage([(i * 60_000, (i + 1) * 60_000) for i in range(6)])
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
        [(0, 60_000), (60_000, 120_000), (180_000, 240_000), (240_000, 300_000)]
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
