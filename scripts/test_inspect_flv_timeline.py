"""仅使用小型合成 FLV 标签及临时分卷，不运行媒体处理程序。"""

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

import inspect_flv_timeline as inspect
import pytest
from finintel.recording.flv_continuity import FlvContinuityError, with_timestamp
from finintel.recording.flv_timeline import MAX_TAG_SIZE
from finintel.recording.input_journal import INPUT_MANIFEST, INPUT_NAME, InputEvidence, part_name

HEADER = b"FLV\x01\x05\0\0\0\x09\0\0\0\0"
PRIVATE = "fixture-private-value"


def tag(kind: int, at: int, payload: bytes) -> bytes:
    header = bytes([kind]) + len(payload).to_bytes(3, "big") + bytes(7)
    return with_timestamp(header + payload + (len(payload) + 11).to_bytes(4, "big"), at)


def video(at: int, cts: int = 0, payload: bytes = b"x") -> bytes:
    return tag(9, at, b"\x17\x01" + cts.to_bytes(3, "big", signed=True) + payload)


def fixture(folder: Path, *parts: bytes) -> InputEvidence:
    for i, part in enumerate(parts):
        (folder / part_name(i)).write_bytes(part)
    sizes = tuple(map(len, parts)) if len(parts) > 1 else ()
    raw = b"".join(parts)
    digest = hashlib.sha256(raw).hexdigest()
    marker = json.dumps(
        {
            "run": PRIVATE,
            "session": "session-fixture",
            "fence": 2,
            "name": INPUT_NAME,
            "size": len(raw),
            "sha256": digest,
            **({"parts": sizes} if sizes else {}),
        }
    ).encode()
    (folder / INPUT_MANIFEST).write_bytes(marker)
    return InputEvidence(len(raw), digest, hashlib.sha256(marker).hexdigest(), parts=sizes)


def scan(folder: Path, evidence: InputEvidence) -> dict[str, object]:
    result = inspect.inspect_timeline(
        folder, run=PRIVATE, session="session-fixture", fence=2, evidence=evidence
    )
    safe = json.dumps(result)
    for secret in (PRIVATE, "session-fixture", str(folder), INPUT_NAME, evidence.digest):
        assert secret not in safe
    return result


def test_split_and_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    raw = HEADER + video(1500) + video(1461)
    evidence = fixture(tmp_path, raw[:5], raw[5:31], raw[31:])
    monkeypatch.setattr(inspect, "READ_SIZE", 1)
    before = {p: p.read_bytes() for p in tmp_path.iterdir()}
    report = scan(tmp_path, evidence)
    assert report == {
        "status": "OK",
        "tags": 2,
        "adjusted_tags": 1,
        "rebased_epochs": 0,
        "duplicate_tags": 0,
    }
    assert before == {p: p.read_bytes() for p in tmp_path.iterdir()}


@pytest.mark.parametrize(("dts", "cts", "delta"), [(1460, 0, 41), (1510, -41, 0)])
def test_first_adjustment_failure(tmp_path: Path, dts: int, cts: int, delta: int) -> None:
    prefix = HEADER + video(1500)
    report = scan(tmp_path, fixture(tmp_path, prefix, video(dts, cts, PRIVATE.encode()) + video(0)))
    assert report["status"] == "REJECTED"
    assert report["reason"] == "ADJUST_LIMIT"
    assert report["tag_no"] == 2
    assert report["trigger"] == {"tag_no": 2, "offset": len(prefix)}
    assert report["offset"] == len(prefix)
    assert report["previous_video_dts_ms"] == 1500
    assert report["dts_ms"] == dts
    assert report["pts_ms"] == dts + cts
    assert report["dts_adjust_ms"] == delta
    assert report["pts_adjust_ms"] == 41


def test_empty_avc_label_uses_production_rule(tmp_path: Path) -> None:
    report = scan(tmp_path, fixture(tmp_path, HEADER + video(1500) + video(0, payload=b"")))
    assert report["reason"] == "ADJUST_LIMIT"
    assert report["has_payload"] is False


def test_presentation_collision(tmp_path: Path) -> None:
    # 第一个视频包占用 1500 ms。第二个包先从 1460 提到 DTS，再跳过已占用的 PTS。
    raw = HEADER + video(1400, 100) + video(1500, -40)
    report = scan(tmp_path, fixture(tmp_path, raw))
    assert report["reason"] == "ADJUST_LIMIT"
    assert report["dts_adjust_ms"] == 0
    assert report["pts_adjust_ms"] == 41


def test_complete_replay_and_partial_match_at_eof(tmp_path: Path) -> None:
    group = video(1000) + tag(8, 1005, b"\xaf\x01a") + video(1055) + tag(8, 1060, b"\xaf\x01b")
    marker = tag(18, 0, b"meta")
    report = scan(tmp_path, fixture(tmp_path, HEADER + group, marker + group, marker + video(1000)))
    assert report["status"] == "OK"
    assert report["tags"] == 11
    assert report["duplicate_tags"] == 4
    assert report["rebased_epochs"] == 1


