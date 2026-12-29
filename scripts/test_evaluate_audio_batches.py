"""D09-03/04 使用模拟单调时钟，不触发录制、任务和费用。"""

import pytest
from evaluate_audio_batches import Batch, ClosedPiece, replay


def stream(n: int, step: int = 6000) -> list[ClosedPiece]:
    return [ClosedPiece(i * step, (i + 1) * step, (i + 1) * step) for i in range(n)]


@pytest.mark.parametrize("step", [6000, 8000])
def test_first_and_continuous_deadline(step: int) -> None:
    pieces = stream(10, step)
    batches = replay(pieces, until_ms=10 * step, final=True)
    assert batches[0] == Batch(0, 2, step * 2, "首批", None)
    assert batches[1].ready_ms == 3 * step + 24000
    assert batches[1].context_from == 0
    assert [i for b in batches for i in range(b.first, b.stop)] == list(range(10))
    for i in range(1, 11):
        now = pieces[i - 1].closed_ms
        current = replay(pieces[:i], until_ms=now)
        assert current == batches[: len(current)]


def test_no_successor_or_final_manifest_is_needed_for_a_closed_piece_timeout() -> None:
    assert replay([], until_ms=60000) == []
    assert replay(stream(1), until_ms=17999) == []
    assert replay(stream(1), until_ms=18000) == [Batch(0, 1, 18000, "超时", None)]
    assert replay(stream(3), until_ms=42000)[-1] == Batch(2, 3, 42000, "超时", 0)


def test_short_tail_and_gap_reset_context_even_after_emission() -> None:
    pieces = [*stream(2), ClosedPiece(13444, 14084, 15000)]
    assert replay(pieces, until_ms=15001, final=True)[-1] == Batch(2, 3, 15001, "尾批", None)
    assert replay(pieces[1:], until_ms=15001, final=True) == [
        Batch(0, 1, 15000, "断点", None),
        Batch(1, 2, 15001, "尾批", None),
    ]


@pytest.mark.parametrize("n", range(1, 13))
def test_fast_short_pieces_and_final_keep_every_sample(n: int) -> None:
    batches = replay(stream(n, 640), until_ms=n * 640, final=True)
    assert batches[-1].ready_ms == n * 640
    assert all(1 <= b.stop - b.first <= 5 for b in batches)
    assert [i for b in batches for i in range(b.first, b.stop)] == list(range(n))


@pytest.mark.parametrize(
    "bad",
    [ClosedPiece(5999, 7000, 7000), ClosedPiece(6000, 7000, 5000), ClosedPiece(6000, 7000, 8001)],
)
def test_invalid_timing(bad: ClosedPiece) -> None:
    with pytest.raises(ValueError, match=r"无效|重叠|倒退"):
        replay([*stream(1), bad], until_ms=8000)


@pytest.mark.parametrize(("step", "expected"), [(6000, 3), (8000, 4)])
def test_no_pause_first_latency_and_downstream_input_cost(step: int, expected: int) -> None:
    from finintel.recording.dispatch import _batches
    from finintel.recording.speech import split_points

    pieces = stream(10, step)
    current = _batches([(p.start_ms, p.end_ms, 188, "fixture") for p in pieces])
    trial = replay(pieces, until_ms=10 * step, final=True)

    def asr_inputs(ranges: list[tuple[int, int]]) -> int:
        return sum(
            len(split_points((pieces[j - 1].end_ms - pieces[i].start_ms) * 16, [])) - 1
            for i, j in ranges
        )

    assert asr_inputs(current) == 2
    assert asr_inputs([(b.first, b.stop) for b in trial]) == expected
    assert pieces[current[0][1] - 1].closed_ms - trial[0].ready_ms == 3 * step


@pytest.mark.parametrize(("step", "before", "after"), [(6000, 26, 21), (8000, 34, 26)])
def test_steady_wait_tradeoff(step: int, before: int, after: int) -> None:
    pieces = stream(100, step)
    original = replay(pieces, until_ms=100 * step, final=True)
    longer = replay(pieces, until_ms=100 * step, final=True, steady_wait_ms=25_000)
    assert (len(original), len(longer)) == (before, after)
    assert original[0] == longer[0] == Batch(0, 2, 2 * step, "首批", None)
    assert max(b.ready_ms - pieces[b.first].closed_ms for b in longer) <= 25_000
    assert [i for b in longer for i in range(b.first, b.stop)] == list(range(100))
    assert longer[-1].ready_ms == 100 * step


@pytest.mark.parametrize("lag", [999, 1000, 1001])
def test_fifth_piece_must_close_before_deadline(lag: int) -> None:
    rows = [*stream(6), ClosedPiece(36000, 42000, 42000 + lag)]
    result = replay(rows, until_ms=44000, final=True, steady_wait_ms=25000)
    if lag < 1000:
        assert result[1:] == [Batch(2, 7, 42000 + lag, "满批", 0)]
    else:
        assert result[1:] == [Batch(2, 6, 43000, "超时", 0), Batch(6, 7, 44000, "尾批", 1)]


def test_longer_wait_cannot_bridge_a_gap() -> None:
    trial = [*stream(3), ClosedPiece(19444, 20084, 21000)]
    result = replay(trial, until_ms=21500, final=True, steady_wait_ms=25000)
    assert result[1:] == [Batch(2, 3, 21000, "断点", 0), Batch(3, 4, 21500, "尾批", None)]
    with pytest.raises(ValueError, match="续批等待"):
        replay(trial, until_ms=21500, steady_wait_ms=0)
