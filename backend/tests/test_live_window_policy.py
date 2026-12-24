from uuid import uuid4

import pytest

from finintel.timeline.live_window import (
    MAX_LIVE_WINDOW_MS,
    MAX_WINDOW_ANCHORS,
    MIN_LIVE_WINDOW_MS,
    WindowCandidate,
    select_live_window,
    unused_window_candidates,
)


def candidates(count: int, width_ms: int = 30_000, *, start_ms: int = 0) -> list[WindowCandidate]:
    return [
        WindowCandidate(
            id=uuid4(),
            part_no=1,
            sequence_no=index,
            start_ms=start_ms + index * width_ms,
            end_ms=start_ms + (index + 1) * width_ms,
        )
        for index in range(count)
    ]


def test_live_waits_until_three_minutes_accumulated() -> None:
    short = candidates(5)
    assert select_live_window(short) is None

    ready = candidates(6)
    selected = select_live_window(ready)
    assert selected is not None
    ids, end_ms = selected
    assert ids == tuple(row.id for row in ready)
    assert end_ms - ready[0].start_ms == MIN_LIVE_WINDOW_MS


def test_live_splits_at_five_minutes_and_closes_short_tail() -> None:
    rows = candidates(11)
    selected = select_live_window(rows)
    assert selected is not None
    ids, end_ms = selected
    assert ids == tuple(row.id for row in rows[:10])
    assert end_ms - rows[0].start_ms == MAX_LIVE_WINDOW_MS
    assert select_live_window(rows[10:], closing=True) == ((rows[10].id,), rows[10].end_ms)


def test_closing_session_flushes_short_tail() -> None:
    rows = candidates(2)
    assert select_live_window(rows) is None
    selected = select_live_window(rows, closing=True)
    assert selected is not None
    ids, end_ms = selected
    assert ids == tuple(row.id for row in rows)
    assert end_ms == rows[-1].end_ms


def test_discontinuity_and_anchor_cap_release_a_short_window() -> None:
    first = WindowCandidate(uuid4(), 1, 0, 0, 30_000)
    skipped = WindowCandidate(uuid4(), 1, 2, 30_000, 60_000)
    selected = select_live_window([first, skipped])
    assert selected == ((first.id,), 30_000)

    bounded = candidates(4, 10_000)
    selected = select_live_window(bounded, limit=3)
    assert selected is not None
    ids, end_ms = selected
    assert ids == tuple(row.id for row in bounded[:3])
    assert end_ms == 30_000
    assert MAX_WINDOW_ANCHORS == 50
    with pytest.raises(ValueError, match="窗口大小"):
        select_live_window(bounded, limit=MAX_WINDOW_ANCHORS + 1)


def test_window_does_not_add_anchor_past_five_minutes() -> None:
    rows = candidates(4, 100_000)
    selected = select_live_window(rows)
    assert selected is not None
    ids, end_ms = selected
    assert len(ids) == 3
    assert end_ms - rows[0].start_ms == MAX_LIVE_WINDOW_MS


def test_late_arrival_holes_and_short_recording_gaps_do_not_split_cadence() -> None:
    base = candidates(7, 30_000)
    # 06:53:52 与 06:59:24 的逐字稿晚到和 15.776 秒断流都只是短暂空洞。
    shifted = [
        WindowCandidate(
            row.id,
            row.part_no,
            row.sequence_no,
            row.start_ms + (5_000 if row.sequence_no >= 2 else 0),
            row.end_ms + (5_000 if row.sequence_no >= 2 else 0),
            row.follows_previous if row.sequence_no != 2 else False,
        )
        for row in base
    ]
    selected = select_live_window(shifted)
    assert selected is not None
    ids, end_ms = selected
    assert ids == tuple(row.id for row in shifted)
    assert end_ms - shifted[0].start_ms == 215_000


def test_backfill_treats_already_cited_anchors_as_covered_not_as_a_gap() -> None:
    rows = candidates(12)
    # 旧时间轴已引用两侧及中间部分。补算不能把被过滤的旧锚点误判为断流，
    # 也不应重复引用它们；剩余锚点仍应按完整 3～5 分钟跨度成窗。
    used = {rows[0].id, rows[2].id, rows[4].id, rows[11].id}
    pending = unused_window_candidates(rows, used)
    selected = select_live_window(pending, closing=True)
    assert selected is not None
    ids, end_ms = selected
    assert ids == tuple(row.id for row in rows[1:11] if row.id not in used)
    assert used.isdisjoint(ids)
    assert end_ms - rows[1].start_ms == MAX_LIVE_WINDOW_MS


def test_backfill_still_stops_at_a_real_discontinuity() -> None:
    rows = candidates(8)
    rows[4] = WindowCandidate(
        rows[4].id,
        rows[4].part_no,
        rows[4].sequence_no,
        rows[4].start_ms + 40_000,
        rows[4].end_ms + 40_000,
    )
    pending = unused_window_candidates(rows, {rows[2].id})
    selected = select_live_window(pending, closing=True)
    assert selected is not None
    ids, _end = selected
    assert ids == (rows[0].id, rows[1].id, rows[3].id)


def test_short_active_session_does_not_emit_early_updates_but_closing_flushes_once() -> None:
    # 截图场次两次错误调用分别输入 15 和 6 个锚点，跨度约 85 秒和 32 秒。
    # 直播仍 ACTIVE/RECORDING 时两个短窗都不能发布；关场后才作为一个尾窗整体总结。
    rows = candidates(21, 5_652)
    assert select_live_window(rows[:15]) is None
    assert select_live_window(rows) is None
    selected = select_live_window(rows, closing=True)
    assert selected is not None
    ids, end_ms = selected
    assert ids == tuple(row.id for row in rows)
    assert end_ms == rows[-1].end_ms
