"""直播原 MKV 的重复输入 DTS 只修复派生副本，不改原始证据。"""

import hashlib
import os
import subprocess
from pathlib import Path
from typing import BinaryIO, cast
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from finintel.recording import access, playback
from finintel.recording.access import media_directory
from finintel.recording.playback import _derive, _derive_ts


@pytest.mark.parametrize(
    ("derive", "relative"),
    [
        (_derive, "0123456789abcdef0123456789abcdef/video-000000.mkv"),
        (_derive, "0123456789abcdef0123456789abcdef/recovered-tail-000003.mkv"),
        (_derive_ts, "0123456789abcdef0123456789abcdef/video-000000.mkv"),
        (_derive_ts, "0123456789abcdef0123456789abcdef/recovered-tail-000003.mkv"),
    ],
)
def test_duplicate_source_dts_retries_only_derived_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, derive: object, relative: str
) -> None:
    raw = b"verified-source"
    source = tmp_path / relative
    source.parent.mkdir(parents=True)
    source.write_bytes(raw)
    blob = Mock()
    blob.relative_path = relative
    blob.size_bytes = len(raw)
    blob.sha256 = hashlib.sha256(raw).hexdigest()
    output = tmp_path / "derived.mp4"
    calls: list[list[str]] = []

    def run(command: list[str], **kwargs: object) -> None:
        calls.append(command)
        assert "input" not in kwargs
        assert cast(BinaryIO, kwargs["stdin"]).read() == raw
        assert kwargs["env"] == {"PATH": os.environ["PATH"]}
        assert command[command.index("-fs") + 1] == str(playback._OUTPUT_LIMIT)
        assert not Path(command[-1]).exists()
        if len(calls) == 1:
            Path(command[-1]).write_bytes(b"partial")
            raise subprocess.CalledProcessError(234, command)
        Path(command[-1]).write_bytes(b"derived")

    monkeypatch.setattr(subprocess, "run", run)
    derive(tmp_path, blob, output, 0)  # type: ignore[operator]
    assert len(calls) == 2
    assert "-fflags" not in calls[0]
    position = calls[1].index("-fflags")
    assert calls[1][position + 1] == "+igndts"
    assert calls[1].index("-protocol_whitelist") > position
    assert source.read_bytes() == raw


def test_audio_only_copies_only_audio_on_all_three_paths(tmp_path: Path) -> None:
    from finintel.recording.live_hls import _audio_part

    source = tmp_path / "0123456789abcdef0123456789abcdef/video-000000.mkv"
    source.parent.mkdir()
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "color=size=128x72:duration=1",
            "-f",
            "lavfi",
            "-i",
            "sine=duration=1",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            str(source),
        ],
        check=True,
        timeout=10,
    )
    raw = source.read_bytes()
    blob = Mock()
    blob.relative_path = str(source.relative_to(tmp_path))
    blob.size_bytes = len(raw)
    blob.sha256 = hashlib.sha256(raw).hexdigest()
    mp4, ts, live = (tmp_path / name for name in ("audio.mp4", "archive.ts", "live.ts"))
    _derive(tmp_path, blob, mp4, 0, True)
    _derive_ts(tmp_path, blob, ts, 0, True)
    video = tmp_path / "source.ts"
    _derive_ts(tmp_path, blob, video, 0)
    live.write_bytes(_audio_part(video.read_bytes()))
    for path in (mp4, ts, live, video):
        tracks = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "stream=codec_type",
                "-of",
                "csv=p=0",
                str(path),
            ],
            timeout=5,
        ).split()
        assert set(tracks) == ({b"video", b"audio"} if path == video else {b"audio"})
    assert source.read_bytes() == raw


@pytest.mark.parametrize("reason", ["digest", "size", "changed", "replaced", "output"])
def test_failed_clip_does_not_publish(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    source = tmp_path / "0123456789abcdef0123456789abcdef/video-000000.mkv"
    source.parent.mkdir()
    raw = b"immutable-original"
    source.write_bytes(raw)
    blob = Mock(
        relative_path=str(source.relative_to(tmp_path)),
        size_bytes=len(raw),
        sha256=hashlib.sha256(b"wrong" if reason == "digest" else raw).hexdigest(),
    )
    if reason == "size":
        monkeypatch.setattr(access, "MKV_LIMIT", len(raw) - 1)
    monkeypatch.setattr(playback, "_OUTPUT_LIMIT", 16)
    target = tmp_path / "served.ts"

    def run(command: list[str], **kwargs: object) -> None:
        assert reason not in ("digest", "size")
        assert cast(BinaryIO, kwargs["stdin"]).read() == raw
        with pytest.raises(BlockingIOError), media_directory(source.parent, exclusive=True):
            pytest.fail("派生期间不应取得独占目录锁")
        if reason == "changed":
            source.write_bytes(raw[::-1])
        if reason == "replaced":
            source.rename(source.with_suffix(".bak"))
            source.write_bytes(raw)
        Path(command[-1]).write_bytes(b"x" * (16 if reason == "output" else 8))

    monkeypatch.setattr(subprocess, "run", run)
    with pytest.raises(HTTPException) as failure:
        _derive_ts(tmp_path, blob, target, 0)
    assert failure.value.status_code == 409
    assert not target.exists()
    assert list(tmp_path.iterdir()) == [source.parent]
