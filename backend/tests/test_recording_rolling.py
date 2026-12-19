"""运行中 TS 交接与磁盘保护，不连接平台。"""

import asyncio
import hashlib
import json
import subprocess
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest

from finintel.recording.lease import Ticket
from finintel.recording.rolling import RollingPolicy, StoragePressure
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor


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
        assert store.info["audio_batches"] == 2
        assert store.info["manifest"] == "manifest.json"
        assert prefix.read_bytes() == before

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
