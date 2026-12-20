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
from tempfile import NamedTemporaryFile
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
    name: str = INPUT_NAME

    def metadata(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "size": self.size,
            "sha256": self.digest,
            "manifest_sha256": self.manifest_digest,
        }

    @classmethod
    def from_metadata(cls, value: object) -> "InputEvidence":
        if (
            not isinstance(value, dict)
            or type(value.get("size")) is not int
            or value["size"] <= 0
            or not isinstance(value.get("sha256"), str)
            or not isinstance(value.get("manifest_sha256"), str)
        ):
            raise ValueError("原始直播输入证据不符")
        name = value.get("name")
        if name not in (INPUT_NAME, f"capture-prefix-{value['size']}.flv"):
            raise ValueError("原始直播输入路径不符")
        return cls(value["size"], value["sha256"], value["manifest_sha256"], name)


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

    async def capture(
        self,
        chunks: AsyncIterator[bytes],
        *,
        checkpoint: Callable[[int, str], None] | None = None,
    ) -> None:
        clock = asyncio.get_running_loop().time
        last_sync = clock()
        synced_size = 0
        last_checkpoint = clock() - 5
        checkpoint_size = 0
        try:
            async for piece in chunks:
                if not piece:
                    continue
                commit = (
                    checkpoint is not None
                    and self.size + len(piece) > 13
                    and (clock() - last_checkpoint >= 5)
                )
                sync = commit or (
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
                if commit and checkpoint is not None:
                    # 这里只承诺已 fsync 的完整输入块，数据库写入须通过现有 fence。
                    checkpoint(self.size, self._digest.hexdigest())
                    last_checkpoint = clock()
                    checkpoint_size = self.size
            await _disk(lambda: os.fsync(self.fd))
            if checkpoint is not None and self.size > max(13, checkpoint_size):
                checkpoint(self.size, self._digest.hexdigest())
            self.complete = True
        finally:
            # 即使守卫、容量或任务取消终止输入，仍保存已经完整写入的证据。
            try:
                if self.size and not self.complete:
                    await _disk(lambda: os.fsync(self.fd))
                    if checkpoint is not None and self.size > max(13, checkpoint_size):
                        checkpoint(self.size, self._digest.hexdigest())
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
    if evidence.name not in (INPUT_NAME, f"capture-prefix-{evidence.size}.flv"):
        raise ValueError("原始直播输入路径不符")
    source = folder / evidence.name
    marker = source.with_suffix(".json")
    if folder.is_symlink() or marker.is_symlink() or marker.stat().st_size > 4096:
        raise ValueError("原始直播清单不可用")
    if sealed_digest(marker) != evidence.manifest_digest or json.loads(marker.read_bytes()) != {
        "run": run,
        "session": session,
        "fence": fence,
        "name": evidence.name,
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


def materialize_checkpoint(
    folder: Path, *, run: str, session: str, fence: int, checkpoint: object, reserve_bytes: int
) -> InputEvidence:
    """原录制锁已释放时仅复制数据库已提交摘要对应的连续前缀，原件保留。"""
    if (
        not isinstance(checkpoint, dict)
        or type(checkpoint.get("size")) is not int
        or checkpoint["size"] <= 13
        or not isinstance(checkpoint.get("sha256"), str)
    ):
        raise ValueError("原始直播检查点不可用")
    size, expected = checkpoint["size"], checkpoint["sha256"]
    source = folder / INPUT_NAME
    name = f"capture-prefix-{size}.flv"
    target = folder / name
    marker = target.with_suffix(".json")
    if folder.is_symlink() or source.is_symlink() or source.stat().st_size < size:
        raise ValueError("原始直播检查点长度不符")
    if not target.exists():
        if shutil.disk_usage(folder).free < reserve_bytes + size:
            raise StoragePressure("原始直播检查点恢复空间不足")
        digest = hashlib.sha256()
        with source.open("rb") as stream, NamedTemporaryFile(dir=folder) as temp:
            remaining = size
            while remaining:
                chunk = stream.read(min(remaining, 1024**2))
                if not chunk:
                    raise ValueError("原始直播检查点不完整")
                digest.update(chunk)
                temp.write(chunk)
                remaining -= len(chunk)
            if digest.hexdigest() != expected:
                raise ValueError("原始直播检查点摘要不符")
            temp.flush()
            os.fsync(temp.fileno())
            os.link(temp.name, target)
    if target.is_symlink() or target.stat().st_size != size or sealed_digest(target) != expected:
        raise ValueError("原始直播检查点摘要不符")
    data = {
        "run": run,
        "session": session,
        "fence": fence,
        "name": name,
        "size": size,
        "sha256": expected,
    }
    if not marker.exists():
        publish_manifest(marker, data)
    evidence = InputEvidence(size, expected, sealed_digest(marker), name)
    verify_input(folder, run=run, session=session, fence=fence, evidence=evidence)
    return evidence
