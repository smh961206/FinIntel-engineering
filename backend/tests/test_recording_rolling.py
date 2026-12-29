"""运行中 TS 交接与磁盘保护，不连接平台。"""

import asyncio
import hashlib
import json
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from finintel.recording.lease import Ticket
from finintel.recording.rolling import (
    RollingIndex,
    RollingPolicy,
    SpoolTimelineError,
    StoragePressure,
)
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream


def test_independent_video_verification_accepts_b_frame_segment_boundaries(tmp_path: Path) -> None:
    from finintel.recording.supervisor import _output, verify_closed_videos

    source = tmp_path / "source.flv"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=17:duration=66",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=44100:duration=66",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-g",
            "34",
            "-bf",
            "2",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-f",
            "flv",
            str(source),
        ],
        check=True,
        timeout=30,
    )
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "flv",
            "-i",
            str(source),
            *_output("video", "mkv", 60, resilient=True),
        ],
        cwd=tmp_path,
        check=True,
        timeout=30,
    )
    videos, _ = verify_closed_videos(tmp_path, 0)
    assert len(videos) == 2
    assert videos[0].start_ms == 0
    assert videos[-1].end_ms >= 66000


def test_duplicate_source_timestamps_preserve_raw_and_publish_full_recording(
    tmp_path: Path,
) -> None:
    from finintel.recording.flv_continuity import timestamp, with_timestamp
    from finintel.recording.flv_timeline import FlvTimeline
    from finintel.recording.supervisor import verify_closed_videos

    source = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=96x64:rate=18:duration=66",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=24000:duration=66",
            "-c:v",
            "libx264",
            "-threads",
            "1",
            "-g",
            "36",
            "-bf",
            "2",
            "-sc_threshold",
            "0",
            "-c:a",
            "aac",
            "-f",
            "flv",
            "pipe:1",
        ],
        capture_output=True,
        check=True,
        timeout=30,
    ).stdout
    # 源视频的编码负载不变，制造相隔不同 B 帧的重复解码和展示时间戳。
    raw = bytearray(source[:13])
    position = 13
    count = 0
    prior: tuple[int, int] | None = None
    while position < len(source):
        size = int.from_bytes(source[position + 1 : position + 4])
        end = position + 15 + size
        tag = source[position:end]
        position = end
        if tag[0] == 9 and size >= 5 and tag[12] == 1:
            dts = timestamp(tag)
            pts = dts + int.from_bytes(tag[13:16], signed=True)
            count += 1
            if count in (122, 305, 310, 1180) and prior is not None:
                tag = with_timestamp(tag, prior[0])
                tag = tag[:13] + (prior[1] - prior[0]).to_bytes(3, "big", signed=True) + tag[16:]
            prior = dts, pts
        raw.extend(tag)

    clean = FlvTimeline(repair=True)
    assert clean.feed(source) == source
    assert clean.adjusted == 0

    class LiveStore(Store):
        async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
            self.info.update(info)
            self.ticket = Ticket(creator_id, session_id, uuid4(), 1, 1, True)
            return self.ticket

    async def run() -> None:
        store = LiveStore()

        async def chunks() -> Any:
            split = len(raw) * 3 // 4
            # 分块切过 FLV 标签，实测前 5 个 TS 能在上游 EOF 前发布。
            for pos in range(0, split, 8191):
                yield bytes(raw[pos : min(pos + 8191, split)])
            await asyncio.wait_for(store.prefix.wait(), timeout=15)
            assert store.terminal is None
            yield bytes(raw[split:])

        async def prepare(ticket: Ticket) -> None:
            return None

        result = await RecorderSupervisor(tmp_path, store).capture(
            Session(uuid4(), datetime.now(UTC)),
            uuid4(),
            TrialStream(chunks(), continuous=True),
            start_ms=0,
            before_start=prepare,
        )
        assert store.terminal == "STOPPED"
        assert store.info["derived_timestamps"]["version"] == 5
        assert store.info["derived_timestamps"]["adjusted_tags"] == 4
        assert store.info["input_elapsed_ms"] > 65000
        assert not store.info.get("media_validation_state")
        folder = tmp_path / result.run_id.hex
        assert (folder / "capture-input.flv").read_bytes() == raw
        videos, _ = verify_closed_videos(folder, 0)
        assert len(videos) == 2
        assert videos[-1].end_ms > 66000
        assert len(result.spools) >= 10

        def hashes(path: Path) -> dict[str, list[str]]:
            result = subprocess.run(
                [
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "packet=codec_type,data_hash",
                    "-show_data_hash",
                    "sha256",
                    "-of",
                    "json",
                    str(path),
                ],
                capture_output=True,
                check=True,
                timeout=15,
            )
            packets = json.loads(result.stdout)["packets"]
            return {
                track: [p["data_hash"] for p in packets if p["codec_type"] == track]
                for track in ("audio", "video")
            }

        expected = hashes(folder / "capture-input.flv")
        output: dict[str, list[str]] = {"audio": [], "video": []}
        for video in videos:
            for track, values in hashes(folder / video.name).items():
                output[track].extend(values)
        assert output == expected

    asyncio.run(run())


