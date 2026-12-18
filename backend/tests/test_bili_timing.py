from datetime import UTC, datetime, timedelta

import pytest

from finintel.recording.bili_timing import Window


def test_repeated_samples_and_confirmation_boundary() -> None:
    window = Window()
    start = datetime.now(UTC)
    for seconds in (0, 0, 60, 60):
        window.sample(start, start + timedelta(seconds=seconds))
    assert window.samples == 2
    with pytest.raises(ValueError, match="不足"):
        window.seconds(start + timedelta(seconds=119))
    assert window.seconds(start + timedelta(seconds=120)) == 120


def test_gap_or_missed_start_cannot_prove_confirmation() -> None:
    window = Window()
    start = datetime.now(UTC)
    window.sample(start, start + timedelta(seconds=60))
    assert window.seconds(start + timedelta(seconds=120)) is None
    window.sample(start, start)
    assert window.seconds(start + timedelta(seconds=120)) is None
    with pytest.raises(ValueError, match="间隔"):
        window.sample(start, start + timedelta(seconds=76))


def test_new_offline_window_discards_earlier_samples() -> None:
    window = Window()
    start = datetime.now(UTC)
    window.sample(start, start)
    later = start + timedelta(seconds=121)
    window.sample(later, later)
    assert window.samples == 1
    window.sample(later, later + timedelta(seconds=60))
    assert window.seconds(later + timedelta(seconds=122)) == 122
