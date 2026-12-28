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
from .packet_edges import aligned


class StoragePressure(RuntimeError):
    """保留所有在写和已封存媒体，拒绝继续占用存储。"""


class SpoolTimelineError(ValueError):
    """TS 时间轴重叠或非法顺序，不能把该批次作为连续内容发布。"""


@dataclass(frozen=True, slots=True)
class RollingPolicy:
    reserve_bytes: int = 128 * 1024**2
    max_spool_bytes: int = 128 * 1024**2
    readrate: int = 0
    feed_parts: int = 40
    max_output_bytes: int | None = None

    def __post_init__(self) -> None:
        if type(self.feed_parts) is not int or not 1 <= self.feed_parts <= 3600:
            raise ValueError("合成流分块数必须在 1 到 3600 之间")
        if self.max_output_bytes is not None and self.max_output_bytes < self.max_spool_bytes:
            raise ValueError("总输出上限小于 TS 上限")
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
        # 生产双输出，MKV 与 TS 同时占用空间。只计本运行的普通文件。
        total = used
        if self.max_output_bytes is not None:
            # 在线重放的旧媒体和候选文件仍占盘。正式文件由硬链接发布，按物理
            # inode 去重，避免同一已关闭媒体被重复计算。
            files = list(folder.iterdir())
            for directory in tuple(files):
                if (
                    directory.name.startswith((".processor-replay-", ".processor-failed-"))
                    and directory.is_dir()
                    and not directory.is_symlink()
                ):
                    files.extend(directory.iterdir())
            sizes = {}
            for path in files:
                if path.is_file() and not path.is_symlink():
                    stat = path.stat()
                    sizes[(stat.st_dev, stat.st_ino)] = stat.st_size
            total = sum(sizes.values())
        if (
            used > self.max_spool_bytes
            or (self.max_output_bytes is not None and total > self.max_output_bytes)
            or shutil.disk_usage(folder).free < self.reserve_bytes
        ):
            raise StoragePressure("录制磁盘保护已触发")


def live_rolling_policy(root: Path) -> RollingPolicy:
    # 真实直播的文件上限应由实际媒体卷容量决定。固定 8 GiB 可能在高码率
    # 长直播仍有充足磁盘的情况下强制停录。多个在录任务仍共用物理安全余量。
    reserve = 5 * 1024**3
    limit = max(1, shutil.disk_usage(root).total - reserve)
    return RollingPolicy(
        reserve_bytes=reserve,
        max_spool_bytes=limit,
        max_output_bytes=limit,
    )


def spool_inventory(manifest: dict[str, Any]) -> dict[str, int]:
    """仅统计最终清单已列的 TS，不再次扫描目录，也不推断未核验的尾片。"""
    pieces = manifest["segments"][len(manifest["videos"]) :]
    return {"ts_count": len(pieces), "ts_bytes": sum(piece[3] for piece in pieces)}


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


def spool_bounds(
    start: str,
    end: str,
    offset: int,
    previous: int | None,
    *,
    allow_gap: bool = False,
    adjacent: tuple[Path, Path] | None = None,
) -> tuple[int, int]:
    """统一同一 FFmpeg 分片序列的毫秒边界，保留原始 CSV 和结束 PTS。"""
    left = offset + round(Decimal(start) * 1000)
    right = offset + round(Decimal(end) * 1000)
    # 分段器的结束时间包含包时长，下一片起点可能相差一个毫秒。
    # 真实录制保留较大正向间隔；合成批次与反向重叠仍要求连续。
    expected = offset if previous is None else previous
    tolerance = 0 if previous is None else 1
    if (
        previous is not None
        and adjacent is not None
        and 2 <= previous - left <= 40
        and right > previous
        and aligned(*adjacent, left - offset, previous - offset)
    ):
        # 常态自动录制会遇到 TS 包装边界的小重叠；换线后的参考帧可落在
        # 相邻帧周期中间，实测24毫秒。只有两片已关闭文件的包时间、音轨和
        # 帧节奏全部吻合时才沿用前一可信终点，仍拒绝重播、倒序和更大偏差。
        return previous, right
    if (
        left < expected - tolerance
        or (left > expected + tolerance and (previous is None or not allow_gap))
        or right <= max(left, expected)
    ):
        raise SpoolTimelineError("滚动清单不连续")
    return (left if left > expected + tolerance else expected), right


