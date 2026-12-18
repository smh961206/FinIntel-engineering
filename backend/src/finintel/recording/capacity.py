"""同一文件系统共享启动预算。槽位是否有效只由内核锁决定。"""

import asyncio
import fcntl
import io
import os
import re
import stat
import struct
import tempfile
import time
from pathlib import Path
from uuid import uuid4

from .rolling import RollingPolicy, StoragePressure

_RECORD = struct.Struct("!QQ")  # 本路预算、全盘保留线


def _open(directory: int, name: str, *, create: bool = False) -> io.FileIO:
    flags = os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK
    fd = os.open(name, flags | (os.O_CREAT | os.O_EXCL if create else 0), 0o600, dir_fd=directory)
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        os.close(fd)
        raise StoragePressure("容量预留文件异常")
    return io.FileIO(fd, "r+")


def _lock(file: io.FileIO | int) -> bool:
    try:
        fcntl.flock(file, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


def _allocate(directory: int, root: Path, policy: RollingPolicy, size: int) -> io.FileIO:
    available = None
    used = floor = 0
    for name in os.listdir(directory):
        if not re.fullmatch("[0-9a-f]{32}", name):
            raise StoragePressure("未知容量预留文件")
        with _open(directory, name) as slot:
            if _lock(slot):
                available = name
                continue
            budget, minimum = _RECORD.unpack(slot.read(_RECORD.size + 1))
            if not budget:
                raise StoragePressure("容量预留记录异常")
            used += budget
            floor = max(floor, minimum)

    # 目录锁覆盖扫描、复用与发布。关闭旧槽后只有当前进程能重新认领它。
    handle = _open(directory, available or uuid4().hex, create=available is None)
    try:
        if not _lock(handle):
            raise StoragePressure("容量预留冲突")
        record = _RECORD.pack(policy.startup_bytes(size), policy.reserve_bytes)
        if handle.write(record) != len(record):
            raise StoragePressure("容量预留写入不完整")
        handle.truncate(len(record))
        policy.admit(root, size, reserved=used, floor=floor)
        return handle
    except BaseException:
        handle.close()
        raise


def _pool(root: Path) -> Path:
    # Compose 的所有采集进程共享媒体挂载。独立运行时使用本机同用户临时目录。
    media = os.environ.get("FININTEL_MEDIA_DIR")
    device = root.stat().st_dev
    if media:
        base = Path(media)
        if not base.is_absolute():
            raise StoragePressure("媒体目录必须使用绝对路径")
        return base / f".capacity-v2-{device}"
    return Path(tempfile.gettempdir()) / f".finintel-capacity-{os.geteuid()}-{device}"


def _reserve(root: Path, policy: RollingPolicy, size: int) -> io.FileIO:
    try:
        policy.admit(root, size)
        path = _pool(root)
        path.mkdir(mode=0o700, exist_ok=True)
        directory = os.open(path, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            info = os.fstat(directory)
            if info.st_uid != os.geteuid() or info.st_mode & 0o077:
                raise StoragePressure("容量预留目录权限异常")
            deadline = time.monotonic() + 5
            while not _lock(directory):
                if time.monotonic() >= deadline:
                    raise StoragePressure("容量预留等待超时")
                time.sleep(0.01)
            return _allocate(directory, root, policy, size)
        finally:
            os.close(directory)
    except (OSError, struct.error) as exc:
        raise StoragePressure("无法核验录制容量预留") from exc


def _discard(task: asyncio.Task[io.FileIO]) -> None:
    if not task.cancelled() and task.exception() is None:
        task.result().close()


async def reserve_capacity(root: Path, policy: RollingPolicy, size: int) -> io.FileIO:
    """调用者用 with 持有返回值，禁止显式解锁，以便 FFmpeg 继承。"""
    task = asyncio.create_task(asyncio.to_thread(_reserve, root, policy, size))
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        task.add_done_callback(_discard)
        raise
