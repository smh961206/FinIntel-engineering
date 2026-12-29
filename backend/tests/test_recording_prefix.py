"""只核验已提交的合成前缀。"""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.db.models import RecordingRun
from finintel.recording.lease import Ticket
from finintel.recording.live_hls import LiveWindow, Snapshot, render
from finintel.recording.reconcile import _same_recovery_evidence, verify_prefix
from finintel.recording.rolling import RollingIndex
from finintel.recording.supervisor import _sealed


def test_only_matching_audio_confirmation_can_arrive_during_video_recovery() -> None:
    info = {"manifest_sha256": "a" * 64, "audio_unverified_batches": [0, 2, 16]}
    confirmed = {
        **info,
        "audio_dispatch_complete": True,
        "audio_dispatch_sha256": info["manifest_sha256"],
    }
    snapshot = RecordingRun(state="INTERRUPTED", ended_at=datetime.now(UTC), process_info=info)
    current = RecordingRun(process_info=confirmed)
    assert _same_recovery_evidence(snapshot, current)
    changes: tuple[dict[str, object], ...] = (
        {"audio_dispatch_complete": 1},
        {"audio_dispatch_sha256": "b" * 64},
        {"manifest_sha256": "b" * 64, "audio_dispatch_sha256": "b" * 64},
        {"sealed_videos": []},
        {"audio_unverified_batches": []},
        {"manual_stop": True},
    )
    for change in changes:
        assert not _same_recovery_evidence(snapshot, RecordingRun(process_info=confirmed | change))
    snapshot.process_info = {**info, "audio_dispatch_sha256": "stale"}
    assert not _same_recovery_evidence(snapshot, current)
    snapshot.process_info = info
    snapshot.ended_at = None
    assert not _same_recovery_evidence(snapshot, current)


def test_no_checkpoint(tmp_path: Path) -> None:
    run = RecordingRun(process_info={"synthetic": True})
    assert verify_prefix(tmp_path, run) == "FAILED"
    run.process_info["manifest"] = "manifest.json"
    with pytest.raises(ValueError, match="不全"):
        verify_prefix(tmp_path, run)


def test_bind_checkpoint(tmp_path: Path) -> None:
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 8)
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()
    for i in range(6):
        (folder / f"spool-{i:06d}.ts").write_bytes(b"test")
    (folder / "spool.csv").write_text("".join(f"spool-{i:06d}.ts,{i},{i + 1}\n" for i in range(5)))
    prefix = RollingIndex(folder, ticket, 100).checkpoint()
    assert prefix
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        fence=ticket.fence,
        state="RECORDING",
        process_info={**prefix, "start_ms": 100, "synthetic": True},
    )
    assert verify_prefix(tmp_path, run) == "INTERRUPTED"
    run.fence += 1
    with pytest.raises(ValueError, match="归属"):
        verify_prefix(tmp_path, run)
    run.fence -= 1
    run.process_info["last_end_ms"] = 5300
    with pytest.raises(ValueError, match="终点"):
        verify_prefix(tmp_path, run)
    run.process_info["last_end_ms"] = 5100
    (folder / "spool-000002.ts").write_bytes(b"fake")
    with pytest.raises(ValueError, match="摘要"):
        verify_prefix(tmp_path, run)
    (folder / "rolling-000001.json").write_bytes(b"{}")
    with pytest.raises(ValueError, match="清单摘要"):
        verify_prefix(tmp_path, run)


@pytest.mark.parametrize(
    ("second_start", "accepted"), [("6.001", True), ("6.002", False), ("5.998", False)]
)
def test_spool_millisecond_boundaries(tmp_path: Path, second_start: str, accepted: bool) -> None:
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 8)
    for i in range(6):
        (tmp_path / f"spool-{i:06d}.ts").write_bytes(b"test")
    raw = (
        f"spool-000000.ts,0,6\nspool-000001.ts,{second_start},12.001\n"
        "spool-000002.ts,12,18.001\nspool-000003.ts,18,24\nspool-000004.ts,24,30\n"
    )
    csv_path = tmp_path / "spool.csv"
    csv_path.write_text(raw)
    index = RollingIndex(tmp_path, ticket, 100)
    if not accepted:
        with pytest.raises(ValueError, match="不连续"):
            index.checkpoint()
        with pytest.raises(ValueError, match="不连续"):
            _sealed(tmp_path, "spool", "ts", 100)
        return
    checkpoint = index.checkpoint()
    assert checkpoint is not None
    assert checkpoint["last_end_ms"] == 30100
    final = _sealed(tmp_path, "spool", "ts", 100)
    assert [(part.start_ms, part.end_ms) for part in final] == [
        (100, 6100),
        (6100, 12101),
        (12101, 18101),
        (18101, 24100),
        (24100, 30100),
    ]
    index.verify(
        [(part.path.name, part.start_ms, part.end_ms, part.path.stat().st_size) for part in final],
        index.digests,
    )
    assert csv_path.read_text() == raw


