"""有限合成流的磁盘保护、已封存 TS 前缀和恢复检查。"""

import csv
import hashlib
import json
import os
import shutil
from dataclasses import asdict, dataclass
from decimal import Decimal
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Any

from .lease import Ticket, Video


class StoragePressure(RuntimeError):
    """保留所有在写和已封存媒体，拒绝继续占用存储。"""


@dataclass(frozen=True, slots=True)
class RollingPolicy:
    reserve_bytes: int = 128 * 1024**2
    max_spool_bytes: int = 128 * 1024**2
    readrate: int = 0
    feed_parts: int = 40

    def __post_init__(self) -> None:
        if type(self.feed_parts) is not int or not 1 <= self.feed_parts <= 3600:
            raise ValueError("合成流分块数必须在 1 到 3600 之间")
        if self.reserve_bytes < 0 or self.max_spool_bytes <= 0 or not 0 <= self.readrate <= 100:
            raise ValueError("磁盘保护或合成回放参数无效")

    @staticmethod
    def startup_bytes(size: int) -> int:
        return 4 * size

    def admit(self, root: Path, size: int, *, reserved: int = 0, floor: int = 0) -> None:
        # 输入已知，先按多路输出保守估算；不可视作文件系统配额。
        if size > self.max_spool_bytes or shutil.disk_usage(root).free < max(
            self.reserve_bytes, floor
        ) + reserved + self.startup_bytes(size):
            raise StoragePressure("录制空间不足，未启动 FFmpeg")

    def check(self, folder: Path) -> None:
        used = sum(p.stat().st_size for p in folder.glob("spool-*.ts"))
        if used > self.max_spool_bytes or shutil.disk_usage(folder).free < self.reserve_bytes:
            raise StoragePressure("录制磁盘保护已触发")


def publish_manifest(path: Path, data: dict[str, Any]) -> str:
    raw = json.dumps(data, separators=(",", ":")).encode()
    with NamedTemporaryFile(dir=path.parent) as stream:
        stream.write(raw)
        stream.flush()
        os.fsync(stream.fileno())
        os.link(stream.name, path)
    directory = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return hashlib.sha256(raw).hexdigest()


def sealed_digest(path: Path) -> str:
    if path.is_symlink() or not path.is_file() or path.stat().st_size == 0:
        raise ValueError("封存片不可用")
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
        os.fsync(stream.fileno())
    return digest


def spool_bounds(start: str, end: str, offset: int, previous: int | None) -> tuple[int, int]:
    """统一同一 FFmpeg TS 序列的毫秒边界，保留原始 CSV 和结束 PTS。"""
    left = offset + round(Decimal(start) * 1000)
    right = offset + round(Decimal(end) * 1000)
    # 分段器的结束时间包含包时长，下一片起点可能相差一个毫秒。
    # 只容纳同一运行内的这一精度差异，较大缺口或重叠仍拒绝封存。
    expected = offset if previous is None else previous
    tolerance = 0 if previous is None else 1
    if abs(left - expected) > tolerance or right <= max(left, expected):
        raise ValueError("滚动清单不连续")
    return expected, right


class RollingIndex:
    """FFmpeg CSV 记录与后继片同时存在，才认定前一片已经关闭。"""

    def __init__(self, folder: Path, ticket: Ticket, start_ms: int):
        self.folder = folder
        self.ticket = ticket
        self.start_ms = start_ms
        self.pieces: list[tuple[str, int, int, int]] = []
        self.digests: list[str] = []
        self.closed_videos: list[Video] = []

    def _closed_videos(self, end_ms: int) -> list[dict[str, Any]]:
        # 录像和 TS 切片边界可能不同。只认有后继文件且完全落入可信前缀的录像。
        path = self.folder / "video.csv"
        if path.is_file() and not path.is_symlink():
            with path.open(encoding="utf-8", newline="") as stream:
                rows = csv.reader(line for line in stream if line.endswith("\n"))
                for i, (name, start, end) in enumerate(rows):
                    if i < len(self.closed_videos):
                        continue
                    left = self.start_ms + round(Decimal(start) * 1000)
                    right = self.start_ms + round(Decimal(end) * 1000)
                    previous = self.closed_videos[-1].end_ms if i else self.start_ms
                    successor = self.folder / f"video-{i + 1:06d}.mkv"
                    if (
                        name != f"video-{i:06d}.mkv"
                        or left != previous
                        or not left < right <= end_ms
                        or not successor.is_file()
                        or successor.is_symlink()
                    ):
                        break
                    video = self.folder / name
                    self.closed_videos.append(
                        Video(name, sealed_digest(video), video.stat().st_size, left, right)
                    )
        return [asdict(video) for video in self.closed_videos]

    def checkpoint(self) -> dict[str, Any] | None:
        count = len(self.pieces)
        if not (self.folder / f"spool-{count + 5:06d}.ts").exists():
            return None
        with (self.folder / "spool.csv").open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(line for line in stream if line.endswith("\n")))
        target = len(rows) // 5 * 5
        if target > count and not (self.folder / f"spool-{target:06d}.ts").exists():
            target -= 5
        if target <= count:
            return None
        for i in range(count, target):
            name, start, end = rows[i]
            if name != f"spool-{i:06d}.ts":
                raise ValueError("滚动清单不连续")
            previous = self.pieces[-1][2] if i else None
            left, right = spool_bounds(start, end, self.start_ms, previous)
            path = self.folder / name
            self.digests.append(sealed_digest(path))
            self.pieces.append((name, left, right, path.stat().st_size))
        filename = f"rolling-{target // 5:06d}.json"
        digest = publish_manifest(
            self.folder / filename,
            {
                "session": str(self.ticket.session_id),
                "run": str(self.ticket.run_id),
                "fence": self.ticket.fence,
                "segments": self.pieces,
                "spool_sha256": self.digests,
            },
        )
        return {
            "manifest": filename,
            "manifest_sha256": digest,
            "audio_batches": target // 5,
            "last_end_ms": self.pieces[-1][2],
            "media_started": True,
            "sealed_videos": self._closed_videos(self.pieces[-1][2]),
        }

    def verify(self, segments: list[tuple[str, int, int, int]], digests: list[str]) -> None:
        if (
            segments[: len(self.pieces)] != self.pieces
            or digests[: len(self.digests)] != self.digests
        ):
            raise ValueError("已发布的 TS 前缀发生变化")
