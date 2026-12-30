"""限定场次与冲突保护。"""

import hashlib
from types import SimpleNamespace
from uuid import uuid4

import pytest
import recover_interrupted_manifest as tool


@pytest.fixture
def run(monkeypatch):
    sid = uuid4()
    monkeypatch.setattr(tool, "SCOPE", hashlib.sha256(str(sid).encode()).hexdigest())
    return SimpleNamespace(
        session_id=sid,
        run_no=1,
        state="INTERRUPTED",
        ended_at=True,
        process_info=dict(
            stop_error_stage="CAPTURE",
            stop_error_errno=1,
            stop_error_type="PermissionError",
            continuous=True,
            synthetic=False,
            start_ms=0,
            tail_unverified=True,
            media_validation_state="PARTIAL",
            independent_video_recovery={"x": 1},
            hls_tail=[[1, 2, 3, "digest"]] * 4,
        ),
    )


def test_refuse_other_scope(run):
    tool.eligible(run)
    run.session_id = uuid4()
    with pytest.raises(ValueError, match="scope"):
        tool.eligible(run)


@pytest.mark.parametrize(
    "change",
    [
        {"stop_error_errno": 13},
        {"stop_error_stage": "FINALIZE"},
        {"tail_unverified": False},
        {"synthetic": True},
        {"manual_stop": True},
        {"audio_batches": 1},
        {"gaps": [{}]},
        {"manifest": "manifest.json"},
        {"hls_tail": []},
        {"audio_dispatch_complete": False},
        {"independent_video_recovery": None},
        {"input_capture": {}},
        {"deferred_archive": {}},
    ],
)
def test_reject_conflict(run, change):
    run.process_info.update(change)
    with pytest.raises(ValueError):
        tool.eligible(run)


def test_exclusive_publish(tmp_path):
    tool.publish(tmp_path, "manifest.json", {"x": 1})
    tool.publish(tmp_path, "manifest.json", {"x": 1})
    with pytest.raises(ValueError, match="conflict"):
        tool.publish(tmp_path, "manifest.json", {"x": 2})
    (tmp_path / "alias").symlink_to("manifest.json")
    with pytest.raises(ValueError, match="symlink"):
        tool.publish(tmp_path, "alias", {"x": 1})
    assert (tmp_path / "manifest.json").read_bytes() == b'{"x":1}'
