"""真实本地 FLV、进程中断及原始输入恢复，不访问平台。"""

import asyncio
import errno
import json
import subprocess
from collections.abc import AsyncIterator
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from finintel.db.models import RecordingRun
from finintel.recording.lease import Ticket
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream, _identity
from finintel.recording.tail import verify_tail


@pytest.mark.parametrize(
    ("target", "failure"),
    [
        (42, ProcessLookupError),
        (42, FileNotFoundError),
        (42, PermissionError),
        (1, ProcessLookupError),
        (1, FileNotFoundError),
        (42, None),
    ],
)
def test_process_identity_stat(
    monkeypatch: pytest.MonkeyPatch, target: int, failure: type[OSError] | None
) -> None:
    def read_stat(path: Path) -> str:
        if path == Path(f"/proc/{target}/stat") and failure is not None:
            raise failure
        return f"{path.parent.name} (ffmpeg) S " + "0 " * 18 + "123"

    with monkeypatch.context() as patch:
        patch.setattr(Path, "exists", lambda path: path == Path("/proc/self/ns/pid"))
        patch.setattr("os.readlink", lambda _: "pid:[fixture]")
        patch.setattr(Path, "read_text", read_stat)
        if failure is not None and (target == 1 or failure is PermissionError):
            with pytest.raises(failure):
                _identity(42, "capture")
            return
        info = _identity(42, "capture")
    expected: dict[str, int | str] = {
        "pid": 42,
        "pgid": 42,
        "marker": "capture",
        "pid_namespace": "pid:[fixture]",
        "pid1_start_ticks": 123,
    }
    if failure is None:
        expected["start_ticks"] = 123
    assert info == expected


class Store:
    def __init__(self) -> None:
        self.info: dict[str, Any] = {}
        self.terminal: str | None = None

    async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
        self.info.update(info)
        self.ticket = Ticket(creator_id, session_id, uuid4(), 1, 1, True)
        return self.ticket

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        self.info.update(info)
        self.terminal = terminal


@pytest.fixture(scope="module")
def flv() -> bytes:
    return _sample(8, "flv")


def _sample(seconds: int, container: str, *, b_frames: bool = False) -> bytes:
    fps = 25 if b_frames else 5
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=size=160x90:rate={fps}:duration={seconds}",
            "-f",
            "lavfi",
            "-i",
            f"sine=sample_rate={44100 if b_frames else 16000}:duration={seconds}",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-g",
            str(2 * fps),
            "-bf",
            "2" if b_frames else "0",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-f",
            container,
            "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        timeout=15,
    ).stdout


@pytest.mark.parametrize("kill_processor", [False, True])
def test_raw_input_survives_processor_exit_and_recovers_full_video(
    tmp_path: Path, flv: bytes, monkeypatch: pytest.MonkeyPatch, kill_processor: bool
) -> None:
    async def exercise() -> None:
        store = Store()
        child = None
        spawn = asyncio.create_subprocess_exec

        async def tracked(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
            nonlocal child
            child = await spawn(*args, **kwargs)
            return child

        monkeypatch.setattr(asyncio, "create_subprocess_exec", tracked)

        async def chunks() -> AsyncIterator[bytes]:
            for offset in range(0, len(flv), 1024):
                yield flv[offset : offset + 1024]
                if kill_processor and offset == 2048:
                    assert child is not None
                    child.kill()
                    await child.wait()
                await asyncio.sleep(0)

        async def prepare(ticket: Ticket) -> None:
            return None

        session = Session(uuid4(), datetime.now(UTC))
        result = await RecorderSupervisor(tmp_path, store).capture(
            session,
            uuid4(),
            TrialStream(chunks(), continuous=True),
            start_ms=0,
            before_start=prepare,
        )
        folder = tmp_path / result.run_id.hex
        assert (folder / "capture-input.flv").read_bytes() == flv
        assert store.info["input_capture"]["size"] == len(flv)
        assert store.terminal == "STOPPED"
        assert result.videos[0].start_ms == 0
        assert result.videos[-1].end_ms >= 7900
        manifest = json.loads((folder / "manifest.json").read_bytes())
        if kill_processor:
            assert store.info["raw_recovery"]["videos"]
            assert manifest["spool_validation"]["state"] == "PARTIAL"
            assert result.videos[0].path.name == "recovered-tail-000000.mkv"
            assert store.info["ffmpeg_error_code"] in ("SIGNAL", "EARLY_EXIT")
            run = RecordingRun(
                id=result.run_id,
                session_id=session.session_id,
                run_no=1,
                fence=store.ticket.fence,
                state="RECORDING",
                started_at=session.observed_at,
                process_info={
                    **store.info,
                    "audio_batches": 0,
                    "pending_final_sha256": store.info["manifest_sha256"],
                },
            )
            assert verify_tail(tmp_path, run).videos[-1].end_ms == result.videos[-1].end_ms
        else:
            assert manifest["input_capture"] == store.info["input_capture"]
            assert "raw_recovery" not in manifest
        for video in result.videos:
            await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-xerror",
                    "-i",
                    str(video.path),
                    "-map",
                    "0:v:0",
                    "-map",
                    "0:a:0",
                    "-f",
                    "null",
                    "-",
                ],
                check=True,
                timeout=15,
            )

    asyncio.run(exercise())


