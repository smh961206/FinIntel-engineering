"""本机合成音频，覆盖停顿、噪声、无损切分和跨片时钟。"""

import math
from array import array
from uuid import uuid4

import pytest

from finintel.recording.audio import AudioSegment
from finintel.recording.speech import RATE, divide, pauses, speech_edges, split_points
from finintel.transcription.audio import AudioSegment as Sealed
from finintel.transcription.pause_alignment import align_clips, speech_times


def tone(seconds: int) -> bytes:
    return array("h", (int(9000 * math.sin(i * 0.2)) for i in range(RATE * seconds))).tobytes()


def test_pcm_clock() -> None:
    pcm = tone(4) + bytes(2 * RATE) + tone(4) + b"\x00\x00"
    quiet = pauses(pcm)
    points = split_points(len(pcm) // 2, quiet)
    assert len(points) == 3
    original = AudioSegment(uuid4(), 7, 1531, len(pcm) // 2, bytes(44) + pcm)
    a, b = divide(original, points, 11)
    assert a.wav[44:] + b.wav[44:] == pcm
    assert a.end_ms == b.start_ms
    assert b.end_ms == original.end_ms
    assert 6300 <= b.start_ms <= 6500
    assert (a.seq, b.seq) == (11, 12)
    for item in (a, b):
        Sealed.from_wav(
            item.wav,
            run_id=item.run_id,
            seq=item.seq,
            start_ms=item.start_ms,
            sample_count=item.sample_count,
        )
    for bad in ([0, 19, original.sample_count], [0, 0, original.sample_count], [0, 16000]):
        with pytest.raises(ValueError, match="分片"):
            divide(original, bad, 0)


def test_silence_and_continuous() -> None:
    for pcm in (bytes(2 * RATE), tone(4)):
        assert not pauses(pcm)
        assert not speech_edges(pcm)
    assert split_points(480000, [(0, 90000), (420000, 480000)]) == [0, 480000]
    points = speech_edges(bytes(16000) + tone(1) + bytes(16000) + tone(1))
    assert points == [500, 2000]
    close = speech_edges(bytes(16000) + tone(1) + bytes(6400) + tone(1))
    assert close == [500]


def test_alignment() -> None:
    clips = [("你好。", 100, 3000, [100]), ("", 3000, 4100, []), ("价值投资。", 4100, 6800, [200])]
    assert align_clips("你好！价值投资。", clips) == [[0, 1, 200, 3000], [3, 4, 4300, 6800]]
    assert not align_clips("其他稿件", clips)
    assert not speech_times("你好", 10, 1000, [1100])
    assert not speech_times("你好", 10, 1000, [20, 20])
    assert not speech_times("你好", 10, 1000, [False])
    words = speech_times("35.5元。下一句。", 10, 3000, [90, 1290])
    assert [(w.offset, w.start_ms) for w in words] == [(0, 100), (6, 1300)]
    assert not speech_times("你好。下一句。", 10, 1000, [10])
    assert not speech_times("你好，下一句。", 10, 3000, [90, 1290])
    commas = speech_times("先说，再说。收尾。", 10, 3000, [90, 1290])
    assert [(w.offset, w.start_ms) for w in commas] == [(0, 100), (6, 1300)]
    quoted = speech_times("他说：“开始。”第二句。", 10, 3000, [100, 1500])
    assert [(w.offset, w.start_ms) for w in quoted] == [(0, 110), (8, 1510)]
    english = speech_times("One. Two.", 10, 3000, [100, 1500])
    assert [(w.offset, w.start_ms) for w in english] == [(0, 110), (4, 1510)]
