"""录像尾片只读诊断。"""

import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from finintel.db.models import RecordingRun
from finintel.recording.diagnostics import _diagnose

NAME = "video-000000.mkv"


def _run(root: Path) -> RecordingRun:
    run = RecordingRun(
        id=uuid4(),
        session_id=uuid4(),
        fence=1,
        state="INTERRUPTED",
        ended_at=datetime.now(UTC),
        process_info={"synthetic": True},
    )
    (root / run.id.hex).mkdir()
    return run


def test_prefix_and_unsealed(tmp_path: Path) -> None:
    run = _run(tmp_path)
    folder = tmp_path / run.id.hex
    video = folder / NAME
    video.write_bytes(b"abc")
    (folder / "video-000001.mkv").write_bytes(b"unknown")
    (folder / "hidden-name.mkv").write_bytes(b"ignored")
    run.process_info.update(
        sealed_videos=[{"name": NAME, "size": 3, "digest": hashlib.sha256(b"abc").hexdigest()}],
        tail_unverified=True,
    )
    findings = _diagnose(tmp_path, run)
    assert [(f.name, f.status) for f in findings] == [
        (NAME, "MATCH"),
        ("video-000001.mkv", "NO_DIGEST"),
        ("run", "PENDING"),
    ]
    video.write_bytes(b"xyz")
    assert _diagnose(tmp_path, run)[0].status == "CORRUPT"
    assert video.read_bytes() == b"xyz"
    video.unlink()
    assert _diagnose(tmp_path, run)[0].status == "MISSING"


def test_manifest_ownership_and_sanitization(tmp_path: Path) -> None:
    run = _run(tmp_path)
    folder = tmp_path / run.id.hex
    path = folder / "manifest.json"
    (folder / NAME).write_bytes(b"abc")
    video = {"name": NAME, "digest": hashlib.sha256(b"abc").hexdigest(), "size": 3}
    data = {
        "run": str(run.id),
        "session": str(run.session_id),
        "fence": run.fence,
        "videos": [video],
    }
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    assert _diagnose(tmp_path, run)[0].status == "NO_DIGEST"
    run.process_info["pending_final_sha256"] = hashlib.sha256(raw).hexdigest()
    assert [f.status for f in _diagnose(tmp_path, run)] == ["MATCH", "MATCH"]
    run.fence += 1
    assert _diagnose(tmp_path, run)[0].status == "CORRUPT"
    run.fence -= 1
    video["name"] = "../sensitive"
    raw = json.dumps(data).encode()
    path.write_bytes(raw)
    run.process_info["pending_final_sha256"] = hashlib.sha256(raw).hexdigest()
    result = _diagnose(tmp_path, run)
    assert result[0].status == "CORRUPT"
    assert "sensitive" not in str(result)


def test_unsafe_files(tmp_path: Path) -> None:
    run = _run(tmp_path)
    folder = tmp_path / run.id.hex
    target = tmp_path / "sensitive"
    target.write_bytes(b"abc")
    (folder / NAME).symlink_to(target)
    os.mkfifo(folder / "video-000001.mkv")
    os.link(target, folder / "video-000002.mkv")
    assert [f.status for f in _diagnose(tmp_path, run)] == ["UNSAFE"] * 3
    assert target.read_bytes() == b"abc"
    link = tmp_path / "linked"
    link.symlink_to(tmp_path, target_is_directory=True)
    assert _diagnose(link, run)[0].status in ("UNSAFE", "UNREADABLE")