def test_source_failure_commits_last_fsynced_prefix_before_ending_run(
    tmp_path: Path, flv: bytes
) -> None:
    import hashlib

    async def exercise() -> None:
        store = Store()
        session = Session(uuid4(), datetime.now(UTC))

        async def chunks() -> AsyncIterator[bytes]:
            yield flv[: len(flv) // 2]
            yield flv[len(flv) // 2 :]
            raise ConnectionResetError("synthetic interrupted source")

        async def prepare(ticket: Ticket) -> None:
            return None

        with pytest.raises(ConnectionResetError, match="synthetic interrupted source"):
            await RecorderSupervisor(tmp_path, store).capture(
                session,
                uuid4(),
                TrialStream(chunks(), continuous=True),
                start_ms=0,
                before_start=prepare,
            )
        assert store.info["input_checkpoint"] == {
            "size": len(flv),
            "sha256": hashlib.sha256(flv).hexdigest(),
        }
        assert store.terminal == "FAILED"
        assert (tmp_path / store.ticket.run_id.hex / "capture-input.flv").read_bytes() == flv

    asyncio.run(exercise())


def test_processor_start_failure_keeps_full_upstream_capture(
    tmp_path: Path, flv: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def exercise() -> None:
        store = Store()

        async def failed_spawn(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
            raise OSError(errno.EAGAIN, "fixture subprocess temporarily unavailable")

        monkeypatch.setattr(asyncio, "create_subprocess_exec", failed_spawn)

        async def chunks() -> AsyncIterator[bytes]:
            for offset in range(0, len(flv), 1024):
                yield flv[offset : offset + 1024]
                await asyncio.sleep(0)

        async def prepare(ticket: Ticket) -> None:
            return None

        result = await RecorderSupervisor(tmp_path, store).capture(
            Session(uuid4(), datetime.now(UTC)),
            uuid4(),
            TrialStream(chunks(), continuous=True),
            start_ms=0,
            before_start=prepare,
        )
        assert (tmp_path / result.run_id.hex / "capture-input.flv").read_bytes() == flv
        assert store.info["ffmpeg_error_code"] == "START_FAILED"
        assert store.info["media_validation_state"] == "PARTIAL"
        assert store.terminal == "STOPPED"
        assert result.videos[-1].end_ms >= 7900

    asyncio.run(exercise())


@pytest.mark.parametrize("part_bytes", [64 * 1024, 256 * 1024**2])
def test_raw_recovery_preserves_published_video_prefix(tmp_path: Path, part_bytes: int) -> None:
    from finintel.recording.input_journal import InputJournal
    from finintel.recording.input_recovery import recover_input
    from finintel.recording.rolling import RollingIndex, RollingPolicy
    from finintel.recording.supervisor import _output, verify_closed_videos

    raw = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=5:duration=66",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=16000:duration=66",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-g",
            "10",
            "-bf",
            "0",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-f",
            "flv",
            "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        timeout=30,
    ).stdout
    session = Session(uuid4(), datetime.now(UTC)).begin_run()
    ticket = Ticket(uuid4(), session.session_id, uuid4(), 1, 1, True)
    folder = tmp_path / ticket.run_id.hex
    folder.mkdir()

    async def write() -> Any:
        async def chunks() -> AsyncIterator[bytes]:
            yield raw

        with InputJournal(
            folder, max_bytes=len(raw), reserve_bytes=0, part_bytes=part_bytes
        ) as journal:
            capture = asyncio.create_task(journal.capture(chunks()))
            assert b"".join([part async for part in journal.chunks()]) == raw
            await capture
            return await journal.evidence(str(ticket.run_id), str(ticket.session_id), ticket.fence)

    evidence = asyncio.run(write())
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-fflags",
            "+discardcorrupt",
            "-f",
            "flv",
            "-i",
            "pipe:0",
            *_output("video", "mkv", 60, resilient=True),
        ],
        cwd=folder,
        input=raw,
        check=True,
        timeout=15,
    )
    initial, _ = verify_closed_videos(folder, 0)
    assert len(initial) == 2
    index = RollingIndex(folder, ticket, 0)
    index.closed_videos = [initial[0]]
    old = (folder / initial[0].name).read_bytes()
    result, videos, manifest = recover_input(
        folder, ticket, session, 0, index, evidence, RollingPolicy(reserve_bytes=0), ()
    )
    assert videos[0] == initial[0]
    assert result.videos[-1].end_ms == initial[-1].end_ms
    assert result.videos[-1].path.name == "recovered-tail-000001.mkv"
    assert (folder / initial[0].name).read_bytes() == old
    recovery = manifest["raw_recovery"]
    assert isinstance(recovery, dict)
    assert recovery["videos"] == [asdict(videos[-1])]
    # 提交失败或接管重放时，同一原始输入不得生成冲突文件或覆盖旧片。
    _, repeated, _ = recover_input(
        folder, ticket, session, 0, index, evidence, RollingPolicy(reserve_bytes=0), ()
    )
    assert repeated == videos
    # 原始输入恢复已登记的尾片后，回放和封存核验同时复核两条独立审计证据。
    from finintel.db.models import RecordingRun
    from finintel.recording.tail import verify_tail

    run = RecordingRun(
        id=ticket.run_id,
        session_id=ticket.session_id,
        run_no=1,
        fence=ticket.fence,
        state="INTERRUPTED",
        started_at=datetime.now(UTC),
        ended_at=datetime.now(UTC),
        process_info={
            "start_ms": 0,
            "last_end_ms": initial[0].end_ms,
            "sealed_videos": [asdict(initial[0])],
            "input_capture": evidence.metadata(),
            "raw_recovery": manifest["raw_recovery"],
            "media_validation_state": "PARTIAL",
            "recovered_video_end_ms": videos[-1].end_ms,
            "video_tail_recovery": {
                "original_end_ms": initial[0].end_ms,
                "videos": [asdict(videos[-1])],
            },
        },
    )
    assert verify_tail(tmp_path, run).videos == videos


@pytest.mark.parametrize("container", ["mpegts", "flv"])
def test_native_segments_keep_unreproducible_ts(tmp_path: Path, container: str) -> None:
    """走录制器双输出，不能用转封装后时长相似代替原始摘要。"""

    from finintel.recording.equivalence import compare_replicas, verify_native_replicas
    from finintel.recording.lease import Video
    from finintel.recording.replicas import prove_replicas
    from finintel.recording.rolling import sealed_digest, spool_inventory

    root = tmp_path.resolve()
    live = Session(uuid4(), datetime.now(UTC))
    sample = _sample(68, container)

    async def chunks() -> AsyncIterator[bytes]:
        for offset in range(0, len(sample), 32768):
            yield sample[offset : offset + 32768]

    async def prepare(ticket: Ticket) -> None:
        return None

    store = Store()
    capture = asyncio.run(
        RecorderSupervisor(root, store).capture(
            live,
            uuid4(),
            TrialStream(chunks(), continuous=True, input_format=lambda: container),
            start_ms=0,
            before_start=prepare,
        )
    )
    folder = root / capture.run_id.hex
    m = folder / "manifest.json"
    doc = json.loads(m.read_bytes())
    clips = tuple(Video(**row) for row in doc["videos"])
    assert len(clips) == 2
    assert len(capture.spools) == 12
    info = spool_inventory(doc)
    assert info == {"ts_count": 12, "ts_bytes": sum(p.path.stat().st_size for p in capture.spools)}
    run = RecordingRun(
        id=capture.run_id,
        session_id=live.session_id,
        state=store.terminal,
        fence=doc["fence"],
        process_info=store.info,
    )
    assert store.info["ts_bytes"] == info["ts_bytes"]
    raw = folder / store.info["input_capture"]["name"]
    assert raw.read_bytes() == sample
    paths = [m, raw, *(p.path for p in capture.spools), *(p.path for p in capture.videos)]
    before = [sealed_digest(p) for p in paths]
    comparison = compare_replicas(folder, run)
    assert comparison.ts_equal
    assert comparison.input_equal
    assert comparison.video.packets == 340
    assert comparison.audio.packets > 1000
    if container == "flv":
        # 内存 Store 仅累加字段。先验证待提交状态被拒，再模拟租约事务完成后的快照。
        assert store.info["pending_final_sha256"] == store.info["manifest_sha256"]
        with pytest.raises(ValueError, match="待核验证据"):
            verify_native_replicas(folder, run)
        run.process_info = {k: v for k, v in store.info.items() if k != "pending_final_sha256"}
        replay = verify_native_replicas(folder, run)
        assert replay.ts_equal
        assert replay.input_equal
        assert replay.video == comparison.video
        assert replay.audio == comparison.audio
        assert replay.replay.exact_ts == 12
        assert 0 < replay.replay.envelope_bytes < len(sample)
    # 借助原始封装信息逐字节匹配，仍不能作为仅靠 MKV 重建的证据。
    with pytest.raises(ValueError, match="TS 无法逐字节重建"):
        prove_replicas(folder, run, include_input=False)
    assert [sealed_digest(p) for p in paths] == before
    # 同一批真实音视频包，两侧封装边界分别偏移 1 ms。不得逐片重置时钟。
    from finintel.recording.rolling import publish_manifest, spool_gaps

    for i in (0, 2):
        doc["segments"][i][2] -= 1
        doc["segments"][i + 1][1] += 1
    doc["videos"][0]["end_ms"] -= 1
    doc["videos"][1]["start_ms"] += 1
    doc["spool_gaps"] = spool_gaps(doc["segments"][2:], 0)
    m.rename(folder / "before.json")
    run.process_info = {**run.process_info, "manifest_sha256": publish_manifest(m, doc)}
    assert compare_replicas(folder, run) == comparison
    if container == "flv":
        with pytest.raises(ValueError, match="原生分片时间范围不符"):
            verify_native_replicas(folder, run)
    with pytest.raises(ValueError, match="不能证明逐字节重建"):
        prove_replicas(folder, run, include_input=False)


def test_packet_order_timing_and_track_boundaries(monkeypatch: pytest.MonkeyPatch) -> None:
    """同长度、同包数、同起止时间仍须逐轨比较顺序和时钟。"""
    from finintel.recording import equivalence

    lines = [
        "#tb 0: 1/1000",
        "#tb 1: 1/1000",
        "#codec_id 0: h264",
        "#codec_id 1: aac",
        "#dimensions 0: 160x90",
        "#sample_rate 1: 16000",
        "#channel_layout_name 1: mono",
        "0, 0, 0, 32, 10, " + "1" * 64,
        "1, 0, 0, 32, 10, " + "2" * 64,
        "0, 32, 32, 32, 10, " + "3" * 64,
        "1, 32, 32, 32, 10, " + "4" * 64,
    ]
    monkeypatch.setattr(equivalence, "_packets", lambda *_, **__: (line for line in lines))
    parts = [(Path("fixture"), 0, 64)]
    video, audio = equivalence._tracks(parts, "matroska")
    lines[-1] = lines[-1].replace("32, 32, 32", "34, 34, 32")
    same, shifted = equivalence._tracks(parts, "matroska")
    assert same == video
    assert shifted.payload == audio.payload
    assert shifted.timing != audio.timing
    lines[-4] = lines[-4][:-64] + "3" * 64
    lines[-2] = lines[-2][:-64] + "1" * 64
    reordered, _ = equivalence._tracks(parts, "matroska")
    assert reordered.payload != video.payload
    assert reordered.timing == video.timing
    with pytest.raises(ValueError, match="边界不符"):
        equivalence._tracks([(Path("fixture"), 0, 70)], "matroska")
    lines[-1] = lines[-1].replace("34, 34", "0, 0")
    with pytest.raises(ValueError, match="时间不连续"):
        equivalence._tracks(parts, "matroska")
    lines[:] = [line for line in lines if not line.startswith("1,")]
    with pytest.raises(ValueError, match="音视频缺失"):
        equivalence._tracks(parts, "matroska")


@pytest.mark.parametrize(
    ("mkv", "ts", "evidence", "ok"),
    [
        (2, 2, "verified", True),
        (2, 0, "verified", True),
        (0, 1, "verified", True),
        (-1, 0, "verified", False),
        (0, -1, "verified", False),
        (3, 0, "verified", False),
        (0, 3, "verified", False),
        (2, 2, "missing", False),
        (2, 2, "actual_gap", False),
        (2, 2, "wrong_spool", False),
        (2, 2, "wrong_end", False),
        (2, 2, "wrong_start", False),
    ],
)
def test_preview_boundaries(tmp_path: Path, mkv: int, ts: int, evidence: str, ok: bool) -> None:
    import time

    from finintel.recording.cleanup_preview import inspect_run
    from finintel.recording.replicas import CoverageError, rebuild
    from finintel.recording.rolling import publish_manifest, sealed_digest

    folder = tmp_path.resolve()
    run = RecordingRun(id=uuid4(), session_id=uuid4(), fence=1, run_no=1)
    rows: list[list[Any]] = []
    videos = []
    for kind, offset in (("video", mkv), ("spool", ts)):
        for i, (start, end) in enumerate([(100, 600), (600 + offset, 1100)]):
            name = f"{kind}-{i:06}." + ("mkv" if kind == "video" else "ts")
            (folder / name).write_bytes(b"abc")
            digest = sealed_digest(folder / name)
            if kind == "video":
                videos.append(dict(name=name, digest=digest, size=3, start_ms=start, end_ms=end))
            rows.append([name, start, end, 3])
    data: dict[str, Any] = {
        "run": str(run.id),
        "session": str(run.session_id),
        "fence": 1,
        "videos": videos,
        "segments": rows,
        "spool_sha256": [digest, digest],
        "spool_gaps": [[600, 600 + ts]] if ts > 0 else [],
        "media_gap_validation": "VERIFIED",
        "media_gaps": [],
    }
    if evidence == "wrong_end":
        rows[-1][2] -= 1
    if evidence == "wrong_start":
        rows[-2][1] += 1
    if evidence == "wrong_spool":
        data["spool_gaps"] = []
    if evidence == "missing":
        del data["media_gap_validation"]
    run.process_info = {
        "start_ms": 100,
        "last_end_ms": 1100,
        "media_gap_validation": "VERIFIED",
        "media_gaps": [{"start_ms": 600, "end_ms": 602}] if evidence == "actual_gap" else [],
        "manifest_sha256": publish_manifest(folder / "manifest.json", data),
    }
    if not ok:
        with pytest.raises(CoverageError):
            inspect_run(folder, run, deadline=time.monotonic() + 1, remaining=4)
        return
    groups, offsets = inspect_run(folder, run, deadline=time.monotonic() + 1, remaining=4)
    assert [(g.kind, g.size_bytes, g.equivalence) for g in groups] == [
        ("MKV", 6, "ARCHIVE"),
        ("TS", 6, "UNCHECKED"),
    ]
    assert (offsets.video, offsets.spool, offsets.maximum_ms) == (
        int(mkv > 0),
        int(ts > 0),
        max(mkv, ts),
    )
    destination = folder / "isolated"
    destination.mkdir()
    with pytest.raises(ValueError, match="不能证明逐字节重建"):
        rebuild(folder, run, destination, include_input=False)
    assert not list(destination.iterdir())


def test_preview_yields_to_another_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """第二次运行开始文件检查前出现其他博主保护，第一批数字也必须撤下。"""
    from unittest.mock import AsyncMock, MagicMock

    from finintel.recording import cleanup_preview as preview
    from finintel.recording.replicas import Boundaries

    runs = [
        RecordingRun(id=uuid4(), run_no=i, fence=i, state="STOPPED", process_info={})
        for i in (1, 2)
    ]
    monkeypatch.setattr(preview, "_snapshot", AsyncMock(return_value=([], runs)))
    monkeypatch.setattr(preview, "page_snapshot", AsyncMock())
    monkeypatch.setattr(preview, "recording_protected", AsyncMock(return_value=True))
    row = preview.ReplicaGroup(
        run_no=1,
        kind="TS",
        count=1,
        size_bytes=123,
        allocated_bytes=None,
        equivalence="UNCHECKED",
        reconstruction="UNCHECKED",
    )
    inspect = MagicMock(return_value=([row], Boundaries(0, 1, 2)))
    monkeypatch.setattr(preview, "inspect_run", inspect)
    result = asyncio.run(preview.cleanup_preview(MagicMock(), tmp_path, uuid4()))
    assert inspect.call_count == 1
    assert result.blocks == ["核对期间出现录制保护，已停止文件检查"]
    assert not result.groups
    assert result.candidate_bytes is None
    assert result.releasable_bytes == 0


def test_preview_explains_each_run_without_exposing_logs() -> None:
    from finintel.recording.cleanup_preview import _verification_blocks

    run = RecordingRun(
        run_no=2,
        process_info={
            "manifest": "manifest.json",
            "media_gap_validation": "VERIFIED",
            "media_gaps": [dict(start_ms=3363898, end_ms=3365342, reason="MEDIA_DISCONTINUITY")],
            "audio_unverified_batches": [0, 62],
        },
    )
    reasons = _verification_blocks(run)
    assert len(reasons) == 2
    assert all(reason.startswith("第 2 次运行") for reason in reasons)
    assert "第 1 批（编号 0）" in reasons[0]
    assert "第 63 批（编号 62）" in reasons[0]
    assert "00:56:03.898 至 00:56:05.342" in reasons[1]
    run.process_info = {
        "independent_video_recovery": True,
        "media_validation_state": "PARTIAL",
        "tail_unverified": True,
        "stop_error_stage": "private",
        "media_gaps": [],
        "media_gap_validation": "VERIFIED",
    }
    summary = " ".join(_verification_blocks(run))
    assert "恢复录像登记" in summary
    assert "尾段尚未核验" in summary
    assert "部分核验" in summary
    assert "private" not in summary
    run.process_info.update(
        audio_unverified_batches=["private"], media_gaps=[{"start_ms": "private"}]
    )
    assert "private" not in str(_verification_blocks(run))


def test_flv_rebuild_uses_archive_bytes_and_consumes_both_tracks() -> None:
    from io import BytesIO

    from finintel.recording.native_replay import _restore, _transfer

    header = b"FLV" + bytes(10)

    def tag(kind: int, data: bytes) -> bytes:
        return (
            bytes([kind]) + len(data).to_bytes(3) + bytes(7) + data + (len(data) + 11).to_bytes(4)
        )

    def stream(v: bytes, a: bytes) -> bytes:
        return header + tag(9, b"\x17\x01\0\0\0" + v) + tag(8, b"\xaf\x01" + a)

    source = stream(b"bad", b"xx")
    packed = BytesIO()
    _transfer(BytesIO(source), packed)
    assert b"bad" not in packed.getvalue()
    assert b"xx" not in packed.getvalue()
    # 音视频负载任意改变但包长相同，独立封装信息应逐字节相同。
    other = BytesIO()
    _transfer(BytesIO(stream(b"abc", b"de")), other)
    assert packed.getvalue() == other.getvalue()
    out = BytesIO()
    assert _restore(BytesIO(source), BytesIO(b"abc"), BytesIO(b"de"), out) == len(source) - 5
    assert out.getvalue() == stream(b"abc", b"de")
    for video, audio in [(b"ab", b"de"), (b"abc", b"def"), (b"abcd", b"de"), (b"abc", b"d")]:
        with pytest.raises(ValueError, match="MKV"):
            _restore(BytesIO(source), BytesIO(video), BytesIO(audio), BytesIO())


@pytest.mark.parametrize("independent", [False, True])
@pytest.mark.parametrize("protect_at", [1, 2])
def test_native_review_yields_to_new_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, protect_at: int, independent: bool
) -> None:
    import signal

    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2] / "scripts"))
    import check_live_recovery as guard
    import check_native_replicas as cli

    root = tmp_path.resolve()
    media = root / "data/finintel-demo/media"
    media.mkdir(parents=True)
    rid = uuid4()
    (media / rid.hex).mkdir()
    monkeypatch.setattr(guard, "ROOT", root)
    monkeypatch.setattr(guard, "target", lambda: "fake")
    monkeypatch.setattr(guard, "docker", lambda *_: "bind false " + str(media))
    calls = 0

    def read(db: str, query: str, *args: str) -> dict[str, Any]:
        nonlocal calls
        if query == guard.CHECK:
            calls += 1
            return {"time": "now", "objects": [{"kind": "录制租约"}] if calls == protect_at else []}
        return {
            "id": str(rid),
            "fence": 2,
            "state": "STOPPED",
            "videos": [],
            "info": {
                "manifest": "manifest.json",
                "media_gaps": [],
                "media_gap_validation": "VERIFIED",
            },
        }

    def verify(*_: Any) -> None:
        signal.raise_signal(signal.SIGALRM)
        pytest.fail("录制保护生效后仍在读取媒体")

    monkeypatch.setattr(cli, "_read", read)
    monkeypatch.setattr(cli, "inspect_run", lambda *a, **kw: None)
    monkeypatch.setattr(cli, "read_archive_manifest", lambda *_: ({}, [], None))
    monkeypatch.setattr(cli, "verify_native_replicas", verify)
    monkeypatch.setattr(cli, "independent_check", verify)
    old = signal.getsignal(signal.SIGALRM)
    with pytest.raises(RuntimeError, match="录制受保护"):
        cli.check(uuid4(), 1, independent=independent)
    assert calls == protect_at
    assert signal.getsignal(signal.SIGALRM) == old
    assert signal.getitimer(signal.ITIMER_REAL) == (0, 0)


