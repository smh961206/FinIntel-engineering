"""隔离目录内的封装断点、跨进程互斥和录制让行。"""

import asyncio
import hashlib
import os
import subprocess
import sys
import threading
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.db.models import MediaBlob, RecordingRun
from finintel.live_media_cleanup import LiveMediaCleanupPlan, _remove_plan_files
from finintel.recording import envelope_store as store
from finintel.recording.access import export_video, lock_fd, media_directory
from finintel.recording.dispatch import _read
from finintel.recording.independent import NAME
from finintel.recording.playback import _derive


@pytest.mark.parametrize("linked", [False, True])
def test_publish_interruptions(tmp_path: Path, linked: bool) -> None:
    folder = tmp_path.resolve()
    stage = folder / store._PENDING
    data = b"test-data"
    stage.write_bytes(data if linked else data[:3])
    final = folder / NAME
    if linked:
        os.link(stage, final)
    store._publish(folder, data)
    assert final.read_bytes() == data
    assert final.stat().st_nlink == 1
    assert not stage.exists()
    with pytest.raises(ValueError, match="冲突"):
        store._publish(folder, b"other")
    assert final.read_bytes() == data


def test_untrusted_stage(tmp_path: Path) -> None:
    folder = tmp_path.resolve()
    other = folder / "original"
    other.write_bytes(b"source")
    (folder / store._PENDING).symlink_to(other)
    with pytest.raises(OSError, match=r"(loop|symbolic links|symlink)"):
        store._publish(folder, b"source-more")
    assert other.read_bytes() == b"source"
    assert not (folder / NAME).exists()


def test_cleanup_cannot_race_readers(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    rid, other = uuid4(), uuid4()
    folder = root / rid.hex
    folder.mkdir()
    (root / other.hex).mkdir()
    clip = folder / "video-000000.mkv"
    raw = b"sample"
    clip.write_bytes(raw)
    digest = hashlib.sha256(raw).hexdigest()
    ts = folder / "spool-000000.ts"
    ts.write_bytes(raw)
    plan = LiveMediaCleanupPlan(uuid4(), (rid.hex,), (), (f"{rid.hex}/{clip.name}",), ())
    with (
        export_video(root, rid, 0, digest) as stream,
        media_directory(root / other.hex, exclusive=True),
    ):
        assert _read(folder, 0, [(0, 1, len(raw), digest)]) == (raw,)
        with pytest.raises(BlockingIOError):
            _remove_plan_files(root, plan)
        assert stream.read() == raw
        # 新进程不能获得现有读者的独占锁，其他运行不受牵连。
        result = subprocess.run(
            [
                sys.executable,
                "-c",
                """
import fcntl, os, sys
fd=os.open(sys.argv[1], os.O_RDONLY)
try:
    fcntl.flock(fd, fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError:
    sys.exit(33)
""",
                str(folder),
            ],
            timeout=5,
        )
        assert result.returncode == 33
    with media_directory(folder, exclusive=True):
        with pytest.raises(BlockingIOError):
            _read(folder, 0, [(0, 1, len(raw), digest)])
        with pytest.raises(BlockingIOError):
            _derive(root, MediaBlob(relative_path=f"{rid.hex}/{clip.name}"), root / "play", 0)
        with pytest.raises(BlockingIOError), export_video(root, rid, 0, digest):
            pytest.fail("独占期间不得启动导出")
    assert clip.exists()
    assert ts.exists()
    assert _remove_plan_files(root, plan)
    assert not folder.exists()
    assert (root / other.hex).is_dir()


def test_audio_lock_only_protects_same_blob(tmp_path: Path) -> None:
    root = tmp_path.resolve()
    shard = root / "audio" / "aa"
    shard.mkdir(parents=True)
    first, second = shard / "1.wav", shard / "2.wav"
    first.touch()
    second.touch()

    def plan(path: Path) -> LiveMediaCleanupPlan:
        return LiveMediaCleanupPlan(uuid4(), (), (), (str(path.relative_to(root)),), ())

    with first.open("rb") as stream:
        lock_fd(stream.fileno())
        with pytest.raises(BlockingIOError):
            _remove_plan_files(root, plan(first))
        assert _remove_plan_files(root, plan(second))
        assert first.exists()
    assert _remove_plan_files(root, plan(first))


def test_interrupt_when_another_recording_starts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stopped = threading.Event()

    def encode(
        folder: Path, run: RecordingRun, manifest: dict[str, object], stop: threading.Event
    ) -> None:
        assert stop.wait(5)
        stopped.set()

    monkeypatch.setattr(store, "encode", encode)
    monkeypatch.setattr(store, "recording_protected", AsyncMock(return_value=True))
    with pytest.raises(InterruptedError):
        asyncio.run(store._generate(MagicMock(), tmp_path, RecordingRun(), {}))
    assert stopped.is_set()
    assert not list(tmp_path.iterdir())


@pytest.mark.parametrize(
    "module",
    [
        "entrypoints.scheduler",
        "recording.independent",
        "recording.replicas",
        "recording.cleanup_preview",
    ],
)
def test_archive_readers_do_not_load_asr(module: str) -> None:
    # 在独立进程中模拟没有 ASR 客户端依赖的调度器镜像。
    subprocess.run(
        [
            sys.executable,
            "-B",
            "-c",
            f"import sys; sys.modules['httpx'] = None; import finintel.{module}",
        ],
        cwd=Path(__file__).resolve().parents[1] / "src",
        check=True,
    )
