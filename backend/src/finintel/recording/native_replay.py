"""连续 FLV 录像的隔离复演。只借用原始封装信息，音视频负载来自正式 MKV。"""

import csv
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import BinaryIO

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


def _restore(source: BinaryIO, video: BinaryIO, audio: BinaryIO, output: BinaryIO) -> int:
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
        stream = None
        if tag[0] == 9 and prefix[0] in (0x17, 0x27) and prefix[1] == 1:
            stream = video
            prefix += source.read(3)
        elif tag[0] == 8 and prefix[0] >> 4 == 10 and prefix[1] == 1:
            stream = audio
        elif not (
            tag[0] == 18
            or (tag[0] == 9 and prefix[0] == 0x17 and prefix[1] in (0, 2))
            or (tag[0] == 8 and prefix[0] >> 4 == 10 and prefix[1] == 0)
        ):
            raise ValueError("无法识别的 FLV 封装")
        count = size - len(prefix)
        if count < 0 or (stream and count == 0):
            raise ValueError("FLV 负载长度异常")
        if stream:
            # 跳过输入中的媒体字节。原始分卷仅提供头、配置、时间戳及包长度。
            source.seek(count, 1)
            body = stream.read(count)
        else:
            body = source.read(count)
        overhead += 15 + len(prefix) + (0 if stream else count)
        if len(body) != count or overhead > 32 * 1024**2:
            raise ValueError("MKV 负载不足或封装信息超限")
        trailer = source.read(4)
        if trailer != (11 + size).to_bytes(4):
            raise ValueError("FLV 标签长度不符")
        output.write(tag + prefix + body + trailer)
    if video.read(1) or audio.read(1):
        raise ValueError("MKV 存在额外媒体包")
    return overhead


def rebuild_native_ts(
    folder: Path,
    run: RecordingRun,
    videos: tuple[Video, ...],
    proof: InputEvidence,
    source: Path,
    destination: Path,
) -> NativeReplay:
    """仅供隔离验证。调用方已核对归档、分卷及清单。不得作为独立回收依据。"""
    from .supervisor import _output

    if proof.media_format != "flv" or destination.is_symlink() or any(destination.iterdir()):
        raise ValueError("仅允许向空目录复演连续 FLV")
    if shutil.disk_usage(destination).free < 5 * 1024**3 + proof.size * 5:
        raise ValueError("隔离复演空间不足")
    timeline = FlvTimeline(repair=True)
    with TemporaryDirectory(dir=destination) as temp:
        normalized = Path(temp) / "normalized.flv"
        with source.open("rb") as src, normalized.open("xb") as out:
            while chunk := src.read(128 * 1024):
                out.write(timeline.feed(chunk))
            out.write(timeline.finish())
        expected = _fingerprint(Path(temp), normalized.name)[0]
        restored = Path(temp) / "restored.flv"
        with TemporaryFile(dir=temp) as video, TemporaryFile(dir=temp) as audio:
            _extract(folder, videos, video, audio)
            with normalized.open("rb") as src, restored.open("xb") as target:
                overhead = _restore(src, video, audio, target)
        if _fingerprint(Path(temp), restored.name)[0] != expected:
            raise ValueError("正式录像负载不能复现派生输入")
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
        with restored.open("rb") as stream:
            result = subprocess.run(
                args, cwd=destination, stdin=stream, stderr=subprocess.PIPE, timeout=300, check=True
            )
        if result.stderr:
            raise ValueError("原生分片复演有错误输出")
    manifest, current, _ = read_archive_manifest(folder, run)
    if current != videos or manifest.get("input_capture") != proof.metadata():
        raise ValueError("复演期间封存清单变化")
    verify_input(
        folder, run=str(run.id), session=str(run.session_id), fence=run.fence, evidence=proof
    )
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
    return NativeReplay(len(manifest["spool_sha256"]), overhead, expected == proof.digest)
