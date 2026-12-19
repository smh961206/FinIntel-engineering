"""直播原 MKV 的重复输入 DTS 只修复派生副本，不改原始证据。"""

import hashlib
import subprocess
from pathlib import Path
from unittest.mock import Mock

import pytest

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
        if len(calls) == 1:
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