class Store:
    def __init__(self) -> None:
        self.prefix = asyncio.Event()
        self.info: dict[str, Any] = {}
        self.terminal: str | None = None

    async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
        self.ticket = Ticket(creator_id, session_id, uuid4(), 1, 1)
        return self.ticket

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        self.info.update(info)
        self.terminal = terminal
        if not terminal and "audio_batches" in info:
            self.prefix.set()


@pytest.fixture(scope="module")
def ts() -> bytes:
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=size=160x90:rate=5:duration=40",
            "-f",
            "lavfi",
            "-i",
            "sine=sample_rate=16000:duration=40",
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
            "mpegts",
            "pipe:1",
        ],
        check=True,
        stdout=subprocess.PIPE,
        timeout=15,
    ).stdout


def test_read_while_running(tmp_path: Path, ts: bytes) -> None:
    async def run() -> None:
        store = Store()
        supervisor = RecorderSupervisor(tmp_path, store, rolling=RollingPolicy(readrate=16))
        work = asyncio.create_task(
            supervisor.capture(Session(uuid4(), datetime.now(UTC)), uuid4(), ts, start_ms=0)
        )
        await asyncio.wait_for(store.prefix.wait(), timeout=6)
        assert not work.done()
        folder = tmp_path / store.ticket.run_id.hex
        assert not (folder / "manifest.json").exists()
        prefix = folder / store.info["manifest"]
        before = prefix.read_bytes()
        assert hashlib.sha256(before).hexdigest() == store.info["manifest_sha256"]
        batch = json.loads(before)
        assert len(batch["segments"]) == 5
        for row, digest in zip(batch["segments"], batch["spool_sha256"], strict=True):
            assert hashlib.sha256((folder / row[0]).read_bytes()).hexdigest() == digest
        result = await work
        assert len(result.spools) == 7
        assert store.info["ts_count"] == 7
        assert store.info["ts_bytes"] == sum(s.path.stat().st_size for s in result.spools)
        assert store.info["audio_batches"] == 2
        assert store.info["manifest"] == "manifest.json"
        assert prefix.read_bytes() == before

    asyncio.run(run())