def test_native_replay_preserves_b_frames_split_tags_and_session_offset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from functools import partial

    from finintel.recording import continuous_processor
    from finintel.recording.equivalence import verify_native_replicas
    from finintel.recording.input_journal import InputJournal

    monkeypatch.setattr(
        continuous_processor, "InputJournal", partial(InputJournal, part_bytes=65537)
    )
    sample = _sample(15, "flv", b_frames=True)

    async def chunks() -> AsyncIterator[bytes]:
        for start in range(0, len(sample), 32768):
            yield sample[start : start + 32768]

    async def ready(ticket: Ticket) -> None:
        return None

    store = Store()
    session = Session(uuid4(), datetime.now(UTC), run_no=1, last_end_ms=123456)
    result = asyncio.run(
        RecorderSupervisor(tmp_path, store).capture(
            session,
            uuid4(),
            TrialStream(chunks(), continuous=True),
            start_ms=123456,
            before_start=ready,
        )
    )
    assert len(store.info["input_capture"]["parts"]) > 1
    run = RecordingRun(
        id=result.run_id,
        session_id=session.session_id,
        run_no=2,
        fence=store.ticket.fence,
        state=store.terminal,
        process_info={k: v for k, v in store.info.items() if k != "pending_final_sha256"},
    )
    folder = tmp_path.resolve() / run.id.hex
    proof = verify_native_replicas(folder, run)
    assert proof.video.packets == 375
    assert proof.ts_equal
    assert proof.input_equal
    assert proof.replay.exact_ts == 3
    _assert_independent_rebuild(tmp_path.resolve(), folder, run)
    # 相同长度的伪造片，即使摘要被写入一份新清单，复演仍按原生输出拒绝。
    from finintel.recording.rolling import publish_manifest, sealed_digest

    path = folder / "spool-000001.ts"
    contents = path.read_bytes()
    path.write_bytes(contents[:-1] + bytes([contents[-1] ^ 1]))
    manifest = folder / "manifest.json"
    doc = json.loads(manifest.read_bytes())
    doc["spool_sha256"][1] = sealed_digest(path)
    manifest.rename(folder / "original.json")
    run.process_info["manifest_sha256"] = publish_manifest(manifest, doc)
    with pytest.raises(ValueError, match="第 2 片 TS 未能逐字节重建"):
        verify_native_replicas(folder, run)


