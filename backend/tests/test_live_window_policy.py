from uuid import uuid4

import pytest

from finintel.timeline.live_window import (
    MAX_LIVE_WINDOW_MS,
    MAX_WINDOW_ANCHORS,
    MIN_LIVE_WINDOW_MS,
    WindowCandidate,
    select_live_window,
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