def test_real_spool_gap_keeps_pts_and_playable_history(tmp_path: Path) -> None:
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 8, True)
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()
    for i in range(6):
        (folder / f"spool-{i:06d}.ts").write_bytes(str(i).encode())
    (folder / "spool.csv").write_text(
        "spool-000000.ts,0,3.04\nspool-000001.ts,6.001,12.001\n"
        "spool-000002.ts,12,18.001\nspool-000003.ts,18.002,24\nspool-000004.ts,24,30\n"
    )
    index = RollingIndex(folder, ticket, 100)
    prefix = index.checkpoint()
    assert prefix
    assert prefix["last_end_ms"] == 30100
    assert prefix["live_start_ms"] == 6101
    assert prefix["live_first_sequence"] == 1
    final = _sealed(folder, "spool", "ts", 100, allow_gap=True)
    assert final[1].start_ms - final[0].end_ms == 2961
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        fence=ticket.fence,
        state="INTERRUPTED",
        process_info={**prefix, "start_ms": 100, "synthetic": False},
    )
    assert verify_prefix(tmp_path, run) == "INTERRUPTED"
    snap = Snapshot(
        LiveWindow(run_id=ticket.run_id, start_ms=100, end_ms=30100),
        ticket.session_id,
        ticket.fence,
        prefix["manifest"],
        prefix["manifest_sha256"],
    )
    playlist = render(tmp_path, snap, None)
    assert render(tmp_path, snap, None, True) == playlist.replace(b".ts", b".ts?audio_only=true")
    assert b"#EXT-X-MEDIA-SEQUENCE:0" in playlist
    assert b"#EXT-X-PLAYLIST-TYPE:EVENT\n" in playlist
    assert playlist.count(b"#EXT-X-DISCONTINUITY\n") == 1
    assert playlist.count(b"#EXTINF:") == 5
    assert b"#EXTINF:6.001,\n0.ts" in playlist
    assert render(tmp_path, snap, 0) == b"0"
    assert index.pieces[0][2] == 3140


@pytest.mark.parametrize("overlap", [1, 2])
def test_bili_video_rounding_and_real_gap(tmp_path: Path, overlap: int) -> None:
    """复现第四片止于 243000、第 5 片始于 242999 的原始时间轴。"""
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 8, True)
    for i in range(7):
        (tmp_path / f"video-{i:06d}.mkv").write_bytes(b"test")
    raw = (
        "video-000000.mkv,0,62.999\nvideo-000001.mkv,63,122.999\n"
        "video-000002.mkv,122.999,182.999\nvideo-000003.mkv,182.999,243\n"
        f"video-000004.mkv,242.{1000 - overlap},301.440\n"
        "video-000005.mkv,302.999,363\n"
    )
    path = tmp_path / "video.csv"
    path.write_text(raw)
    index = RollingIndex(tmp_path, ticket, 100)
    prefix = index._closed_videos(363100)
    if overlap == 2:
        assert len(prefix) == 4
        with pytest.raises(ValueError, match="不连续"):
            _sealed(tmp_path, "video", "mkv", 100, allow_gap=True)
    else:
        final = _sealed(tmp_path, "video", "mkv", 100, allow_gap=True)
        assert len(prefix) == len(final) == 6
        assert [(s["start_ms"], s["end_ms"]) for s in prefix] == [
            (s.start_ms, s.end_ms) for s in final
        ]
        assert final[4].start_ms == final[3].end_ms == 243100
        assert final[5].start_ms - final[4].end_ms == 1559
    assert path.read_text() == raw


def test_hls_tail_without_open_file_or_unverified_history(tmp_path: Path) -> None:
    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 1, True)
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()
    index = RollingIndex(folder, ticket, 100)
    (folder / "spool-000000.ts").write_bytes(b"0")
    for i in range(1, 8):
        with (folder / "spool.csv").open("a") as stream:
            stream.write(f"spool-{i - 1:06d}.ts,{i - 1},{i}\n")
        assert index.checkpoint(publish_live=True) is None
        (folder / f"spool-{i:06d}.ts").write_bytes(str(i).encode())
        update = index.checkpoint(publish_live=True)
        assert update
        assert len(update["hls_tail"]) == i % 5
        assert ("manifest" in update) == (i == 5)
        if i == 5:
            filename, digest = update["manifest"], update["manifest_sha256"]
        snap = Snapshot(
            LiveWindow(run_id=ticket.run_id, start_ms=100, end_ms=100 + i * 1000),
            ticket.session_id,
            ticket.fence,
            filename if i >= 5 else "",
            digest if i >= 5 else "",
            tuple(update["hls_tail"]),
        )
        assert render(tmp_path, snap, None).count(b"#EXTINF:") == i
        assert render(tmp_path, snap, i - 1) == str(i - 1).encode()
    (folder / "spool-000006.ts").write_bytes(b"x")
    with pytest.raises(ValueError, match="摘要"):
        render(tmp_path, snap, 6)


