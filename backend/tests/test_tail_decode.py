"""真实 Matroska 音视频解码与只读拒绝路径。"""

import hashlib
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import pytest

from finintel.db.models import RecordingRun
from finintel.recording import diagnostics
from finintel.recording.diagnostics import TailDiagnostics, _diagnose

NAME = "video-000000.mkv"


@pytest.fixture(scope="module")
def clip() -> bytes:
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
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=16000:duration=1",
            "-threads",
            "1",
            "-c:v",
            "libx264",
            "-c:a",
            "aac",
            "-f",
            "matroska",
            "pipe:1",
        ],
        check=True,
        capture_output=True,
        timeout=10,
    ).stdout


def _seed(root: Path, raw: bytes) -> RecordingRun:
    video = {"name": NAME, "size": len(raw), "digest": hashlib.sha256(raw).hexdigest()}
    run = RecordingRun(
        id=uuid4(),
        session_id=uuid4(),
        fence=1,
        state="RECONNECT_WAIT",
        ended_at=datetime.now(UTC),
        process_info={"synthetic": True, "sealed_videos": [video]},
    )
    folder = root / run.id.hex
    folder.mkdir()
    (folder / NAME).write_bytes(raw)
    return run


@pytest.mark.parametrize("valid", [True, False])
def test_trusted_bytes(tmp_path: Path, clip: bytes, valid: bool) -> None:
    raw = clip if valid else b"not a matroska file"
    run = _seed(tmp_path, raw)
    assert _diagnose(tmp_path, run)[0].decode == "NOT_RUN"
    findings = _diagnose(tmp_path, run, decode=True)
    assert findings[0].status == "MATCH"
    assert findings[0].decode == ("DECODED" if valid else "FAILED")
    report = TailDiagnostics(run_id=run.id, state=run.state, findings=findings)
    assert report.needs_review != valid
    assert (tmp_path / run.id.hex / NAME).read_bytes() == raw


def test_reject_before_launch(tmp_path: Path, clip: bytes) -> None:
    run = _seed(tmp_path, clip)
    folder = tmp_path / run.id.hex
    (folder / NAME).write_bytes(b"x" + clip[1:])
    (folder / "video-000001.mkv").write_bytes(clip)
    (folder / "video-000002.mkv").symlink_to(folder / NAME)
    with patch.object(diagnostics, "_decode") as decode:
        findings = _diagnose(tmp_path, run, decode=True)
        assert [f.status for f in findings] == ["CORRUPT", "NO_DIGEST", "UNSAFE"]
        decode.assert_not_called()


def test_limits_and_timeout(tmp_path: Path, clip: bytes) -> None:
    run = _seed(tmp_path, clip)
    with patch.object(diagnostics, "_DECODE_BYTES", 1):
        assert _diagnose(tmp_path, run, decode=True)[0].decode == "LIMIT"
    with patch.object(diagnostics, "_PER_CLIP_SECONDS", 0.000001):
        assert _diagnose(tmp_path, run, decode=True)[0].decode == "TIMEOUT"
    with patch.object(subprocess, "run", side_effect=FileNotFoundError):
        assert _diagnose(tmp_path, run, decode=True)[0].decode == "UNAVAILABLE"


def test_replacement_during_decode(tmp_path: Path, clip: bytes) -> None:
    run = _seed(tmp_path, clip)
    video = tmp_path / run.id.hex / NAME
    replacement = tmp_path / "new"
    replacement.write_bytes(b"replacement")
    decode = diagnostics._decode

    def swap(raw: bytearray, deadline: float) -> diagnostics.DecodeStatus:
        replacement.replace(video)
        assert raw == clip
        return decode(raw, deadline)

    with patch.object(diagnostics, "_decode", side_effect=swap):
        finding = _diagnose(tmp_path, run, decode=True)[0]
    assert finding.status == "PENDING"
    assert finding.decode == "NOT_RUN"