def spool_gaps(records: list[Any], origin: int) -> list[list[int]]:
    gaps = []
    previous = origin
    for i, (_, left, right, _) in enumerate(records):
        if (
            type(left) is not int
            or type(right) is not int
            or not previous <= left < right
            or (i == 0 and left != origin)
        ):
            raise ValueError("TS 清单偏移异常")
        if left > previous:
            gaps.append([previous, left])
        previous = right
    return gaps


# 超过半个常规 TS 片长的断点单独发布直播窗口，避免播放器等待没有媒体的区间。
LIVE_WINDOW_BREAK_MS = 3000


def window_start(gaps: list[list[int]], origin: int) -> int:
    return next(
        (right for left, right in reversed(gaps) if right - left > LIVE_WINDOW_BREAK_MS),
        origin,
    )


class RollingIndex:
    """FFmpeg CSV 记录与后继片同时存在，才认定前一片已经关闭。"""

    def __init__(self, folder: Path, ticket: Ticket, start_ms: int):
        self.folder = folder
        self.ticket = ticket
        self.start_ms = start_ms
        self.pieces: list[tuple[str, int, int, int]] = []
        self.digests: list[str] = []
        self.closed_videos: list[Video] = []
        self.pending: list[tuple[int, int, int, str]] = []

    def _closed_videos(self, end_ms: int) -> list[dict[str, Any]]:
        # 录像和 TS 切片边界可能不同。只认有后继文件且完全落入可信前缀的录像。
        videos = list(self.closed_videos)
        path = self.folder / "video.csv"
        if path.is_file() and not path.is_symlink():
            with path.open(encoding="utf-8", newline="") as stream:
                rows = csv.reader(line for line in stream if line.endswith("\n"))
                for i, (name, start, end) in enumerate(rows):
                    if i < len(videos):
                        continue
                    if name != f"video-{i:06d}.mkv":
                        break
                    previous = videos[-1].end_ms if i else self.start_ms
                    if self.ticket.trial:
                        try:
                            left, right = spool_bounds(
                                start,
                                end,
                                self.start_ms,
                                previous if i else None,
                                allow_gap=True,
                                adjacent=(
                                    self.folder / f"video-{i - 1:06d}.mkv",
                                    self.folder / name,
                                )
                                if i
                                else None,
                            )
                        except SpoolTimelineError:
                            break
                    else:
                        left = self.start_ms + round(Decimal(start) * 1000)
                        right = self.start_ms + round(Decimal(end) * 1000)
                    successor = self.folder / f"video-{i + 1:06d}.mkv"
                    if (
                        name != f"video-{i:06d}.mkv"
                        or left < previous
                        or (not i and left != previous)
                        or not left < right <= end_ms
                        or not successor.is_file()
                        or successor.is_symlink()
                    ):
                        break
                    video = self.folder / name
                    videos.append(
                        Video(name, sealed_digest(video), video.stat().st_size, left, right)
                    )
        return [asdict(video) for video in videos]

    def checkpoint(self, *, publish_live: bool = False) -> dict[str, Any] | None:
        # 播放可逐片推进，恢复和音频任务仍只看五片一批的不可变清单。
        count = len(self.pieces)
        first_new = count + len(self.pending)
        required = first_new + 1 if publish_live else count + 5
        if not (self.folder / f"spool-{required:06d}.ts").exists():
            return self._refresh_closed_videos()
        with (self.folder / "spool.csv").open(encoding="utf-8", newline="") as stream:
            rows = list(csv.reader(line for line in stream if line.endswith("\n")))
        closed = len(rows)
        if not (self.folder / f"spool-{closed:06d}.ts").is_file():
            closed -= 1
        # 实播恢复积压时每次最多检查一批的新片，避免大量哈希/ffprobe 长时间占用核验器。
        limit = min(closed, first_new + 5) if publish_live else closed // 5 * 5
        target = limit // 5 * 5
        if limit <= first_new:
            return self._refresh_closed_videos()
        pending = list(self.pending)
        for i in range(first_new, limit):
            name, start, end = rows[i]
            if name != f"spool-{i:06d}.ts":
                raise SpoolTimelineError("滚动清单不连续")
            previous = self.pieces[-1][2] if self.pieces else None
            if pending:
                previous = pending[-1][1]
            left, right = spool_bounds(
                start,
                end,
                self.start_ms,
                previous,
                allow_gap=self.ticket.trial,
                adjacent=(self.folder / f"spool-{i - 1:06d}.ts", self.folder / name) if i else None,
            )
            path = self.folder / name
            digest = sealed_digest(path)
            pending.append((left, right, path.stat().st_size, digest))
        pieces = list(self.pieces)
        digests = list(self.digests)
        for i in range(count, target):
            left, right, size, digest = pending[i - count]
            pieces.append((f"spool-{i:06d}.ts", left, right, size))
            digests.append(digest)
        del pending[: target - count]
        preview = {"hls_tail": pending, "media_started": True} if publish_live else {}
        if target == count:
            self.pending = pending
            return {**preview, **(self._refresh_closed_videos() or {})} or None
        filename = f"rolling-{target // 5:06d}.json"
        gaps = spool_gaps(pieces, self.start_ms)
        videos = self._closed_videos(pieces[-1][2])
        digest = publish_manifest(
            self.folder / filename,
            {
                "session": str(self.ticket.session_id),
                "run": str(self.ticket.run_id),
                "fence": self.ticket.fence,
                "segments": pieces,
                "spool_sha256": digests,
                "spool_gaps": gaps,
            },
        )
        # 整次核验与清单落盘成功才推进内存索引；失败保留上一次已公布的前缀。
        self.pending, self.pieces, self.digests, self.closed_videos = (
            pending,
            pieces,
            digests,
            [Video(**video) for video in videos],
        )
        return {
            **preview,
            "manifest": filename,
            "manifest_sha256": digest,
            "audio_batches": target // 5,
            "last_end_ms": self.pieces[-1][2],
            "recorded_media_ms": sum(right - left for _, left, right, _ in pieces),
            "live_window_start_ms": window_start(gaps, self.start_ms),
            "media_started": True,
            "sealed_videos": videos,
            "live_start_ms": gaps[-1][1] if gaps else self.start_ms,
            "live_first_sequence": (
                next(i for i, piece in enumerate(self.pieces) if piece[1] == gaps[-1][1])
                if gaps
                else 0
            ),
        }

    def _refresh_closed_videos(self) -> dict[str, Any] | None:
        # MKV 切片的关闭和后继文件可能晚于对应 TS 批次。即使没有新 TS，
        # 已落入可信 TS 区间的闭合录像也应在当前 fence 下补充发布。
        if not self.pieces:
            return None
        videos = self._closed_videos(self.pieces[-1][2])
        if len(videos) <= len(self.closed_videos):
            return None
        self.closed_videos = [Video(**video) for video in videos]
        return {"sealed_videos": videos}

    def verify(self, segments: list[tuple[str, int, int, int]], digests: list[str]) -> None:
        for i, (left, right, size, digest) in enumerate(self.pending, len(self.pieces)):
            if (
                i >= len(segments)
                or i >= len(digests)
                or segments[i] != (f"spool-{i:06d}.ts", left, right, size)
                or digests[i] != digest
            ):
                raise ValueError("已发布的直播分片发生变化")
        if (
            segments[: len(self.pieces)] != self.pieces
            or digests[: len(self.digests)] != self.digests
        ):
            raise ValueError("已发布的 TS 前缀发生变化")
