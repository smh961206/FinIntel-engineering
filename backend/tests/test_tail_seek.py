"""按合成 MKV 自身视频起点抽检。"""

import subprocess
from pathlib import Path
from unittest.mock import patch

import pytest

from finintel.recording import diagnostics
from finintel.recording.diagnostics import TailDiagnostics, _diagnose
from test_tail_decode import NAME, _seed


@pytest.fixture(scope="module")
def video() -> bytes:
    return subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=5:duration=1",
            "-vf",
            "setpts=PTS+5/TB",
            "-threads",
            "1",
            "-c:v",
            "libx264",
            "-f",
            "matroska",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
        timeout=10,
    ).stdout


@pytest.mark.parametrize("offset", [0, 799, 800, 801, 1200])
def test_video_pts(tmp_path: Path, video: bytes, offset: int) -> None:
    run = _seed(tmp_path, video)
    findings = _diagnose(tmp_path, run, seek_ms=offset)
    finding = findings[0]
    assert finding.seek == ("FOUND" if offset <= 800 else "NO_FRAME")
    assert finding.decode == "NOT_RUN"
    assert finding.seek_ms == offset
    report = TailDiagnostics(run_id=run.id, state=run.state, findings=findings)
    assert report.needs_review == (offset > 800)


def test_limits(tmp_path: Path, video: bytes) -> None:
    run = _seed(tmp_path, video)
    with pytest.raises(ValueError, match="偏移"):
        _diagnose(tmp_path, run, seek_ms=-1)
    with pytest.raises(ValueError, match="完整解码"):
        _diagnose(tmp_path, run, seek_ms=0, decode=True)
    with patch.object(diagnostics, "_PER_CLIP_SECONDS", 0.000001):
        assert _diagnose(tmp_path, run, seek_ms=0)[0].seek == "TIMEOUT"
    (tmp_path / run.id.hex / NAME).write_bytes(b"x" + video[1:])
    with patch.object(diagnostics, "_seek") as seek:
        finding = _diagnose(tmp_path, run, seek_ms=0)[0]
        assert finding.status == "CORRUPT"
        assert finding.seek == "NOT_RUN"
        seek.assert_not_called()