@pytest.mark.parametrize("probe_timeout", [False, True])
def test_continuous_capture_survives_pending_spool_and_seals_video(
    tmp_path: Path,
    ts: bytes,
    monkeypatch: pytest.MonkeyPatch,
    probe_timeout: bool,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """实播共用入口：核验异常不会取消供流，最终独立封存完整 MKV。"""
    from finintel.db.models import RecordingRun
    from finintel.recording import supervisor as recording
    from finintel.recording.tail import _final

    flv = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "mpegts",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-f",
            "flv",
            "pipe:1",
        ],
        input=ts,
        check=True,
        capture_output=True,
        timeout=15,
    ).stdout
    checkpoint = RollingIndex.checkpoint
    sealed = recording._sealed

    def refuse(index: RollingIndex, *, publish_live: bool = False) -> Any:
        if (index.folder / "spool-000001.ts").exists():
            if probe_timeout:
                raise subprocess.TimeoutExpired("ffprobe", 1)
            raise SpoolTimelineError("模拟直播边界持续无法核验")
        return checkpoint(index, publish_live=publish_live)

    def refuse_final(folder: Path, kind: str, extension: str, start_ms: int, **kwargs: Any) -> Any:
        if kind == "spool":
            if probe_timeout:
                raise subprocess.TimeoutExpired("ffprobe", 1)
            raise SpoolTimelineError("模拟最终 TS 无法核验")
        return sealed(folder, kind, extension, start_ms, **kwargs)

    monkeypatch.setattr(RollingIndex, "checkpoint", refuse)
    monkeypatch.setattr(recording, "_sealed", refuse_final)

    class LiveStore(Store):
        def __init__(self) -> None:
            super().__init__()
            self.pending = asyncio.Event()

        async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
            self.info.update(info)
            self.ticket = Ticket(creator_id, session_id, uuid4(), 1, 1, True)
            return self.ticket

        async def update(
            self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
        ) -> None:
            await super().update(ticket, info, terminal=terminal)
            if info.get("media_validation_state") == "PENDING":
                self.pending.set()

    async def run() -> None:
        store = LiveStore()
        sent_tail = False

        async def chunks() -> Any:
            nonlocal sent_tail
            split = len(flv) * 3 // 4
            yield flv[:split]
            await asyncio.wait_for(store.pending.wait(), timeout=8)
            assert store.terminal is None
            yield flv[split:]
            sent_tail = True

        async def prepare(ticket: Ticket) -> None:
            return None

        result = await RecorderSupervisor(tmp_path, store).capture(
            Session(uuid4(), datetime.now(UTC)),
            uuid4(),
            TrialStream(chunks(), continuous=True),
            start_ms=0,
            before_start=prepare,
        )
        assert sent_tail
        assert store.terminal == "STOPPED"
        assert store.info["media_validation_state"] == "PARTIAL"
        assert store.info["audio_batches"] == 0
        assert not result.spools
        assert result.videos[-1].end_ms > 39_000
        folder = tmp_path / result.run_id.hex
        assert len(list(folder.glob("spool-*.ts"))) >= 6
        manifest = json.loads((folder / "manifest.json").read_bytes())
        assert manifest["spool_validation"]["verified_count"] == 0
        expected = "TimeoutExpired" if probe_timeout else "SpoolTimelineError"
        assert f"run={result.run_id} stage=SPOOL type={expected}" in caplog.text
        assert "模拟最终 TS" not in caplog.text
        identity = RecordingRun(
            id=result.run_id,
            session_id=store.ticket.session_id,
            fence=1,
            process_info={"start_ms": 0},
        )
        videos, batches, partial = _final(folder, identity, store.info["manifest_sha256"])
        assert partial
        assert batches == 0
        assert videos[-1].end_ms == result.videos[-1].end_ms

    asyncio.run(run())


