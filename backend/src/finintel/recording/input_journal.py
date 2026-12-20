"""持续录制的单上游输入缓冲；FFmpeg 只读取已写入的 FLV 字节。"""

import asyncio
import hashlib
import json
import os
import shutil
from collections.abc import AsyncIterator, Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from functools import partial
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .flv_continuity import FlvContinuityError
from .flv_timeline import FlvTimeline
from .rolling import StoragePressure, publish_manifest, sealed_digest

INPUT_NAME = "capture-input.flv"
INPUT_MANIFEST = "capture-input.json"
READ_SIZE = 128 * 1024
SYNC_BYTES = 1024 * 1024
PART_BYTES = 256 * 1024**2


class InputJournalWriteInterrupted(OSError):
    """原始输入缓冲写入未返回字节。"""


class InputJournalReadIncomplete(OSError):
    """原始输入缓冲实际读取字节数不足。"""


def input_name(media_format: str) -> str:
    suffix = {"flv": "flv", "mpegts": "ts", "mp4": "mp4"}[media_format]
    return f"capture-input.{suffix}"


def part_name(index: int, media_format: str = "flv") -> str:
    return input_name(media_format) if index == 0 else f"capture-input-{index:06d}.part"


@dataclass(frozen=True, slots=True)
class InputEvidence:
    size: int
    digest: str
    manifest_digest: str
    name: str = INPUT_NAME
    parts: tuple[int, ...] = ()
    media_format: str = "flv"

    def metadata(self) -> dict[str, Any]:
        data = {
            "name": self.name,
            "size": self.size,
            "sha256": self.digest,
            "manifest_sha256": self.manifest_digest,
        }
        if self.parts:
            data["parts"] = list(self.parts)
        if self.media_format != "flv":
            data["format"] = self.media_format
        return data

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
        media_format = value.get("format", "flv")
        if media_format not in ("flv", "mpegts", "mp4"):
            raise ValueError("原始直播输入封装不符")
        name = value.get("name")
        expected_name = input_name(media_format)
        suffix = Path(expected_name).suffix
        if name not in (expected_name, f"capture-prefix-{value['size']}{suffix}"):
            raise ValueError("原始直播输入路径不符")
        parts = value.get("parts", [])
        if (
            not isinstance(parts, list)
            or len(parts) > 65536
            or any(type(size) is not int or size <= 0 for size in parts)
            or (parts and (name != expected_name or len(parts) < 2 or sum(parts) != value["size"]))
        ):
            raise ValueError("原始直播输入分卷清单不符")
        return cls(
            value["size"],
            value["sha256"],
            value["manifest_sha256"],
            name,
            tuple(parts),
            media_format,
        )

    def paths(self, folder: Path) -> tuple[Path, ...]:
        if not self.parts:
            return (folder / self.name,)
        return tuple(folder / part_name(i, self.media_format) for i in range(len(self.parts)))


async def _disk[T](operation: Callable[[], T]) -> T:
    # 取消 await 不会停止磁盘线程。释放录制锁和 fd 前必须等待该操作退出。
    task = asyncio.create_task(asyncio.to_thread(operation))
    try:
        return await asyncio.shield(task)
    finally:
        await asyncio.gather(task, return_exceptions=True)