@pytest.mark.parametrize(
    ("overlap", "drift", "ok"),
    [
        (2, 0, True),
        (3, 0, True),
        (5, 0, True),
        (24, 0, True),
        (30, 0, False),
        (3, -22, False),
        (3, 20, False),
    ],
)
@pytest.mark.parametrize("trial", [True, False])
def test_verified_packet_overlap(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    overlap: int,
    drift: int,
    ok: bool,
    trial: bool,
) -> None:
    from decimal import Decimal

    from finintel.recording import packet_edges
    from finintel.recording.packet_edges import Edge
    from finintel.recording.rolling import SpoolTimelineError

    def packets(path: Path) -> dict[str, Edge]:
        if path.name == "spool-000000.ts":
            return {
                "video": Edge(Decimal(1400), Decimal(7360), Decimal(40), 0),
                "audio": Edge(Decimal(1400), Decimal(7379), Decimal(21), 1),
            }
        return {
            "video": Edge(Decimal(7400 - overlap), Decimal(13360), Decimal(40), 0),
            "audio": Edge(Decimal(7400 + drift), Decimal(13379), Decimal(21), 1),
        }

    monkeypatch.setattr(packet_edges, "edges", packets)
    for i in range(3):
        (tmp_path / f"spool-{i:06d}.ts").write_bytes(b"x")
    raw = f"spool-000000.ts,0,6\nspool-000001.ts,5.{1000 - overlap},12\n"
    csv_path = tmp_path / "spool.csv"
    csv_path.write_text(raw)
    index = RollingIndex(tmp_path, Ticket(uuid4(), uuid4(), uuid4(), 1, 1, trial), 100)
    if ok:
        checkpoint = index.checkpoint(publish_live=True)
        assert checkpoint
        assert checkpoint["hls_tail"][1][:2] == (6100, 12100)
        assert _sealed(tmp_path, "spool", "ts", 100, allow_gap=True)[1].start_ms == 6100
        assert _sealed(tmp_path, "spool", "ts", 100)[1].start_ms == 6100
    else:
        with pytest.raises(SpoolTimelineError):
            index.checkpoint(publish_live=True)
        assert index.pending == []
        assert index.pieces == []
        with pytest.raises(SpoolTimelineError):
            _sealed(tmp_path, "spool", "ts", 100, allow_gap=True)
        with pytest.raises(SpoolTimelineError):
            _sealed(tmp_path, "spool", "ts", 100)
    assert csv_path.read_text() == raw


def test_automatic_video_finalization_normalizes_verified_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decimal import Decimal

    from finintel.recording import packet_edges
    from finintel.recording.packet_edges import Edge
    from finintel.recording.rolling import SpoolTimelineError

    def packets(path: Path) -> dict[str, Edge]:
        first = path.name == "video-000000.mkv"
        value = 0 if first else 5998
        return {
            "video": Edge(Decimal(value), Decimal(value + 5960), Decimal(40), 0),
            "audio": Edge(Decimal(value), Decimal(value + 5979), Decimal(21), 1),
        }

    monkeypatch.setattr(packet_edges, "edges", packets)
    for i in range(2):
        (tmp_path / f"video-{i:06d}.mkv").write_bytes(b"x")
    (tmp_path / "video.csv").write_text("video-000000.mkv,0,6\nvideo-000001.mkv,5.998,12\n")
    final = _sealed(tmp_path, "video", "mkv", 100)
    assert [(x.start_ms, x.end_ms) for x in final] == [(100, 6100), (6100, 12100)]

    def unverifiable(path: Path) -> dict[str, Edge]:
        if path.name == "video-000001.mkv":
            raise ValueError("音频包顺序不可信")
        return packets(path)

    monkeypatch.setattr(packet_edges, "edges", unverifiable)
    with pytest.raises(SpoolTimelineError):
        _sealed(tmp_path, "video", "mkv", 100)


def test_automatic_video_finalization_preserves_real_gap(tmp_path: Path) -> None:
    for i in range(2):
        (tmp_path / f"video-{i:06d}.mkv").write_bytes(b"x")
    (tmp_path / "video.csv").write_text("video-000000.mkv,0,6\nvideo-000001.mkv,6.5,12\n")
    final = _sealed(tmp_path, "video", "mkv", 100)
    assert [(x.start_ms, x.end_ms) for x in final] == [(100, 6100), (6600, 12100)]


