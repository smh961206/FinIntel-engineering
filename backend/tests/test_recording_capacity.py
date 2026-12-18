"""共享目录启动容量、持锁生命周期和异常路径。"""

import asyncio
import io
import os
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from finintel.recording import capacity
from finintel.recording.capacity import _reserve, reserve_capacity
from finintel.recording.rolling import RollingPolicy, StoragePressure


def test_shared_floor_and_reuse(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    disk = SimpleNamespace(free=179)
    monkeypatch.setattr(shutil, "disk_usage", lambda _: disk)
    high = RollingPolicy(reserve_bytes=100)
    low = RollingPolicy(reserve_bytes=50)
    with _reserve(tmp_path, high, 10):
        with pytest.raises(StoragePressure):
            _reserve(tmp_path, low, 10)
        disk.free += 1
        with _reserve(tmp_path, low, 10), pytest.raises(StoragePressure):
            _reserve(tmp_path, low, 1)
    with _reserve(tmp_path, low, 32):
        pass
    # 两路活跃和一次被拒绝的请求至多留下三个可复用槽。
    assert len(list((tmp_path / ".capacity").iterdir())) <= 3


def test_child_keeps_reservation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=40))
    policy = RollingPolicy(reserve_bytes=0)
    with _reserve(tmp_path, policy, 10) as handle:
        child = subprocess.Popen(
            [sys.executable, "-c", "import sys;sys.stdin.read()"],
            stdin=subprocess.PIPE,
            pass_fds=(handle.fileno(),),
        )
    try:
        with pytest.raises(StoragePressure):
            _reserve(tmp_path, policy, 1)
    finally:
        child.kill()
        child.communicate(timeout=5)
    with _reserve(tmp_path, policy, 10):
        pass


def test_invalid_active_slot(tmp_path: Path) -> None:
    policy = RollingPolicy(reserve_bytes=0)
    with _reserve(tmp_path, policy, 10) as slot:
        os.ftruncate(slot.fileno(), 1)
        with pytest.raises(StoragePressure):
            _reserve(tmp_path, policy, 10)
    with _reserve(tmp_path, policy, 10):
        pass
    (tmp_path / ".capacity" / ("a" * 32)).symlink_to(tmp_path / "other")
    with pytest.raises(StoragePressure):
        _reserve(tmp_path, policy, 10)
    assert not (tmp_path / "other").exists()


def test_cancel_during_admission(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    started = threading.Event()
    resume = threading.Event()
    handles: list[io.FileIO] = []

    def delayed(root: Path, policy: RollingPolicy, size: int) -> io.FileIO:
        handles.append(_reserve(root, policy, size))
        started.set()
        assert resume.wait(5)
        return handles[0]

    async def cancel() -> None:
        monkeypatch.setattr(capacity, "_reserve", delayed)
        task = asyncio.create_task(reserve_capacity(tmp_path, RollingPolicy(reserve_bytes=0), 10))
        assert await asyncio.to_thread(started.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        resume.set()
        async with asyncio.timeout(5):
            await asyncio.gather(*(t for t in asyncio.all_tasks() if t != asyncio.current_task()))
        assert handles[0].closed

    asyncio.run(cancel())


def test_concurrent_first_use(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(shutil, "disk_usage", lambda _: SimpleNamespace(free=200))
    policy = RollingPolicy(reserve_bytes=0)

    async def compete(root: Path) -> None:
        slots = await asyncio.gather(*(reserve_capacity(root, policy, 10) for _ in range(5)))
        try:
            with pytest.raises(StoragePressure):
                await reserve_capacity(root, policy, 1)
        finally:
            for slot in slots:
                slot.close()
        with await reserve_capacity(root, policy, 50):
            pass

    for i in range(5):
        root = tmp_path / str(i)
        root.mkdir()
        asyncio.run(compete(root))
