"""关场尾音只追加能与封存片逐包对齐的样本。"""

import json
import subprocess
from dataclasses import replace
from datetime import UTC, datetime
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from finintel.db.models import RecordingRun
from finintel.recording.archive_audio import Track, _track, extract_tail, match_tail
from finintel.recording.audio_status import audio_dispatch_confirmed
from finintel.recording.dispatch import _packet_clock, _verified_clock
from finintel.recording.flv_retry import RecordingBusy
from finintel.recording.reconcile import _same_recovery_evidence


def media() -> tuple[bytes, bytes]:
    def encode(*args: str, data: bytes = b"") -> bytes:
        return subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-threads", "1", *args, "pipe:1"],
            input=data,
            capture_output=True,
            check=True,
            timeout=8,
        ).stdout

    flv = encode(
        "-f", "lavfi", "-i", "sine=sample_rate=44100:duration=3", "-c:a", "aac", "-f", "flv"
    )
    mkv = encode("-f", "flv", "-i", "pipe:0", "-c:a", "copy", "-f", "matroska", data=flv)
    prefix = encode(
        "-f", "flv", "-i", "pipe:0", "-c:a", "copy", "-t", "1.4", "-f", "mpegts", data=flv
    )
    return prefix, mkv


def test_real_packets_and_retry() -> None:
    prefix, mkv = media()
    clock = _packet_clock((prefix,))
    with patch(
        "finintel.recording.dispatch._packet_clock", side_effect=[ValueError(), clock]
    ) as parse:
        assert _verified_clock((prefix,)) == clock
        assert parse.call_count == 2
    with patch(
        "finintel.recording.dispatch._packet_clock", side_effect=ValueError("时钟")
    ) as parse:
        with pytest.raises(ValueError, match="时钟"):
            _verified_clock((prefix,))
        assert parse.call_count == 2
    out = extract_tail(uuid4(), 1, 1420, 3200, clock.end, prefix, mkv, check_idle=lambda: None)
    assert out
    assert out.packets > 60
    assert out.audio.start_ms == 1420
    assert out.audio.end_ms < 3200
    assert abs(out.audio.sample_count - out.packets * 1024 * 16000 / 44100) < 1.1
    assert any(out.audio.wav[44:])
    with pytest.raises(ValueError, match="超出录像"):
        extract_tail(uuid4(), 1, 1420, 1500, clock.end, prefix, mkv, check_idle=lambda: None)


def test_matroska_first_packet_needs_matching_decoded_frame() -> None:
    stream = dict(
        codec_name="aac", profile="LC", sample_rate="44100", channels=1, time_base="1/1000"
    )
    packets = [dict(pts=0, flags="K"), dict(pts=23, flags="K", duration=23)]
    probe = json.dumps(dict(streams=[stream], packets=packets)).encode()
    hashes = (b"0,0,0,0,0," + b"a" * 64 + b"\n") * 2
    with patch("finintel.recording.archive_audio._run") as run:
        run.side_effect = [probe, b'{"frames":[{"pts":0,"nb_samples":1024}]}', hashes]
        assert len(_track("matroska", b"").points) == 2
        for bad in (
            b'{"frames":[]}',
            b'{"frames":[{"pts":1,"nb_samples":1024}]}',
            b'{"frames":[{"pts":0,"nb_samples":512}]}',
        ):
            run.side_effect = [probe, bad]
            with pytest.raises(ValueError, match="首帧"):
                _track("matroska", b"")
        for invalid in (
            [packets[0]],
            [packets[0], dict(pts=40, flags="K", duration=23)],
            [dict(pts=0, flags="K", duration=23), dict(pts=23, flags="K")],
        ):
            run.side_effect = [json.dumps(dict(streams=[stream], packets=invalid)).encode()]
            with pytest.raises(ValueError, match="时长缺失"):
                _track("matroska", b"")


def test_busy_no_probe() -> None:
    def fail() -> None:
        raise RecordingBusy

    with pytest.raises(RecordingBusy), patch("subprocess.run", side_effect=AssertionError):
        extract_tail(uuid4(), 0, 0, 20, Fraction(1), b"", b"", check_idle=fail)


def track(ids: str) -> Track:
    return Track(48000, 2, tuple(Fraction(i * 1024, 48000) for i in range(len(ids))), tuple(ids))