def test_continuous_finalization_omits_only_unverifiable_terminal_spool(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from finintel.recording import packet_edges
    from finintel.recording.rolling import SpoolTimelineError

    def packets(path: Path) -> dict[str, object]:
        if path.name == "spool-000001.ts":
            raise ValueError("缺少足够的视频包")
        return {}

    monkeypatch.setattr(packet_edges, "edges", packets)
    for i in range(2):
        (tmp_path / f"spool-{i:06d}.ts").write_bytes(b"x" * (i + 1))
    (tmp_path / "spool.csv").write_text("spool-000000.ts,0,6\nspool-000001.ts,6.002,12.1\n")
    with pytest.raises(SpoolTimelineError):
        _sealed(tmp_path, "spool", "ts", 0)
    final = _sealed(tmp_path, "spool", "ts", 0, allow_terminal_incomplete=True)
    assert [(x.start_ms, x.end_ms) for x in final] == [(0, 6000)]
    assert (tmp_path / "spool-000001.ts").read_bytes() == b"xx"


@pytest.mark.parametrize("duration", [True, False])
@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "jitter",
        "excess",
        "replay",
        "dts",
        "audio",
        "wrong_start",
        "corrupt",
        "no_key",
        "jump",
        "unstable",
    ],
)
def test_ts_b_frame_boundaries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, duration: bool, case: str
) -> None:
    import json
    import subprocess
    from typing import Any

    from finintel.recording.packet_edges import aligned

    previous = tmp_path / "prior.ts"
    current = tmp_path / "current.ts"
    for path in (previous, current):
        path.write_bytes(b"fixture")

    def probe(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        second = cmd[-1] == str(current)
        start = 2197 if second else 1400
        packets: list[dict[str, Any]] = []
        for i in range(20):
            # 先解码参考帧，然后解码前置的 B 帧。
            j = {1: 3, 2: 1, 3: 2}.get(i, i)
            p = dict(
                codec_type="video",
                stream_index=0,
                flags="K" if not i else "_",
                pts_time=str((start + 40 * j) / 1000),
                dts_time=str((start + 40 * i - 80) / 1000),
            )
            if duration:
                p["duration_time"] = "0.040"
            packets.append(p)
        if second:
            if case == "replay":
                packets[2]["pts_time"] = packets[1]["pts_time"]
            if case == "dts":
                packets[2]["dts_time"] = packets[1]["dts_time"]
            if case == "wrong_start":
                packets[0]["pts_time"] = "2.250"
            if case == "corrupt":
                packets[0]["flags"] = "KC"
            if case == "no_key":
                packets[0]["flags"] = "_"
            if case in ("jitter", "excess"):
                packets[0]["dts_time"] = "2.130" if case == "jitter" else "2.148"
            if case == "jump":
                packets[0]["dts_time"] = "2.090"
            if case == "unstable":
                for i, packet in enumerate(packets):
                    packet.pop("duration_time", None)
                    packet["dts_time"] = str((start + 20 * i - 80) / 1000)
        for i in range(40):
            stamp = str(((2200 if second else 1400) + 20 * i) / 1000)
            packets.append(
                dict(
                    codec_type="audio",
                    stream_index=1,
                    flags="K",
                    duration_time="0.020",
                    pts_time=stamp,
                    dts_time="0.0" if case == "audio" else stamp,
                )
            )
        body = dict(packets=packets, streams=[dict(index=0, codec_name="h264", has_b_frames=2)])
        return subprocess.CompletedProcess(cmd, 0, json.dumps(body).encode(), b"")

    monkeypatch.setattr(subprocess, "run", probe)
    assert aligned(previous, current, 797, 800) is (case in ("ok", "jitter"))


def test_ts_b_frame_display_cadence_tolerance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """实录边界：CSV 重叠 5 ms，展示帧间隔 50 ms 与末帧时长 55.556 ms。"""
    from decimal import Decimal

    from finintel.recording import packet_edges
    from finintel.recording.packet_edges import Edge, aligned

    previous = tmp_path / "spool-000051.ts"
    current = tmp_path / "spool-000052.ts"
    for path in (previous, current):
        path.write_bytes(b"fixture")
    data = {
        previous: {
            "video": Edge(
                Decimal("307530"),
                Decimal("313474"),
                Decimal("55.556"),
                0,
                Decimal("307420"),
                Decimal("313359"),
            ),
            "audio": Edge(Decimal("307437"), Decimal("313410.333"), Decimal("42.667"), 1),
        },
        current: {
            "video": Edge(
                Decimal("313524"),
                Decimal("319465"),
                Decimal("55.556"),
                0,
                Decimal("313414"),
                Decimal("319355"),
            ),
            "audio": Edge(Decimal("313453"), Decimal("319383.667"), Decimal("42.667"), 1),
        },
    }
    monkeypatch.setattr(packet_edges, "edges", data.__getitem__)
    assert aligned(previous, current, 312124, 312129) is True


def test_reconnected_subframe_boundary_accepts_verified_24ms_overlap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """真实换线后边界：24 毫秒清单重叠、视频帧落在相邻周期中间。"""
    from decimal import Decimal

    from finintel.recording import packet_edges
    from finintel.recording.packet_edges import Edge, aligned
    from finintel.recording.rolling import spool_bounds

    previous = tmp_path / "spool-000031.ts"
    current = tmp_path / "spool-000032.ts"
    for path in (previous, current):
        path.write_bytes(b"fixture")
    data = {
        previous: {
            "video": Edge(
                Decimal("188376"),
                Decimal("194852"),
                Decimal("52.678"),
                0,
                Decimal("188211"),
                Decimal("194687"),
            ),
            "audio": Edge(
                Decimal("188253.333"),
                Decimal("194738.667"),
                Decimal("42.667"),
                1,
            ),
        },
        current: {
            "video": Edge(
                Decimal("194880"),
                Decimal("200942"),
                Decimal("52.678"),
                0,
                Decimal("194770"),
                Decimal("200832"),
            ),
            "audio": Edge(
                Decimal("194781.333"),
                Decimal("200882.667"),
                Decimal("42.667"),
                1,
            ),
        },
    }
    monkeypatch.setattr(packet_edges, "edges", data.__getitem__)
    assert aligned(previous, current, 193480, 193504) is True
    assert spool_bounds(
        "193.480000",
        "199.594000",
        0,
        193504,
        allow_gap=True,
        adjacent=(previous, current),
    ) == (193504, 199594)


def test_video_b_frame_reorder_window_can_span_a_real_pts_gap() -> None:
    """真实抖音 TS：DTS 连续，下一参考帧的 PTS 前跳 1.266 秒仍可核验。"""
    from finintel.recording.packet_edges import _reordered_video

    packets: list[dict[str, object]] = [
        {"pts_time": "0.100", "dts_time": "0.000", "duration_time": "0.055", "flags": "K"},
        {"pts_time": "0.210", "dts_time": "0.055", "duration_time": "0.055", "flags": "_"},
        {"pts_time": "0.155", "dts_time": "0.110", "duration_time": "0.055", "flags": "_"},
        {"pts_time": "1.848", "dts_time": "0.165", "duration_time": "0.055", "flags": "_"},
        {"pts_time": "1.738", "dts_time": "0.220", "duration_time": "0.055", "flags": "_"},
    ]
    for packet in packets:
        packet["stream_index"] = 0
    result = _reordered_video(packets, 0)
    assert result.first == 100
    assert result.last == 1848
    assert result.first_dts == 0
    assert result.last_dts == 220

    packets[3]["pts_time"] = "0.150"
    with pytest.raises(ValueError, match="视频包顺序不可信"):
        _reordered_video(packets, 0)


def test_missing_video_duration_accepts_bounded_low_fps_jitter() -> None:
    from decimal import Decimal

    from finintel.recording.packet_edges import _reordered_video

    # 07:55 实播出现 58～70 ms 不规则帧间隔，所有包均未给出 duration。
    intervals = [58, 59, 58, 64, 58, 65, 59, 68, 60, 59, 57, 67, 58, 59, 62, 59] * 3

    def packets(steps: list[int]) -> list[dict[str, object]]:
        stamps = [0]
        for step in steps:
            stamps.append(stamps[-1] + step)
        return [
            {
                "pts_time": str(Decimal(stamp + 120) / 1000),
                "dts_time": str(Decimal(stamp) / 1000),
                "flags": "K" if i == 0 else "_",
                "stream_index": 0,
            }
            for i, stamp in enumerate(stamps)
        ]

    edge = _reordered_video(packets(intervals), 0)
    assert edge.duration == 59
    with pytest.raises(ValueError, match="无法确认分片帧间隔"):
        _reordered_video(packets([59, 118] * 24), 0)
    repeated = packets(intervals)
    repeated[-1]["pts_time"] = repeated[-2]["pts_time"]
    with pytest.raises(ValueError, match="视频包顺序不可信"):
        _reordered_video(repeated, 0)


def test_mkv_b_frame_edges_allow_only_missing_prefix_dts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json
    import subprocess
    from typing import Any

    from finintel.recording.packet_edges import edges

    path = tmp_path / "video-000005.mkv"
    path.write_bytes(b"fixture")
    video: list[dict[str, Any]] = [
        {"pts_time": "0.000", "duration_time": "0.059", "flags": "K__"},
        {"pts_time": "0.200", "duration_time": "0.059", "flags": "___"},
        {"pts_time": "0.100", "dts_time": "0.000", "duration_time": "0.059", "flags": "___"},
        {"pts_time": "0.059", "dts_time": "0.059", "duration_time": "0.059", "flags": "___"},
        {"pts_time": "0.159", "dts_time": "0.100", "duration_time": "0.059", "flags": "___"},
        {"pts_time": "0.220", "dts_time": "0.159", "duration_time": "0.059", "flags": "___"},
    ]

    def probe(*args: object, **kwargs: object) -> subprocess.CompletedProcess[bytes]:
        packets = [{"codec_type": "video", "stream_index": 0, **packet} for packet in video]
        packets.append(
            {
                "codec_type": "audio",
                "stream_index": 1,
                "pts_time": "0.000",
                "duration_time": "0.042",
                "flags": "K__",
            }
        )
        body = {
            "packets": packets,
            "streams": [{"index": 0, "codec_name": "h264", "has_b_frames": 2}],
        }
        return subprocess.CompletedProcess([], 0, json.dumps(body).encode(), b"")

    monkeypatch.setattr(subprocess, "run", probe)
    edge = edges(path)["video"]
    assert edge.first == 0
    assert edge.last == 220
    assert edge.duration == 59
    assert edge.first_dts is None
    assert edge.last_dts is None

    for change in (
        {"dts_time": None},
        {"dts_time": "0.050"},
    ):
        original = video[4].copy()
        if change["dts_time"] is None:
            video[4].pop("dts_time")
        else:
            video[4]["dts_time"] = change["dts_time"]
        with pytest.raises(ValueError, match="视频包顺序不可信"):
            edges(path)
        video[4] = original


def test_mkv_b_frame_alignment_uses_reordered_display_and_audio_tracks(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from decimal import Decimal

    from finintel.recording import packet_edges
    from finintel.recording.packet_edges import Edge, aligned

    previous = tmp_path / "video-000004.mkv"
    current = tmp_path / "video-000005.mkv"
    for path in (previous, current):
        path.write_bytes(b"fixture")
    data = {
        previous: {
            "video": Edge(
                Decimal("240685"),
                Decimal("301789"),
                Decimal("59"),
                0,
            ),
            "audio": Edge(Decimal("301680"), Decimal("301451"), Decimal("42.667"), 1),
        },
        current: {
            "video": Edge(
                Decimal("301845"),
                Decimal("335945"),
                Decimal("59"),
                0,
            ),
            "audio": Edge(Decimal("301494"), Decimal("335932"), Decimal("42.667"), 1),
        },
    }
    monkeypatch.setattr(packet_edges, "edges", data.__getitem__)
    assert aligned(previous, current, 301845, 301848) is True


@pytest.mark.parametrize("missing", [0, 2])
def test_mkv_audio_missing_duration_uses_neighbor_cadence(missing: int) -> None:
    from decimal import Decimal

    from finintel.recording.packet_edges import _audio_edge

    stamps = ["0.276", "0.319", "0.362"]
    packets = [
        {
            "codec_type": "audio",
            "stream_index": 1,
            "pts_time": pts,
            "dts_time": pts,
            "duration_time": "0.042",
            "flags": "K__",
        }
        for pts in stamps
    ]
    packets[missing].pop("duration_time")
    edge = _audio_edge(packets, allow_missing_duration=True, require_matching_dts=False)
    assert edge.first == Decimal("276.000")
    assert edge.last == Decimal("362.000")
    assert edge.duration == Decimal("42")


def test_audio_missing_duration_requires_supported_container_and_cadence() -> None:
    from finintel.recording.packet_edges import _audio_edge

    def packets(second: str) -> list[dict[str, object]]:
        return [
            {"codec_type": "audio", "stream_index": 1, "pts_time": "0.276", "flags": "K__"},
            {
                "codec_type": "audio",
                "stream_index": 1,
                "pts_time": second,
                "duration_time": "0.042",
                "flags": "K__",
            },
        ]

    with pytest.raises(ValueError, match="音频包缺少时长"):
        _audio_edge(packets("0.319"), allow_missing_duration=False, require_matching_dts=False)
    with pytest.raises(ValueError, match="音频缺失时长无法核验"):
        _audio_edge(packets("0.500"), allow_missing_duration=True, require_matching_dts=False)
    with pytest.raises(ValueError, match="音频包缺少可核验时长"):
        _audio_edge(
            [
                {"codec_type": "audio", "stream_index": 1, "pts_time": "0.276", "flags": "K__"},
                {
                    "codec_type": "audio",
                    "stream_index": 1,
                    "pts_time": "0.319",
                    "flags": "K__",
                },
            ],
            allow_missing_duration=True,
            require_matching_dts=False,
        )


def test_verified_ts_prefix_resumes_without_manual_window_or_budget(tmp_path: Path) -> None:
    from datetime import UTC, datetime, timedelta
    from uuid import uuid4

    from finintel.db.models import RecordingRun
    from finintel.recording.lease import TS_VIDEO
    from finintel.recording.retry import automatic_retry
    from finintel.recording.rolling import sealed_digest
    from finintel.recording.tail import verify_tail

    now = datetime.now(UTC)
    run = RecordingRun(
        id=uuid4(),
        session_id=uuid4(),
        started_at=now - timedelta(minutes=15),
        ended_at=now - timedelta(minutes=10),
        state="INTERRUPTED",
        run_no=1,
    )
    folder = tmp_path / run.id.hex
    folder.mkdir()
    original = folder / "video-000000.mkv"
    original.write_bytes(b"unsealed")
    recovered = folder / TS_VIDEO
    recovered.write_bytes(b"verified")
    video = dict(name=TS_VIDEO, digest=sealed_digest(recovered), size=8, start_ms=0, end_ms=48204)
    info = dict(
        continuous=True,
        synthetic=False,
        media_requested=True,
        auto_identity="fixture",
        reconnect_attempt=0,
        start_ms=0,
        stop_reason="FAILURE",
        recoverable_failure="SpoolTimelineError",
        retry_policy="douyin_enter_v1",
        recovered_video_end_ms=48204,
        ts_recovery={"video": video},
    )
    run.process_info = info
    assert verify_tail(tmp_path, run).videos[0].name == TS_VIDEO
    retry = automatic_retry(run, "fixture", now + timedelta(hours=2))
    assert retry
    assert retry.anchor == run.id
    assert retry.attempt == 1
    assert automatic_retry(run, "other", now) is None
    assert automatic_retry(run, "fixture", now, reviewed_douyin=uuid4()) is None
    run.process_info = {**info, "manual_stop": True}
    assert automatic_retry(run, "fixture", now) is None
    recovered.write_bytes(b"tampered")
    with pytest.raises(ValueError, match="摘要"):
        verify_tail(tmp_path, run)
    assert original.read_bytes() == b"unsealed"


def test_spool_timeline_failure_recovers_only_complete_closed_mkv_tail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import hashlib
    from datetime import UTC, datetime
    from decimal import Decimal

    from finintel.recording import archive_check, reconcile
    from finintel.recording import tail as tail_module
    from finintel.recording.lease import Video
    from finintel.recording.packet_edges import Edge
    from finintel.recording.tail import Tail

    run = RecordingRun(
        id=uuid4(),
        session_id=uuid4(),
        run_no=4,
        fence=52,
        started_at=datetime.now(UTC),
        ended_at=datetime.now(UTC),
        state="INTERRUPTED",
        process_info={"synthetic": False, "continuous": True, "start_ms": 0},
    )
    folder = tmp_path / run.id.hex
    folder.mkdir()
    prefix = folder / "video-000000.mkv"
    suffix = folder / "video-000001.mkv"
    prefix.write_bytes(b"trusted-prefix")
    suffix.write_bytes(b"closed-final-video")
    (folder / "video.csv").write_text(
        "video-000000.mkv,0.000,60.000\nvideo-000001.mkv,60.000,82.448\n"
    )
    first = Video(
        prefix.name,
        hashlib.sha256(prefix.read_bytes()).hexdigest(),
        prefix.stat().st_size,
        0,
        60000,
    )
    run.process_info = {
        **run.process_info,
        "tail_unverified": True,
        "recoverable_failure": "SpoolTimelineError",
        "sealed_videos": [
            {
                "name": first.name,
                "digest": first.digest,
                "size": first.size,
                "start_ms": first.start_ms,
                "end_ms": first.end_ms,
            }
        ],
        "last_end_ms": 60000,
    }
    monkeypatch.setattr(
        reconcile,
        "sealed_digest",
        lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    monkeypatch.setattr(
        reconcile,
        "edges",
        lambda _: {
            "video": Edge(
                Decimal("60000"),
                Decimal("82400"),
                Decimal("48"),
                0,
            )
        },
    )
    decoded: list[int] = []
    monkeypatch.setattr(archive_check, "check_clip", lambda _, __, offset: decoded.append(offset))
    videos, gaps = reconcile.recoverable_tail_videos(tmp_path, run, Tail((first,), [], {}))
    assert [video.name for video in videos] == [prefix.name, suffix.name]
    assert (videos[-1].start_ms, videos[-1].end_ms) == (60000, 82448)
    assert gaps == []
    assert decoded == [60000]
    run.process_info = {
        **run.process_info,
        "recovered_video_end_ms": 82448,
        "video_tail_recovery": {
            "original_end_ms": 60000,
            "end_ms": 82448,
            "videos": [
                {
                    "name": videos[-1].name,
                    "digest": videos[-1].digest,
                    "size": videos[-1].size,
                    "start_ms": videos[-1].start_ms,
                    "end_ms": videos[-1].end_ms,
                }
            ],
        },
    }
    monkeypatch.setattr(
        tail_module,
        "sealed_digest",
        lambda path: hashlib.sha256(path.read_bytes()).hexdigest(),
    )
    verified = tail_module.verify_tail(tmp_path, run)
    assert verified.videos == videos
    (folder / "video.csv").write_text("video-000001.mkv,60.000,82.448")
    unchanged, _ = reconcile.recoverable_tail_videos(tmp_path, run, Tail((first,), [], {}))
    assert unchanged == (first,)


def test_long_breaks_restart_live_without_truncating_verified_history(tmp_path: Path) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from finintel.recording.live_hls import snapshot

    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 8, True)
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()
    rows = [(0, 6), (6, 12), (416.766, 422.766), (422.766, 428.766), (428.766, 434.766)]
    for i in range(7):
        (folder / f"spool-{i:06d}.ts").write_bytes(str(i).encode())
    csv = folder / "spool.csv"
    csv.write_text("".join(f"spool-{i:06d}.ts,{a},{b}\n" for i, (a, b) in enumerate(rows)))
    index = RollingIndex(folder, ticket, 0)
    prefix = index.checkpoint(publish_live=True)
    assert prefix
    assert prefix["recorded_media_ms"] == 30000
    db = AsyncMock()
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        fence=ticket.fence,
        process_info={**prefix, "start_ms": 0},
    )
    db.scalar.return_value = run
    snap = asyncio.run(snapshot(db, ticket.session_id))
    assert snap
    assert snap.window.start_ms == 416766
    listing = render(tmp_path, snap, None)
    assert b"#EXT-X-MEDIA-SEQUENCE:2\n" in listing
    assert b"#EXT-X-TARGETDURATION:12\n" in listing
    assert listing.count(b"#EXTINF:6.000,") == 3
    assert render(tmp_path, snap, 0) == b"0"
    csv.write_text(csv.read_text() + "spool-000005.ts,840.929,846.929\n")
    pending = index.checkpoint(publish_live=True)
    assert pending
    run.process_info["hls_tail"] = [list(part) for part in pending["hls_tail"]]
    snap = asyncio.run(snapshot(db, ticket.session_id))
    assert snap
    assert snap.window.start_ms == 840929
    listing = render(tmp_path, snap, None)
    assert b"#EXT-X-MEDIA-SEQUENCE:5\n" in listing
    assert b"#EXT-X-DISCONTINUITY-SEQUENCE:2\n" in listing
    assert b"#EXTINF:6.000,\n5.ts" in listing
    assert render(tmp_path, snap, 2) == b"2"
    from fastapi import HTTPException

    from finintel.recording.live_hls import playback_windows

    active, history = playback_windows(tmp_path, snap, stopped=False)
    assert active == snap.window
    assert [(s.start_ms, s.end_ms) for s in history] == [(0, 12000), (416766, 434766)]
    prior = render(tmp_path, snap, None, True, 0)
    assert prior.endswith(b"#EXT-X-ENDLIST\n")
    assert b"1.ts?audio_only=true&history_start_ms=0" in prior
    assert b"2.ts" not in prior
    with pytest.raises(HTTPException):
        render(tmp_path, snap, 2, False, 0)
    with pytest.raises(HTTPException):
        render(tmp_path, snap, None, False, 840929)
    assert render(tmp_path, snap, 5, False, 840929, True) == b"5"
    snap.window.start_ms = 416766
    with pytest.raises(ValueError, match="断点"):
        render(tmp_path, snap, None)


def test_hls_keeps_verified_audio_prefix_and_moves_past_long_parts(tmp_path: Path) -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from fastapi import HTTPException

    from finintel.recording.live_hls import playable_window, snapshot

    ticket = Ticket(uuid4(), uuid4(), uuid4(), 1, 8, True)
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()
    index = RollingIndex(folder, ticket, 93000)
    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        fence=ticket.fence,
        process_info={"start_ms": 93000},
    )
    db = AsyncMock()
    db.scalar.return_value = run
    # 与真实场次相同，长片横跨 30 秒 PTS 跳变，片间却没有空隙。
    bounds = [0, 6, 12, 48, 51, 54, 87, 120, 126, 132, 138]
    expected = [
        (0, 6),
        (0, 12),
        (0, 12),
        (3, 51),
        (3, 54),
        (3, 54),
        (3, 54),
        (7, 126),
        (7, 132),
        (7, 138),
    ]
    (folder / "spool-000000.ts").write_bytes(b"0")
    for seq, (first, end) in enumerate(expected):
        with (folder / "spool.csv").open("a") as csv:
            csv.write(f"spool-{seq:06d}.ts,{bounds[seq]},{bounds[seq + 1]}\n")
        (folder / f"spool-{seq + 1:06d}.ts").write_bytes(str(seq + 1).encode())
        change = index.checkpoint(publish_live=True)
        assert change
        run.process_info.update(change, hls_tail=[list(part) for part in change["hls_tail"]])
        snap = asyncio.run(snapshot(db, ticket.session_id))
        assert snap
        playable = playable_window(tmp_path, snap)
        assert playable
        assert playable.start_ms == 93000 + bounds[first] * 1000
        assert playable.end_ms == 93000 + end * 1000
        listing = render(tmp_path, snap, None)
        assert f"#EXT-X-MEDIA-SEQUENCE:{first}\n".encode() in listing
        assert b"#EXTINF:36." not in listing
        assert b"#EXTINF:33." not in listing
        assert b"#EXT-X-TARGETDURATION:12\n" in listing
        assert render(tmp_path, snap, first) == str(first).encode()
        if seq >= 2:
            with pytest.raises(HTTPException) as error:
                render(tmp_path, snap, 2)
            assert error.value.status_code == 404
    assert len(index.pieces) == 10
    assert run.process_info["audio_batches"] == 2
    assert snap
    assert render(tmp_path, snap, 0) == b"0"
    assert b"#EXT-X-DISCONTINUITY-SEQUENCE:2\n" in render(tmp_path, snap, None)
    (folder / snap.filename).write_bytes(b"{}")
    assert playable_window(tmp_path, snap) is None
    with pytest.raises(ValueError, match="摘要"):
        render(tmp_path, snap, None)