@pytest.mark.parametrize(("suffix", "stage"), [(b"", "finish"), (video(2200), "feed")])
def test_deferred_rejection_location(tmp_path: Path, suffix: bytes, stage: str) -> None:
    group = video(1000) + tag(8, 1005, b"\xaf\x01a") + video(2099) + tag(8, 2110, b"\xaf\x01b")
    prefix = HEADER + group + tag(18, 0, b"meta")
    report = scan(tmp_path, fixture(tmp_path, prefix, video(1000) + suffix))
    assert report["reason"] == "ADJUST_LIMIT"
    assert report["stage"] == stage
    assert report["candidate_start"] == {"tag_no": 6, "offset": len(prefix)}
    assert report["offset"] == len(prefix)
    assert report["tag_no"] == 6
    assert report["trigger"] == {
        "offset": len(prefix) + len(video(1000)),
        "tag_no": 7 if suffix else None,
    }
    assert report["metadata_boundary"] is True
    assert report["dts_adjust_ms"] == 1100


@pytest.mark.parametrize(
    ("raw", "reason", "offset"),
    [
        (b"x" * len(HEADER), "INVALID_HEADER", 0),
        (
            HEADER + b"\x09" + (MAX_TAG_SIZE + 1).to_bytes(3, "big") + bytes(7),
            "TAG_TOO_LARGE",
            len(HEADER),
        ),
        (HEADER + video(0)[:-1] + b"\0", "INVALID_TAG_LENGTH", len(HEADER)),
        (HEADER + video(0xFFFFFFFF) * 2, "TIMESTAMP_OVERFLOW", len(HEADER + video(0))),
    ],
)
def test_known_errors(tmp_path: Path, raw: bytes, reason: str, offset: int) -> None:
    report = scan(tmp_path, fixture(tmp_path, raw))
    assert report["status"] == "REJECTED"
    assert report["reason"] == reason
    assert report["offset"] == offset


@pytest.mark.parametrize("length", [1, 10, 12, 20])
def test_truncated_tag(tmp_path: Path, length: int) -> None:
    prefix = HEADER + video(0)
    report = scan(tmp_path, fixture(tmp_path, prefix + video(1)[:length]))
    assert report == {
        "status": "TRUNCATED",
        "tag_no": 2,
        "offset": len(prefix),
        "trailing_bytes": length,
    }


def test_truncated_header(tmp_path: Path) -> None:
    report = scan(tmp_path, fixture(tmp_path, HEADER[:9]))
    assert report == {"status": "TRUNCATED", "tag_no": None, "offset": 0, "trailing_bytes": 9}


@pytest.mark.parametrize("change", ["body", "marker", "owner", "size", "format"])
def test_verify_before_scan(tmp_path: Path, change: str) -> None:
    evidence = fixture(tmp_path, HEADER, video(1500))
    if change == "body":
        (tmp_path / part_name(1)).write_bytes(video(1501))
    if change == "marker":
        (tmp_path / INPUT_MANIFEST).write_bytes(PRIVATE.encode())
    if change == "owner":
        marker = tmp_path / INPUT_MANIFEST
        marker.write_bytes(marker.read_bytes().replace(PRIVATE.encode(), b"other-run"))
        evidence = replace(
            evidence, manifest_digest=hashlib.sha256(marker.read_bytes()).hexdigest()
        )
    if change == "size":
        evidence = replace(evidence, size=evidence.size + 1)
    if change == "format":
        evidence = replace(evidence, media_format="mp4")
    with patch.object(inspect, "_Trace", side_effect=AssertionError):
        expected = "UNSUPPORTED_FORMAT" if change == "format" else "INVALID_EVIDENCE"
        assert scan(tmp_path, evidence) == {"status": expected}


@pytest.mark.parametrize("name", [INPUT_NAME, INPUT_MANIFEST, part_name(1)])
@pytest.mark.parametrize("symlink", [False, True])
def test_refuse_links(tmp_path: Path, name: str, symlink: bool) -> None:
    evidence = fixture(tmp_path, HEADER, video(0))
    target = tmp_path / name
    other = tmp_path / PRIVATE
    if symlink:
        target.rename(other)
        target.symlink_to(other)
    else:
        other.hardlink_to(target)
    assert scan(tmp_path, evidence) == {"status": "INVALID_EVIDENCE"}


def test_replaced_after_read(tmp_path: Path) -> None:
    evidence = fixture(tmp_path, HEADER + video(0))

    def swap() -> bytes:
        path = tmp_path / INPUT_NAME
        copy = tmp_path / PRIVATE
        copy.write_bytes(path.read_bytes())
        copy.replace(path)
        return b""

    with patch.object(inspect._Trace, "finish", side_effect=swap):
        assert scan(tmp_path, evidence) == {"status": "INVALID_EVIDENCE"}


def test_no_arbitrary_errors(tmp_path: Path) -> None:
    evidence = fixture(tmp_path, HEADER + video(0))
    with patch.object(inspect._Trace, "feed", side_effect=FlvContinuityError(PRIVATE)):
        assert scan(tmp_path, evidence)["reason"] == "OTHER"
    with patch.object(inspect._Trace, "feed", side_effect=OSError(PRIVATE)):
        assert scan(tmp_path, evidence) == {"status": "READ_ERROR"}
