"""连续 FLV 录像的隔离复演。只借用原始封装信息，音视频负载来自正式 MKV。"""

import csv
import shutil
import subprocess
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import Any, BinaryIO, Protocol

from finintel.db.models import RecordingRun

from .flv_timeline import HEADER_SIZE, MAX_TAG_SIZE, FlvTimeline
from .input_journal import InputEvidence, verify_input
from .lease import Video
from .replicas import _fingerprint, read_archive_manifest
from .rolling import spool_bounds


@dataclass(frozen=True)
class NativeReplay:
    exact_ts: int
    envelope_bytes: int
    normalized_matches_input: bool


def _extract(folder: Path, videos: tuple[Video, ...], video: BinaryIO, audio: BinaryIO) -> None:
    # 每轨独立保留编码顺序。MKV 的 PTS 不能反推出所有 FLV DTS 或跨轨交错顺序。
    for clip in videos:
        args = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-threads",
            "1",
            "-protocol_whitelist",
            "file",
            "-f",
            "matroska",
            "-i",
            str(folder / clip.name),
            "-map",
            "0:v:0",
            "-c",
            "copy",
            "-f",
            "data",
            "pipe:1",
            "-map",
            "0:a:0",
            "-c",
            "copy",
            "-f",
            "data",
            f"pipe:{audio.fileno()}",
        ]
        result = subprocess.run(
            args,
            pass_fds=(audio.fileno(),),
            stdout=video,
            stderr=subprocess.PIPE,
            timeout=120,
            check=True,
        )
        if result.stderr:
            raise ValueError("正式录像提取异常")
    video.seek(0)
    audio.seek(0)


class _Reader(Protocol):
    def read(self, size: int, /) -> bytes: ...


def _transfer(source: _Reader, output: BinaryIO, tracks: dict[int, BinaryIO] | None = None) -> int:
    """打包时跳过全部媒体负载，解包时只从 MKV 的两条轨道读取负载。"""
    header = source.read(HEADER_SIZE)
    if len(header) != HEADER_SIZE or header[:3] != b"FLV":
        raise ValueError("缺少 FLV 文件头")
    output.write(header)
    overhead = len(header)
    while tag := source.read(11):
        size = int.from_bytes(tag[1:4])
        if len(tag) != 11 or not 2 <= size <= MAX_TAG_SIZE:
            raise ValueError("FLV 标签不完整")
        prefix = source.read(2)
        if len(prefix) != 2:
            raise ValueError("FLV 标签缺失")
        media = False
        if tag[0] == 9 and prefix[0] in (0x17, 0x27) and prefix[1] == 1:
            media = True
            prefix += source.read(3)
        elif tag[0] == 8 and prefix[0] >> 4 == 10 and prefix[1] == 1:
            media = True
        elif not (
            tag[0] == 18
            or (tag[0] == 9 and prefix[0] == 0x17 and prefix[1] in (0, 2))
            or (tag[0] == 8 and prefix[0] >> 4 == 10 and prefix[1] == 0)
        ):
            raise ValueError("无法识别的 FLV 封装")
        count = size - len(prefix)
        if count < 0 or (media and not count):
            raise ValueError("FLV 负载长度异常")
        overhead += 15 + len(prefix) + (0 if media else count)
        if overhead > 32 * 1024**2:
            raise ValueError("封装信息超限")
        output.write(tag + prefix)
        if media and tracks is None:
            if len(source.read(count)) != count:
                raise ValueError("FLV 媒体数据缺失")
        else:
            payload = tracks[tag[0]] if media and tracks is not None else source
            body = payload.read(count)
            if len(body) != count:
                raise ValueError("MKV 负载不足或封装信息缺失")
            output.write(body)
        trailer = (11 + size).to_bytes(4)
        if tracks is None:
            if source.read(4) != trailer:
                raise ValueError("FLV 标签长度不符")
        else:
            output.write(trailer)
    if tracks and any(track.read(1) for track in tracks.values()):
        raise ValueError("MKV 存在额外媒体包")
    return overhead


def _restore(source: BinaryIO, video: BinaryIO, audio: BinaryIO, output: BinaryIO) -> int:
    envelope = BytesIO()
    _transfer(source, envelope)
    envelope.seek(0)
    return _transfer(envelope, output, {9: video, 8: audio})


