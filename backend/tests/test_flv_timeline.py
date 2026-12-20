"""源媒体回放时间戳可以安全续接，原始编码负载和原始观测保持可核验。"""

import pytest

from finintel.recording.flv_continuity import FlvContinuityError, timestamp, with_timestamp
from finintel.recording.flv_timeline import FlvTimeline

HEADER = b"FLV\x01\x05\x00\x00\x00\x09\x00\x00\x00\x00"


def label(kind: int, stamp: int, body: bytes) -> bytes:
    header = bytes([kind]) + len(body).to_bytes(3, "big") + bytes(7)
    return with_timestamp(header + body + (len(body) + 11).to_bytes(4, "big"), stamp)


def test_metadata_keyframe_rewind_rebases_both_tracks_and_preserves_payload() -> None:
    tags = [
        label(9, 1000, b"\x17\x01\x00\x00\x00first"),
        label(9, 1500, b"\x27\x01\x00\x00\x00last"),
        label(8, 1542, b"\xaf\x01audio"),
        label(18, 0, b"metadata"),
        label(9, 1006, b"\x17\x01\x00\x00\x00replay"),
        label(8, 1040, b"\xaf\x01replay-audio"),
        label(9, 1060, b"\x27\x01\x00\x00\x00next"),
    ]
    source = HEADER + b"".join(tags)
    observed = FlvTimeline(repair=False)
    observed.feed(source)
    assert observed.elapsed_ms == 542
    repaired = FlvTimeline(repair=True)
    output = b"".join(repaired.feed(source[i : i + 7]) for i in range(0, len(source), 7))
    assert len(output) == len(source)
    assert repaired.rebased_epochs == 1
    assert repaired.adjusted == 3
    offset = len(HEADER)
    for original, expected in zip(tags, (1000, 1500, 1542, 0, 1543, 1577, 1597), strict=True):
        result = output[offset : offset + len(original)]
        assert timestamp(result) == expected
        assert result[11:] == original[11:]
        offset += len(original)
    assert not repaired.buffer


def test_unmarked_or_large_rewind_does_not_guess_source_timeline() -> None:
    for separator, rewind in ((b"", 1006), (label(18, 0, b"meta"), 1)):
        normalizer = FlvTimeline(repair=True)
        with pytest.raises(FlvContinuityError, match="修整超限"):
            normalizer.feed(
                HEADER
                + label(9, 1500, b"\x17\x01\x00\x00\x00first")
                + separator
                + label(9, rewind, b"\x17\x01\x00\x00\x00rewind")
            )