class InputJournal:
    """有界磁盘缓冲，一个写者和一个独立读者；读者退出不关闭写者。"""

    def __init__(
        self,
        folder: Path,
        *,
        max_bytes: int,
        reserve_bytes: int,
        part_bytes: int = PART_BYTES,
        media_format: str = "flv",
    ):
        if part_bytes <= 0:
            raise ValueError("原始直播分卷容量无效")
        self.folder = folder
        self.max_bytes = max_bytes
        self.reserve_bytes = reserve_bytes
        self.part_bytes = part_bytes
        self.media_format = media_format
        self.part_index = 0
        self.fd = -1
        self.size = 0
        self.finished = False
        self.complete = False
        self.changed = asyncio.Event()
        self._digest = hashlib.sha256()
        self.timeline = FlvTimeline(repair=False) if media_format == "flv" else None
        self.first_media_at: datetime | None = None
        self.last_media_at: datetime | None = None
        self._first_tick: float | None = None
        self._last_tick: float | None = None
        self._media_chunks = 0

    def closed_timing(self) -> dict[str, int] | None:
        """仅对完整关闭的原件记录单调接收跨度。该跨度不是可播放时长。"""
        if not self.complete or self._first_tick is None or self._last_tick is None:
            return None
        count = self._media_chunks
        if self.media_format == "flv":
            if not self.timeline or self.timeline.buffer or not self.timeline.header:
                return None
            count = self.timeline.media_tags
        return {
            "media_count": count,
            "receipt_ms": round((self._last_tick - self._first_tick) * 1000),
            "idle_ms": round((asyncio.get_running_loop().time() - self._last_tick) * 1000),
        }

    def __enter__(self) -> "InputJournal":
        self._open_part(0)
        return self

    def __exit__(self, *args: object) -> None:
        if self.fd >= 0:
            os.close(self.fd)
        self.fd = -1

    def _open_part(self, index: int) -> None:
        self.fd = os.open(
            self.folder / part_name(index, self.media_format),
            os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW,
            0o600,
        )
        self.part_index = index
        directory = os.open(self.folder, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)

    def _append(self, piece: bytes, *, sync: bool) -> None:
        if self.size + len(piece) > self.max_bytes:
            raise StoragePressure("原始直播缓冲达到容量上限")
        if sync and shutil.disk_usage(self.folder).free < self.reserve_bytes + len(piece):
            raise StoragePressure("原始直播缓冲空间不足")
        remaining = memoryview(piece)
        position = self.size
        while remaining:
            index, offset = divmod(position, self.part_bytes)
            if index != self.part_index:
                os.fsync(self.fd)
                os.close(self.fd)
                self.fd = -1
                self._open_part(index)
            written = os.write(self.fd, remaining[: self.part_bytes - offset])
            if not written:
                raise InputJournalWriteInterrupted("原始直播缓冲写入中断")
            remaining = remaining[written:]
            position += written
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
                arrived = datetime.now(UTC)
                tick = clock()
                previous_size = self.size
                previous_tags = self.timeline.media_tags if self.timeline is not None else None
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
                if self.timeline is not None:
                    try:
                        self.timeline.feed(piece)
                    except FlvContinuityError:
                        # 进度展示解析失败不能影响原始输入保存和检查点。
                        self.timeline = None
                media_received = (
                    (
                        self.timeline is not None
                        and previous_tags is not None
                        and self.timeline.media_tags > previous_tags
                    )
                    or self.media_format == "mpegts"
                    or (self.media_format == "mp4" and previous_size > 0)
                )
                if media_received:
                    self.first_media_at = self.first_media_at or arrived
                    self.last_media_at = arrived
                    if self._first_tick is None:
                        self._first_tick = tick
                    self._last_tick = tick
                    self._media_chunks += 1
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
                if self.size and not self.complete and self.fd >= 0:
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
                index, offset = divmod(position, self.part_bytes)
                size = min(READ_SIZE, self.size - position, self.part_bytes - offset)
                data = await _disk(partial(self._read, index, offset, size))
                if len(data) != size:
                    raise InputJournalReadIncomplete("原始直播缓冲读取不完整")
                position += len(data)
                yield data
            elif self.finished:
                return
            else:
                self.changed.clear()
                await self.changed.wait()

    def _read(self, index: int, offset: int, size: int) -> bytes:
        fd = os.open(self.folder / part_name(index, self.media_format), os.O_RDONLY | os.O_NOFOLLOW)
        try:
            return os.pread(fd, size, offset)
        finally:
            os.close(fd)

    async def evidence(self, run: str, session: str, fence: int) -> InputEvidence:
        if not self.complete or not self.size:
            raise ValueError("原始直播缓冲尚未完整关闭")
        sizes = tuple(
            min(self.part_bytes, self.size - offset)
            for offset in range(0, self.size, self.part_bytes)
        )
        if any(
            (self.folder / part_name(i, self.media_format)).stat().st_size != n
            for i, n in enumerate(sizes)
        ):
            raise ValueError("原始直播分卷长度不符")
        parts = sizes if len(sizes) > 1 else ()
        digest = self._digest.hexdigest()
        marker = await _disk(
            lambda: publish_manifest(
                self.folder / INPUT_MANIFEST,
                {
                    "run": run,
                    "session": session,
                    "fence": fence,
                    "name": input_name(self.media_format),
                    "size": self.size,
                    "sha256": digest,
                    **({"parts": list(parts)} if parts else {}),
                    **({"format": self.media_format} if self.media_format != "flv" else {}),
                },
            )
        )
        return InputEvidence(
            self.size, digest, marker, input_name(self.media_format), parts, self.media_format
        )