def _normalize(source: Path, normalized: Path) -> None:
    timeline = FlvTimeline(repair=True)
    with source.open("rb") as src, normalized.open("xb") as out:
        while chunk := src.read(128 * 1024):
            out.write(timeline.feed(chunk))
        out.write(timeline.finish())


def _segment(restored: Path, destination: Path) -> None:
    from .supervisor import _output

    args = [
        "ffmpeg",
        "-nostdin",
        "-v",
        "error",
        "-xerror",
        "-threads",
        "1",
        "-n",
        "-protocol_whitelist",
        "pipe",
        "-f",
        "flv",
        "-i",
        "pipe:0",
        *_output("video", "mkv", 60, resilient=True),
        *_output("spool", "ts", 6, resilient=True),
    ]
    # 整场重新分片按输入量分配超时，单片提取仍有独立上限。
    timeout = max(300, restored.stat().st_size / (2 * 1024**2))
    with restored.open("rb") as stream:
        result = subprocess.run(
            args, cwd=destination, stdin=stream, stderr=subprocess.PIPE, timeout=timeout, check=True
        )
    if result.stderr:
        raise ValueError("原生分片复演有错误输出")


def _check_segments(destination: Path, manifest: dict[str, Any], videos: tuple[Video, ...]) -> None:
    for kind, pieces in (
        ("video", manifest["segments"][: len(videos)]),
        ("spool", manifest["segments"][len(videos) :]),
    ):
        previous = None
        with (destination / f"{kind}.csv").open(newline="") as listing:
            for i, ((name, start, end), (filename, left, right, size)) in enumerate(
                zip(csv.reader(listing), pieces, strict=True)
            ):
                if name != filename or name != (
                    f"video-{i:06d}.mkv" if kind == "video" else f"spool-{i:06d}.ts"
                ):
                    raise ValueError("原生分片名称不符")
                bounds = spool_bounds(
                    start,
                    end,
                    videos[0].start_ms,
                    previous,
                    allow_gap=True,
                    adjacent=(destination / pieces[i - 1][0], destination / name) if i else None,
                )
                if bounds != (left, right):
                    raise ValueError("原生分片时间范围不符")
                previous = right
                if kind == "spool":
                    digest, *_, length = _fingerprint(destination, name)
                    if (digest, length) != (manifest["spool_sha256"][i], size):
                        raise ValueError(f"第 {i + 1} 片 TS 未能逐字节重建")


def rebuild_native_ts(
    folder: Path,
    run: RecordingRun,
    videos: tuple[Video, ...],
    proof: InputEvidence,
    source: Path,
    destination: Path,
) -> NativeReplay:
    """仅供隔离验证。调用方已核对归档、分卷及清单。不得作为独立回收依据。"""
    if proof.media_format != "flv" or destination.is_symlink() or any(destination.iterdir()):
        raise ValueError("仅允许向空目录复演连续 FLV")
    if shutil.disk_usage(destination).free < 5 * 1024**3 + proof.size * 5:
        raise ValueError("隔离复演空间不足")
    with TemporaryDirectory(dir=destination) as temp:
        normalized = Path(temp) / "normalized.flv"
        _normalize(source, normalized)
        expected = _fingerprint(Path(temp), normalized.name)[0]
        restored = Path(temp) / "restored.flv"
        with TemporaryFile(dir=temp) as video, TemporaryFile(dir=temp) as audio:
            _extract(folder, videos, video, audio)
            with normalized.open("rb") as src, restored.open("xb") as target:
                overhead = _restore(src, video, audio, target)
        if _fingerprint(Path(temp), restored.name)[0] != expected:
            raise ValueError("正式录像负载不能复现派生输入")
        _segment(restored, destination)
    manifest, current, _ = read_archive_manifest(folder, run)
    if current != videos or manifest.get("input_capture") != proof.metadata():
        raise ValueError("复演期间封存清单变化")
    verify_input(
        folder, run=str(run.id), session=str(run.session_id), fence=run.fence, evidence=proof
    )
    _check_segments(destination, manifest, videos)
    return NativeReplay(len(manifest["spool_sha256"]), overhead, expected == proof.digest)
