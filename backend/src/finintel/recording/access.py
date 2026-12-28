"""同一运行的读者共享目录锁。清理只尝试一次独占，冲突时交由原计划重试。"""

import fcntl
import hashlib
import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO
from uuid import UUID


def lock_fd(fd: int, *, exclusive: bool = False) -> None:
    fcntl.flock(fd, (fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH) | fcntl.LOCK_NB)
    if not os.fstat(fd).st_nlink:
        raise FileNotFoundError("媒体已移除")


@contextmanager
def media_directory(path: Path, *, exclusive: bool = False) -> Iterator[int]:
    # 按目录描述符逐级打开，不先 resolve，也不在检查后重新按完整路径打开。
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open(path.anchor or ".", flags)
    try:
        for part in path.parts[1:] if path.anchor else path.parts:
            if part == "..":
                raise NotADirectoryError
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        lock_fd(fd, exclusive=exclusive)
        if not os.path.samestat(os.fstat(fd), os.stat(path, follow_symlinks=False)):
            raise OSError("录制目录已被替换")
        yield fd
    finally:
        os.close(fd)


@contextmanager
def export_video(root: Path, run_id: UUID, sequence: int, digest: str) -> Iterator[BinaryIO]:
    """供已持有导出引用的读取端使用，直到流关闭才允许目录清理。"""
    if not 0 <= sequence <= 999999:
        raise ValueError("录像序号不符")
    with media_directory(root / run_id.hex) as directory:
        fd = os.open(
            f"video-{sequence:06d}.mkv",
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
            dir_fd=directory,
        )
        with os.fdopen(fd, "rb") as stream:
            if (
                not stat.S_ISREG(os.fstat(fd).st_mode)
                or hashlib.file_digest(stream, "sha256").hexdigest() != digest
            ):
                raise ValueError("导出录像摘要不符")
            stream.seek(0)
            yield stream


def sealed_bytes(folder: Path, name: str, limit: int) -> bytes:
    with media_directory(folder) as directory:
        fd = os.open(name, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            lock_fd(fd)
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or not 0 < info.st_size <= limit:
                raise ValueError("封存文件类型或大小不符")
            return stream.read(limit + 1)