def test_unique_and_contiguous() -> None:
    a = track("abc")
    edge = 3 * a.frame
    assert match_tail(a, track("xxabcde"), edge) == 5
    for other in (
        track("abcabc"),
        track("xyz"),
        replace(track("abc"), channels=1),
        replace(track("abcd"), points=(*a.points, edge + 1)),
    ):
        with pytest.raises(ValueError, match=r"接头|唯一"):
            match_tail(a, other, edge)
    with pytest.raises(ValueError, match="包终点"):
        match_tail(a, track("abcd"), edge - 1)


def test_review_evidence_and_late_video() -> None:
    digest = "d" * 64
    original = {"manifest_sha256": digest, "last_end_ms": 1200}
    info = {**original, "audio_dispatch_sha256": digest, "audio_dispatch_complete": True}
    assert audio_dispatch_confirmed(info)
    details = {
        "state": "PENDING",
        "end_ms": 1200,
        "manifest": digest,
        "audio_end_ms": 1190,
        "skipped": [],
    }
    staged = {**info, "audio_review_v1": details}
    assert not audio_dispatch_confirmed(staged)
    closed = RecordingRun(state="INTERRUPTED", ended_at=datetime.now(UTC), process_info=original)
    assert _same_recovery_evidence(closed, RecordingRun(process_info=staged))
    assert not _same_recovery_evidence(
        closed, RecordingRun(process_info={**staged, "last_end_ms": 1300})
    )
    for state in ("CHECKED", "APPENDED", "UNVERIFIED", "FROZEN", "SUPERSEDED"):
        final = {**info, "audio_review_v1": {**details, "state": state}}
        assert audio_dispatch_confirmed(final)
        assert not audio_dispatch_confirmed({**final, "recovered_video_end_ms": 4400})
        assert not _same_recovery_evidence(closed, RecordingRun(process_info=final))


def test_isolate_only_verified_middle_spool(tmp_path: Path) -> None:
    from finintel.recording.dispatch import PacketClock, PacketJump, _isolated_spool

    rows = [(n * 1000, (n + 1) * 1000, 188, "a" * 64) for n in range(3)]
    a = PacketClock(Fraction(0), Fraction(1), Fraction(1))
    b = PacketClock(Fraction(2), Fraction(1), Fraction(3))
    both = PacketClock(Fraction(0), Fraction(2), Fraction(3), (PacketJump(44, 1000, Fraction(1)),))

    def read(folder: Path, index: int, records: object) -> tuple[bytes, ...]:
        if index == 6:
            raise FileNotFoundError
        return (bytes([index]),)

    with (
        patch("finintel.recording.dispatch._read", side_effect=read),
        patch(
            "finintel.recording.dispatch._packet_clock",
            side_effect=[a, b, both] * 2 + [a, b, replace(both, jumps=())],
        ),
    ):
        result = _isolated_spool(tmp_path, 5, rows, None)
        assert result == ((bytes([5]), bytes([7])), both, 6)
        assert _isolated_spool(tmp_path, 5, rows, {"excluded_spool": 6}) == result
        with pytest.raises(ValueError, match="采样边界"):
            _isolated_spool(tmp_path, 5, rows, None)
        with pytest.raises(ValueError, match="封存范围"):
            _isolated_spool(tmp_path, 5, rows, {"points": [0, 16]})
        with pytest.raises(FileNotFoundError):
            _isolated_spool(tmp_path, 6, rows, None)


def test_adjacent_packets_require_one_continuous_join() -> None:
    source = track("abc")
    edge = 3 * source.frame
    whole = track("xabcdef")
    for boundary in (2, 4):
        prior = replace(whole, points=whole.points[:boundary], hashes=whole.hashes[:boundary])
        last = replace(whole, points=whole.points[boundary:], hashes=whole.hashes[boundary:])
        assert match_tail(source, last, edge, previous=prior) == 4 - boundary
        with pytest.raises(ValueError, match="时间跳变"):
            match_tail(
                source,
                replace(last, points=tuple(p + 1 for p in last.points)),
                edge,
                previous=prior,
            )
        with pytest.raises(ValueError, match="跨片编码"):
            match_tail(source, last, edge, previous=replace(prior, channels=1))
    with pytest.raises(ValueError, match="早于末片"):
        match_tail(source, track("ef"), edge, previous=track("abcd"))
    with pytest.raises(ValueError, match="唯一"):
        match_tail(source, track("abc"), edge, previous=track("abc"))
