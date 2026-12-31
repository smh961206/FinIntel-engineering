"""极短发言只引用整句，不能拼接不同锚点或把摘录冒充模型标题。"""

import runpy
from dataclasses import replace
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.summary_phases import EXTRACTED_PREFIX, LIVE_EXCERPT_HEADING
from finintel.timeline.delta import Entry
from finintel.timeline.excerpt_repair import excerpt_title
from finintel.timeline.transcript_final import ReplayReport
from test_coverage import line, measure


def example(text: str) -> tuple[Entry, ReplayReport]:
    a = line(0, 1000).model_copy(update={"text": text})
    b = line(1000, 2000).model_copy(update={"text": "另一句话。"})
    report = ReplayReport(
        input_hash="fixture",
        prompt_versions={},
        coverage=measure([(0, 2000)], [a, b], []),
        timeline=(),
        coverage_notes=(),
        report={},
        limitations=(),
        chapters=(
            {
                "sections": [
                    {"anchor_refs": [str(a.anchor_id), str(b.anchor_id)], "heading": "整章标题"}
                ]
            },
        ),
    )
    return Entry(uuid4(), LIVE_EXCERPT_HEADING, text, "closed", (a.anchor_id,)), report


@pytest.mark.parametrize("text", ["嗯。", "对！", "好", "等等。", "  可以。  "])
def test_quote_short_utterance(text: str) -> None:
    row, report = example(text)
    assert excerpt_title(row, report) == f"{EXTRACTED_PREFIX}「{text.strip()}」"
    assert excerpt_title(replace(row, heading="已有题目"), report) is None
    assert excerpt_title(replace(row, state="open"), report) is None
    assert excerpt_title(replace(row, anchors=(uuid4(),)), report) is None


@pytest.mark.parametrize("text", ["。", "   ", "6", "涨2%", "嗯「", "好\n吗", "哦" * 31])
def test_no_invented_quote(text: str) -> None:
    row, report = example(text)
    assert excerpt_title(row, report) is None


def test_only_one_heading_can_change() -> None:
    helper = Path(__file__).resolve().parents[2] / "scripts/live77_short.py"
    validate_change = runpy.run_path(str(helper))["validate_change"]

    rows: list[tuple[object, ...]] = [
        (uuid4(), i, "body", LIVE_EXCERPT_HEADING if i == 16 else "原题") for i in range(32)
    ]
    title = EXTRACTED_PREFIX + "「嗯。」"
    expected = rows.copy()
    expected[16] = (*rows[16][:-1], title)
    validate_change(rows, expected, title)
    for index in range(32):
        changed = expected.copy()
        changed[index] = (uuid4(), *changed[index][1:])
        with pytest.raises(ValueError, match="单条摘录"):
            validate_change(rows, changed, title)
    with pytest.raises(ValueError, match="单条摘录"):
        validate_change(rows, rows, title)
    with pytest.raises(ValueError, match="单条摘录"):
        validate_change(rows, expected[:-1], title)
