"""同一运行的读者共享目录锁。清理只尝试一次独占，冲突时交由原计划重试。"""

import fcntl
import hashlib
import os
import re
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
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


# 约 15 Mbps 的 60 秒封存片会超过 100 MiB。此限额仅用于逐片读取。
MKV_LIMIT = 128 * 1024**2


@dataclass(frozen=True)
class VerifiedClip:
    stream: BinaryIO
    directory: int
    name: str
    meta: os.stat_result
    digest: str

    def check(self) -> None:
        current = os.fstat(self.stream.fileno())
        if (
            current.st_size != self.meta.st_size
            or current.st_mtime_ns != self.meta.st_mtime_ns
            or current.st_ctime_ns != self.meta.st_ctime_ns
            or not os.path.samestat(
                self.meta, os.stat(self.name, dir_fd=self.directory, follow_symlinks=False)
            )
        ):
            raise ValueError("读取期间录像发生变化")

    def rewind(self) -> BinaryIO:
        self.check()
        self.stream.seek(0)
        return self.stream


@contextmanager
def verified_clip(root: Path, relative: str, size: int, digest: str) -> Iterator[VerifiedClip]:
    """逐片流式校验。只把持有读锁的同一文件描述符传给媒体工具。"""
    if not re.fullmatch(r"[a-f0-9]{32}/(?:video|recovered-tail)-[0-9]{6}\.mkv", relative):
        raise ValueError("录像位置无效")
    path = root / relative
    with media_directory(path.parent) as directory:
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            meta = os.fstat(fd)
            if (
                not stat.S_ISREG(meta.st_mode)
                or not 0 < meta.st_size <= MKV_LIMIT
                or meta.st_size != size
            ):
                raise ValueError("录像大小不符")
            if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
                raise ValueError("录像摘要不符")
            clip = VerifiedClip(stream, directory, path.name, meta, digest)
            clip.check()
            yield clip
            clip.check()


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
