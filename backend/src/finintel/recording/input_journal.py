"""持续录制的单上游输入缓冲；FFmpeg 只读取已写入的 FLV 字节。"""

import asyncio
import hashlib
import json
import os
import shutil
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import Any

from .rolling import StoragePressure, publish_manifest, sealed_digest

INPUT_NAME = "capture-input.flv"
INPUT_MANIFEST = "capture-input.json"
READ_SIZE = 128 * 1024
SYNC_BYTES = 1024 * 1024


@dataclass(frozen=True, slots=True)
class InputEvidence:
    size: int
    digest: str
    manifest_digest: str

    def metadata(self) -> dict[str, Any]:
        return {
            "name": INPUT_NAME,
            "size": self.size,
            "sha256": self.digest,
            "manifest_sha256": self.manifest_digest,
        }

    @classmethod
    def from_metadata(cls, value: object) -> "InputEvidence":
        if (
            not isinstance(value, dict)
            or value.get("name") != INPUT_NAME
            or type(value.get("size")) is not int
            or value["size"] <= 0
            or not isinstance(value.get("sha256"), str)
            or not isinstance(value.get("manifest_sha256"), str)
        ):
            raise ValueError("原始直播输入证据不符")
        return cls(value["size"], value["sha256"], value["manifest_sha256"])


async def _disk[T](operation: Callable[[], T]) -> T:
    # 取消 await 不会停止磁盘线程。释放录制锁和 fd 前必须等待该操作退出。
    task = asyncio.create_task(asyncio.to_thread(operation))
    try:
        return await asyncio.shield(task)
    finally:
        await asyncio.gather(task, return_exceptions=True)


class InputJournal:
    """有界磁盘缓冲，一个写者和一个独立读者；读者退出不关闭写者。"""

    def __init__(self, folder: Path, *, max_bytes: int, reserve_bytes: int):
        self.folder = folder
        self.max_bytes = max_bytes
        self.reserve_bytes = reserve_bytes
        self.fd = -1
        self.size = 0
        self.finished = False
        self.complete = False
        self.changed = asyncio.Event()
        self._digest = hashlib.sha256()

    def __enter__(self) -> "InputJournal":
        self.fd = os.open(
            self.folder / INPUT_NAME, os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600
        )
        return self

    def __exit__(self, *args: object) -> None:
        os.close(self.fd)
        self.fd = -1

    def _append(self, piece: bytes, *, sync: bool) -> None:
        if self.size + len(piece) > self.max_bytes:
            raise StoragePressure("原始直播缓冲达到容量上限")
        if sync and shutil.disk_usage(self.folder).free < self.reserve_bytes + len(piece):
            raise StoragePressure("原始直播缓冲空间不足")
        remaining = memoryview(piece)
        while remaining:
            written = os.write(self.fd, remaining)
            if not written:
                raise OSError("原始直播缓冲写入中断")
            remaining = remaining[written:]
        if sync:
            os.fsync(self.fd)

    async def capture(self, chunks: AsyncIterator[bytes]) -> None:
        clock = asyncio.get_running_loop().time
        last_sync = clock()
        synced_size = 0
        try:
            async for piece in chunks:
                if not piece:
                    continue
                sync = (
                    not self.size
                    or self.size + len(piece) - synced_size >= SYNC_BYTES
                    or clock() - last_sync >= 1
                )
                await _disk(partial(self._append, piece, sync=sync))
                self._digest.update(piece)
                self.size += len(piece)
                if sync:
                    last_sync, synced_size = clock(), self.size
                self.changed.set()
            await _disk(lambda: os.fsync(self.fd))
            self.complete = True
        finally:
            # 即使守卫、容量或任务取消终止输入，仍保存已经完整写入的证据。
            try:
                if self.size and not self.complete:
                    await _disk(lambda: os.fsync(self.fd))
            finally:
                self.finished = True
                self.changed.set()

    async def chunks(self) -> AsyncIterator[bytes]:
        position = 0
        while True:
            if position < self.size:
                size = min(READ_SIZE, self.size - position)
                data = await _disk(partial(os.pread, self.fd, size, position))
                if len(data) != size:
                    raise OSError("原始直播缓冲读取不完整")
                position += len(data)
                yield data
            elif self.finished:
                return
            else:
                self.changed.clear()
                await self.changed.wait()

    async def evidence(self, run: str, session: str, fence: int) -> InputEvidence:
        if not self.complete or not self.size or os.fstat(self.fd).st_size != self.size:
            raise ValueError("原始直播缓冲尚未完整关闭")
        digest = self._digest.hexdigest()
        marker = await _disk(
            lambda: publish_manifest(
                self.folder / INPUT_MANIFEST,
                {
                    "run": run,
                    "session": session,
                    "fence": fence,
                    "name": INPUT_NAME,
                    "size": self.size,
                    "sha256": digest,
                },
            )
        )
        return InputEvidence(self.size, digest, marker)


def verify_input(
    folder: Path, *, run: str, session: str, fence: int, evidence: InputEvidence
) -> Path:
    """恢复前复核完整关闭标记、运行代次、原始输入摘要和大小。"""
    marker = folder / INPUT_MANIFEST
    source = folder / INPUT_NAME
    if folder.is_symlink() or marker.is_symlink() or marker.stat().st_size > 4096:
        raise ValueError("原始直播清单不可用")
    if sealed_digest(marker) != evidence.manifest_digest or json.loads(marker.read_bytes()) != {
        "run": run,
        "session": session,
        "fence": fence,
        "name": INPUT_NAME,
        "size": evidence.size,
        "sha256": evidence.digest,
    }:
        raise ValueError("原始直播清单证据不符")
    if (
        source.is_symlink()
        or source.stat().st_size != evidence.size
        or sealed_digest(source) != evidence.digest
    ):
        raise ValueError("原始直播输入证据不符")
    return source