def verify_closed_marker(
    folder: Path, *, run: str, session: str, fence: int, evidence: InputEvidence
) -> Path:
    """快速复核关闭清单归属及每卷长度，内容摘要留给后台恢复核验。"""
    expected_name = input_name(evidence.media_format)
    if evidence.name not in (
        expected_name,
        f"capture-prefix-{evidence.size}{Path(expected_name).suffix}",
    ):
        raise ValueError("原始直播输入路径不符")
    source = folder / evidence.name
    marker = source.with_suffix(".json")
    if folder.is_symlink() or marker.is_symlink() or marker.stat().st_size > 1024**2:
        raise ValueError("原始直播清单不可用")
    if sealed_digest(marker) != evidence.manifest_digest or json.loads(marker.read_bytes()) != {
        "run": run,
        "session": session,
        "fence": fence,
        "name": evidence.name,
        "size": evidence.size,
        "sha256": evidence.digest,
        **({"parts": list(evidence.parts)} if evidence.parts else {}),
        **({"format": evidence.media_format} if evidence.media_format != "flv" else {}),
    }:
        raise ValueError("原始直播清单证据不符")
    paths = evidence.paths(folder)
    sizes = evidence.parts or (evidence.size,)
    for path, size in zip(paths, sizes, strict=True):
        if path.is_symlink() or not path.is_file() or path.stat().st_size != size:
            raise ValueError("原始直播输入证据不符")
    return source


def verify_input(
    folder: Path, *, run: str, session: str, fence: int, evidence: InputEvidence
) -> Path:
    """恢复前复核完整关闭标记、运行代次、原始输入摘要和大小。"""
    source = verify_closed_marker(folder, run=run, session=session, fence=fence, evidence=evidence)
    digest = hashlib.sha256()
    for path in evidence.paths(folder):
        with path.open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024**2), b""):
                digest.update(chunk)
    if digest.hexdigest() != evidence.digest:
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
    media_format = checkpoint.get("format", "flv")
    if media_format not in ("flv", "mpegts", "mp4"):
        raise ValueError("原始直播检查点封装不符")
    source = folder / input_name(media_format)
    name = f"capture-prefix-{size}{source.suffix}"
    target = folder / name
    marker = target.with_suffix(".json")
    if folder.is_symlink() or source.is_symlink():
        raise ValueError("原始直播检查点长度不符")
    if not target.exists():
        if shutil.disk_usage(folder).free < reserve_bytes + size:
            raise StoragePressure("原始直播检查点恢复空间不足")
        digest = hashlib.sha256()
        with NamedTemporaryFile(dir=folder) as temp:
            remaining = size
            index = 0
            while remaining:
                part = folder / part_name(index, media_format)
                if part.is_symlink() or not part.is_file() or part.stat().st_size <= 0:
                    raise ValueError("原始直播检查点不完整")
                part_remaining = min(remaining, part.stat().st_size)
                with part.open("rb") as stream:
                    while part_remaining:
                        chunk = stream.read(min(part_remaining, 1024**2))
                        if not chunk:
                            raise ValueError("原始直播检查点不完整")
                        digest.update(chunk)
                        temp.write(chunk)
                        part_remaining -= len(chunk)
                        remaining -= len(chunk)
                index += 1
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
        **({"format": media_format} if media_format != "flv" else {}),
    }
    if not marker.exists():
        publish_manifest(marker, data)
    evidence = InputEvidence(size, expected, sealed_digest(marker), name, media_format=media_format)
    verify_input(folder, run=run, session=session, fence=fence, evidence=evidence)
    return evidence