def test_hls_oversize_part_is_never_read_and_cannot_poison_successor(tmp_path: Path) -> None:
    from fastapi import HTTPException

    from finintel.recording.live_hls import published_tail

    window = LiveWindow(run_id=uuid4(), start_ms=0, end_ms=12000)
    (tmp_path / window.run_id.hex).mkdir()
    raw = [[0, 6000, 32 * 1024**2 + 1, "a" * 64], [6000, 12000, 9000, "b" * 64]]
    assert published_tail(raw, 0, 0) is None
    tail = published_tail(raw, 0, 0, playback=True)
    assert tail
    snap = Snapshot(window, uuid4(), 7, "", "", tail)
    assert b"#EXT-X-MEDIA-SEQUENCE:1\n" in render(tmp_path, snap, None)
    with pytest.raises(HTTPException) as error:
        render(tmp_path, snap, 0)
    assert error.value.status_code == 404


def test_hls_first_long_part_does_not_promise_a_playable_window(tmp_path: Path) -> None:
    from fastapi import HTTPException

    from finintel.recording.live_hls import playable_window

    window = LiveWindow(run_id=uuid4(), start_ms=0, end_ms=33000)
    (tmp_path / window.run_id.hex).mkdir()
    snap = Snapshot(window, uuid4(), 7, "", "", ((0, 33000, 200, "a" * 64),))
    assert playable_window(tmp_path, snap) is None
    with pytest.raises(HTTPException) as error:
        render(tmp_path, snap, None)
    assert error.value.status_code == 404