def test_continuous_checkpoint_does_not_delay_lease_heartbeat(
    tmp_path: Path, ts: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    flv = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "mpegts",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-f",
            "flv",
            "pipe:1",
        ],
        input=ts,
        check=True,
        capture_output=True,
        timeout=15,
    ).stdout
    blocked, release = threading.Event(), threading.Event()
    original = RollingIndex.checkpoint

    def slow(index: RollingIndex, *, publish_live: bool = False) -> Any:
        if not blocked.is_set() and (index.folder / "spool-000001.ts").exists():
            blocked.set()
            if not release.wait(15):
                raise TimeoutError("测试等待心跳超时")
        return original(index, publish_live=publish_live)

    monkeypatch.setattr(RollingIndex, "checkpoint", slow)

    class LiveStore(Store):
        def __init__(self) -> None:
            super().__init__()
            self.heartbeat = asyncio.Event()

        async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
            self.ticket = Ticket(creator_id, session_id, uuid4(), 1, 1, True)
            return self.ticket

        async def update(
            self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
        ) -> None:
            await super().update(ticket, info, terminal=terminal)
            if (
                blocked.is_set()
                and not release.is_set()
                and {
                    "media_started",
                    "input_elapsed_ms",
                    "input_first_media_at",
                    "input_last_media_at",
                }
                <= set(info)
                and "input_checkpoint" not in info
                and info["media_started"] is True
                and type(info["input_elapsed_ms"]) is int
                and isinstance(info["input_first_media_at"], str)
                and isinstance(info["input_last_media_at"], str)
                and info["input_first_media_at"] <= info["input_last_media_at"]
            ):
                self.heartbeat.set()

    async def run() -> None:
        store = LiveStore()

        async def chunks() -> Any:
            split = len(flv) * 3 // 4
            yield flv[:split]
            try:
                await asyncio.wait_for(store.heartbeat.wait(), timeout=10)
                assert blocked.is_set()
                assert not release.is_set()
                yield flv[split:]
            finally:
                release.set()

        async def prepare(ticket: Ticket) -> None:
            return None

        result = await RecorderSupervisor(tmp_path, store).capture(
            Session(uuid4(), datetime.now(UTC)),
            uuid4(),
            TrialStream(chunks(), continuous=True),
            start_ms=0,
            before_start=prepare,
        )
        assert store.heartbeat.is_set()
        assert result.videos[-1].end_ms > 39_000
        assert store.terminal == "STOPPED"
        assert store.info["media_validation_state"] is None

    asyncio.run(run())


def test_low_space_before_launch(tmp_path: Path, ts: bytes) -> None:
    store = Store()
    recorder = RecorderSupervisor(tmp_path, store, rolling=RollingPolicy(reserve_bytes=2**62))
    with pytest.raises(StoragePressure, match="空间不足"):
        asyncio.run(recorder.capture(Session(uuid4(), datetime.now(UTC)), uuid4(), ts, start_ms=0))
    assert not list(tmp_path.iterdir())