def _assert_independent_rebuild(root: Path, folder: Path, run: RecordingRun) -> None:
    from dataclasses import replace

    from finintel.recording.independent import NAME, prepare, rebuild
    from finintel.recording.input_journal import InputEvidence

    bundle, output = root / "bundle", root / "output"
    bundle.mkdir()
    output.mkdir()
    seal = prepare(folder, run, bundle)
    assert {p.name for p in bundle.iterdir()} == {NAME, "video-000000.mkv"}
    envelope = bundle / NAME
    proof = InputEvidence.from_metadata(run.process_info["input_capture"])
    assert envelope.stat().st_size < proof.size // 10
    # 完整移走合成源目录，断开相对路径和原清单。还原只使用 MKV 和封装文件。
    original = root / "unavailable"
    folder.rename(original)
    try:
        with pytest.raises(ValueError, match="代次"):
            rebuild(bundle, replace(seal, fence=seal.fence + 1), output)
        raw = envelope.read_bytes()
        # 缺少封装时严禁回退到原始输入，目录夹带其他文件也不能证明独立。
        envelope.rename(bundle / "capture-input.flv")
        with pytest.raises(FileNotFoundError):
            rebuild(bundle, seal, output)
        envelope.write_bytes(raw)
        with pytest.raises(ValueError, match="独立目录"):
            rebuild(bundle, seal, output)
        (bundle / "capture-input.flv").rename(root / "extra")
        envelope.write_bytes(raw[:-1])
        with pytest.raises(ValueError, match="摘要"):
            rebuild(bundle, seal, output)
        envelope.write_bytes(raw)
        clip = bundle / "video-000000.mkv"
        data = clip.read_bytes()
        clip.write_bytes(data[:-1])
        with pytest.raises(ValueError, match="正式录像摘要"):
            rebuild(bundle, seal, output)
        clip.write_bytes(data)
        rebuild(bundle, seal, output)
        for path in [*proof.paths(original), *original.glob("spool-*.ts")]:
            assert (output / path.name).read_bytes() == path.read_bytes()
        with pytest.raises(ValueError, match="空目录"):
            rebuild(bundle, seal, output)
    finally:
        original.rename(folder)


