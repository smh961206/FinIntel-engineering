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
        process_info={
            "stop_error_stage": "CAPTURE",
            "stop_error_errno": 1,
            "stop_error_type": "PermissionError",
            "continuous": True,
            "synthetic": False,
            "start_ms": 0,
            "tail_unverified": True,
            "media_validation_state": "PARTIAL",
            "independent_video_recovery": {"x": 1},
            "hls_tail": [[1, 2, 3, "digest"]] * 4,
        },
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


def test_sealed_windows_and_split_dispatch():
    records = [(i * 6000, (i + 1) * 6000, 100, "digest") for i in range(59)]
    records[-1] = (348000, 349561, 100, "digest")
    with pytest.raises(ValueError, match="boundary"):
        tool.check_boundaries(records)
    records[41] = (246004, 252000, 100, "digest")
    tool.check_boundaries(records)
    assert len(tool._batches(records)) == 13
    for i, offset in ((41, 3), (41, 5), (42, 1), (40, -1)):
        bad = records.copy()
        bad[i] = (i * 6000 + offset, (i + 1) * 6000, 100, "digest")
        with pytest.raises(ValueError, match="boundary"):
            tool.check_boundaries(bad)
    with pytest.raises(ValueError, match="extent"):
        tool.check_boundaries(records[:-1])