def test_pressure_after_checkpoint(
    tmp_path: Path, ts: bytes, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = Store()

    def check(self: RollingPolicy, folder: Path) -> None:
        if store.prefix.is_set():
            raise StoragePressure("磁盘保护")

    monkeypatch.setattr(RollingPolicy, "check", check)
    supervisor = RecorderSupervisor(tmp_path, store, rolling=RollingPolicy(readrate=12))
    with pytest.raises(StoragePressure, match="磁盘保护"):
        asyncio.run(
            supervisor.capture(Session(uuid4(), datetime.now(UTC)), uuid4(), ts, start_ms=0)
        )
    folder = tmp_path / store.ticket.run_id.hex
    assert store.terminal == "FAILED"
    assert (folder / "rolling-000001.json").exists()
    assert not (folder / "manifest.json").exists()


def test_recovery_checks_creator_and_lease() -> None:
    from unittest.mock import AsyncMock, MagicMock

    from finintel.db.models import LiveSession, RecordingRun
    from finintel.db.session import Database
    from finintel.recording.lease import LeaseConflict, PgLeaseStore

    async def check() -> None:
        creator, session = uuid4(), uuid4()
        database = MagicMock(spec=Database)
        db = AsyncMock()
        database.session.return_value.__aenter__.return_value = db
        store = PgLeaseStore(database)
        db.get.return_value = LiveSession(creator_id=creator)
        with pytest.raises(LeaseConflict, match="归属"):
            await store.recovery_point(uuid4(), session)
        run = RecordingRun(
            process_info={"synthetic": True, "last_end_ms": 30064, "audio_batches": 1}
        )
        incomplete = RecordingRun(process_info={"synthetic": True, "last_end_ms": 30064})
        db.scalar.side_effect = [uuid4(), None, run, None, None, None, incomplete]
        with pytest.raises(LeaseConflict, match="租约"):
            await store.recovery_point(creator, session)
        assert await store.recovery_point(creator, session) == 30064
        assert await store.recovery_point(creator, session) is None
        with pytest.raises(LeaseConflict, match="无可信封存终点"):
            await store.recovery_point(creator, session)

    asyncio.run(check())


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_exact_free_space_thresholds(tmp_path: Path, delta: int) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    policy = RollingPolicy(reserve_bytes=1024, max_spool_bytes=256)
    disk = SimpleNamespace(free=1024 + 4 * 256 + delta)
    with patch("finintel.recording.rolling.shutil.disk_usage", return_value=disk):
        if delta < 0:
            with pytest.raises(StoragePressure, match="空间不足"):
                policy.admit(tmp_path, 256)
        else:
            policy.admit(tmp_path, 256)
        disk.free = 1024 + delta
        if delta < 0:
            with pytest.raises(StoragePressure, match="磁盘保护"):
                policy.check(tmp_path)
        else:
            policy.check(tmp_path)


def test_live_policy_uses_actual_volume_capacity_and_preserves_disk_floor(tmp_path: Path) -> None:
    from types import SimpleNamespace
    from unittest.mock import patch

    from finintel.recording.rolling import live_rolling_policy

    gib = 1024**3
    disk = SimpleNamespace(total=128 * gib, free=64 * gib)
    with patch("finintel.recording.rolling.shutil.disk_usage", return_value=disk):
        policy = live_rolling_policy(tmp_path)
        assert policy.max_spool_bytes == 123 * gib
        assert policy.max_output_bytes == 123 * gib
        # 以容量检查模拟超过旧 8 GiB 的输入规模，无需创建巨型测试文件。
        policy.admit(tmp_path, 9 * gib)
        disk.free = 5 * gib
        policy.check(tmp_path)
        disk.free -= 1
        with pytest.raises(StoragePressure, match="磁盘保护"):
            policy.check(tmp_path)


@pytest.mark.parametrize("delta", [-1, 0, 1])
def test_spool_limit_is_per_run_and_preserves_files(tmp_path: Path, delta: int) -> None:
    policy = RollingPolicy(reserve_bytes=0, max_spool_bytes=256)
    other = tmp_path / "other"
    other.mkdir()
    (other / "spool-000000.ts").write_bytes(bytes(257))
    (tmp_path / "video-000000.mkv").write_bytes(bytes(512))
    (tmp_path / "spool-000000.ts").write_bytes(bytes(128))
    tail = tmp_path / "spool-000001.ts"
    tail.write_bytes(bytes(128 + delta))
    if delta > 0:
        with pytest.raises(StoragePressure, match="空间不足"):
            policy.admit(tmp_path, 256 + delta)
        with pytest.raises(StoragePressure, match="磁盘保护"):
            policy.check(tmp_path)
    else:
        policy.admit(tmp_path, 256 + delta)
        policy.check(tmp_path)
    assert tail.read_bytes() == bytes(128 + delta)
    with pytest.raises(StoragePressure):
        policy.check(other)


@pytest.mark.parametrize("parts", [0, -1, 3601, True])
def test_synthetic_feed_parts_are_bounded(parts: int) -> None:
    with pytest.raises(ValueError, match="分块数"):
        RollingPolicy(feed_parts=parts)


def test_production_output_budget_includes_video_and_manifest(tmp_path: Path) -> None:
    policy = RollingPolicy(reserve_bytes=0, max_spool_bytes=100, max_output_bytes=200)
    (tmp_path / "spool-000000.ts").write_bytes(b"s" * 90)
    (tmp_path / "video-000000.mkv").write_bytes(b"v" * 100)
    manifest = tmp_path / "rolling-000001.json"
    manifest.write_bytes(b"m" * 10)
    policy.check(tmp_path)
    manifest.write_bytes(b"m" * 11)
    with pytest.raises(StoragePressure, match="磁盘保护"):
        policy.check(tmp_path)
    assert (tmp_path / "video-000000.mkv").stat().st_size == 100