@pytest.mark.parametrize(
    ("out", "error", "status"),
    [
        (b"frame\n", b"error", 0),
        (b"frame\n", b"", 1),
        (b"missing-newline", b"", 0),
        (b"x" * 4097 + b"\n", b"", 0),
        (b"x" * 4097, b"", 0),
    ],
)
def test_framehash_rejects_partial_or_failed_process(
    monkeypatch: pytest.MonkeyPatch, out: bytes, error: bytes, status: int
) -> None:
    import sys

    from finintel.recording.equivalence import _packets

    launch = subprocess.Popen

    def fake(_: list[str], **kwargs: Any) -> subprocess.Popen[bytes]:
        code = f"import os;os.write(1,{out!r});os.write(2,{error!r});os._exit({status})"
        return launch([sys.executable, "-IB", "-c", code], **kwargs)

    monkeypatch.setattr(subprocess, "Popen", fake)
    with pytest.raises(ValueError, match=r"解码|媒体包证据"):
        list(_packets(Path("fixture"), "flv"))


@pytest.mark.parametrize("longer", [True, False])
def test_replay_requires_identical_packet_count(
    monkeypatch: pytest.MonkeyPatch, longer: bool
) -> None:
    from finintel.recording import equivalence

    def fake(*args: Any, decode: bool = True, **kwargs: Any) -> Any:
        yield "first"
        if longer == decode:
            yield "extra"

    monkeypatch.setattr(equivalence, "_packets", fake)
    with pytest.raises(ValueError, match="复演的逐包"):
        list(equivalence._lines(Path("clip.mkv"), "matroska", Path("replay"), None))


def test_native_preflight_reserves_workspace_before_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil
    from types import SimpleNamespace

    from finintel.recording import equivalence
    from finintel.recording.input_journal import InputEvidence

    size = 1024**3 + 1
    info = {"input_capture": InputEvidence(size, "a" * 64, "b" * 64).metadata()}
    run = RecordingRun(process_info=info)
    free = 5 * 1024**3 + size * 6
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=free - 1))
    with pytest.raises(ValueError, match="空间不足"):
        equivalence._materialize(tmp_path, run, info, tmp_path, native=True)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=free))
    with pytest.raises(ValueError, match="核验上限"):
        equivalence._materialize(tmp_path, run, info, tmp_path)
    other = {
        "input_capture": InputEvidence(
            size, "a" * 64, "b" * 64, name="capture-input.mp4", media_format="mp4"
        ).metadata()
    }
    with pytest.raises(ValueError, match="仅支持连续 FLV"):
        equivalence._materialize(
            tmp_path, RecordingRun(process_info=other), other, tmp_path, native=True
        )
    # 空间足够时继续检查原始关闭凭据，不因旧的总大小上限拒绝。
    with pytest.raises(FileNotFoundError):
        equivalence._materialize(tmp_path, run, info, tmp_path, native=True)
