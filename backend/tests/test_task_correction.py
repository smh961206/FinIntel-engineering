"""采纳位置仅可从完整重放得到，旧词对不能用于位置猜测。"""

import pytest

from finintel.runtime.task_correction import correction_edits

FIRST = {
    "kind": "term",
    "original": "中心",
    "replacement": "中芯国际",
    "reason": "公司名称",
    "start": 4,
    "end": 6,
}
SECOND = {
    "kind": "format",
    "original": "啊",
    "replacement": "",
    "reason": "去语气词",
    "start": 7,
    "end": 8,
}
RAW = "😀中心，中心。啊增长。"
TEXT = "😀中心，中芯国际。增长。"


def test_complete_edits_replay_in_original_coordinates() -> None:
    records = correction_edits([SECOND, FIRST], RAW, TEXT)
    assert records
    assert [(e.start, e.end, e.replacement) for e in records] == [(4, 6, "中芯国际"), (7, 8, "")]


@pytest.mark.parametrize(
    "items",
    [
        [FIRST],
        [FIRST, FIRST, SECOND],
        [{**FIRST, "start": 1, "end": 3}, SECOND],
        [{**FIRST, "start": True}, SECOND],
        [{**FIRST, "original": "中信"}, SECOND],
        [FIRST, {**SECOND, "end": 100}],
        [FIRST, {"original": "啊", "replacement": "", "reason": "未知位置"}],
    ],
)
def test_bad_or_incomplete_offsets_are_not_positioned(items: object) -> None:
    assert correction_edits(items, RAW, TEXT) is None


def test_old_pair_preserves_only_public_fields_without_coordinates() -> None:
    record = {"original": "中心", "replacement": "中芯", "reason": "旧记录"}
    edits = correction_edits([{**record, "private": "不能返回"}], RAW, TEXT)
    assert edits
    assert edits[0].model_dump() == record
