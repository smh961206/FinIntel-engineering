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


@pytest.mark.parametrize(
    "change", ["packets", "payload", "empty", "missing", "extra", "order"]
)
def test_proof_refuses_content_drift(change):
    from finintel.recording.equivalence import Track

    original = [Track(123, "v", "a"), Track(234, "s", "b")]
    candidate = [Track(123, "v", "c"), Track(234, "s", "d")]
    tool.same_packets(original, candidate)
    if change == "packets":
        candidate[1] = Track(233, "s", "d")
    elif change == "payload":
        candidate[0] = Track(123, "other", "c")
    elif change == "empty":
        original[0] = candidate[0] = Track(0, "v", "a")
    elif change == "missing":
        candidate.pop()
    elif change == "extra":
        candidate.append(candidate[0])
    else:
        candidate.reverse()
    with pytest.raises(ValueError):
        tool.same_packets(original, candidate)


def test_four_ms_never_grants_reclaim():
    from finintel.recording.replicas import CoverageError, _coverage

    v = SimpleNamespace(name="video-000000.mkv", start_ms=0, end_ms=349561, size=10)
    data = {
        "segments": [
            [v.name, 0, 349561, 10],
            ["a", 0, 246000, 5],
            ["b", 246004, 349561, 5],
        ],
        "spool_sha256": ["a", "b"],
        "spool_gaps": [[246000, 246004]],
        "media_gap_validation": "VERIFIED",
        "media_gaps": [],
    }
    run = SimpleNamespace(
        process_info={"start_ms": 0, "last_end_ms": 349561, "media_gaps": []}
    )
    with pytest.raises(CoverageError, match="2 毫秒"):
        _coverage(data, (v,), run)
