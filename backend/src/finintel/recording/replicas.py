"""ADR-322. 从正式 MKV 逐字节复现临时录像。无法复现时原件继续保留。"""

import hashlib
import json
import os
import stat
import subprocess
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, Literal

from finintel.db.models import RecordingRun

from .diagnostics import _folder
from .dispatch import _sealed_bytes
from .input_journal import InputEvidence, input_name, verify_input
from .lease import Video
from .media_discontinuity import scan_media_gaps
from .rolling import spool_gaps

type Kind = Literal["ts", "input"]


@dataclass(frozen=True)
class Replica:
    name: str
    kind: Kind
    digest: str
    size: int
    start_ms: int
    end_ms: int
    device: int
    inode: int
    modified: int


def _identity(directory: int, name: str) -> tuple[int, int, int, int]:
    meta = os.stat(name, dir_fd=directory, follow_symlinks=False)
    if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size <= 0:
        raise ValueError("媒体不是独占普通文件")
    return meta.st_dev, meta.st_ino, meta.st_mtime_ns, meta.st_size


def _fingerprint(folder: Path, name: str) -> tuple[str, int, int, int, int]:
    if Path(name).name != name:
        raise ValueError("媒体路径不符")
    with _folder(folder) as directory:
        identity = _identity(directory, name)
        fd = os.open(name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        with os.fdopen(fd, "rb") as stream:
            digest = hashlib.file_digest(stream, "sha256").hexdigest()
        if _identity(directory, name) != identity:
            raise ValueError("核验期间文件发生变化")
        return digest, *identity


def _remux(source: Path, output: Path, container: str, offset: int, duration: int) -> None:
    # 仅固定格式和本地已核验的输入，不执行清单中提供的参数。
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-nostdin",
            "-xerror",
            "-threads",
            "1",
            "-protocol_whitelist",
            "file",
            "-f",
            "matroska",
            "-i",
            str(source),
            "-ss",
            f"{offset / 1000:.3f}",
            "-t",
            f"{duration / 1000:.3f}",
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-map_metadata",
            "-1",
            "-c",
            "copy",
            "-fflags",
            "+bitexact",
            "-f",
            container,
            str(output),
        ],
        check=True,
        timeout=120,
        stderr=subprocess.DEVNULL,
    )


def read_archive_manifest(
    folder: Path, run: RecordingRun
) -> tuple[dict[str, Any], tuple[Video, ...]]:
    info = run.process_info
    data = _sealed_bytes(folder, "manifest.json", 4 * 1024**2)
    if hashlib.sha256(data).hexdigest() != info.get("manifest_sha256"):
        raise ValueError("封存清单摘要不符")
    manifest = json.loads(data)
    if (manifest["run"], manifest["session"], manifest["fence"]) != (
        str(run.id),
        str(run.session_id),
        run.fence,
    ):
        raise ValueError("非本场清单")
    videos = tuple(Video(**item) for item in manifest["videos"])
    if (
        not videos
        or info.get("media_gap_validation") != "VERIFIED"
        or info.get("media_validation_state")
        or manifest.get("spool_validation")
    ):
        raise ValueError("归档或双轨核验不完整")
    cursor = info["start_ms"]
    for seq, video in enumerate(videos):
        if (
            video.name != f"video-{seq:06d}.mkv"
            or video.start_ms != cursor
            or video.end_ms <= cursor
        ):
            raise ValueError("正式录像时间映射不连续")
        cursor = video.end_ms
    if cursor != info["last_end_ms"] or manifest["segments"][: len(videos)] != [
        [v.name, v.start_ms, v.end_ms, v.size] for v in videos
    ]:
        raise ValueError("正式录像覆盖不符")
    return manifest, videos


def _archive(folder: Path, run: RecordingRun) -> tuple[dict[str, Any], tuple[Video, ...]]:
    manifest, videos = read_archive_manifest(folder, run)
    info = run.process_info
    for video in videos:
        digest, _, _, _, size = _fingerprint(folder, video.name)
        if (digest, size) != (video.digest, video.size):
            raise ValueError("正式录像内容变化")
    if [asdict(g) for g in scan_media_gaps(folder, videos, info["start_ms"])] != info.get(
        "media_gaps"
    ):
        raise ValueError("双轨缺口发生变化")
    return manifest, videos


def rebuild(
    folder: Path, run: RecordingRun, destination: Path, *, include_input: bool
) -> list[tuple[str, Kind, int, int, str]]:
    """只向空临时目录重建。成功返回前逐片比对原清单摘要。"""
    if destination.is_symlink() or any(destination.iterdir()):
        raise ValueError("重建目标须为空")
    manifest, videos = _archive(folder, run)
    start, end = videos[0].start_ms, videos[-1].end_ms
    pieces = manifest["segments"][len(videos) :]
    if not pieces or spool_gaps(pieces, start) or pieces[-1][2] != end:
        raise ValueError("播放分片未完整覆盖正式录像")
    result: list[tuple[str, Kind, int, int, str]] = []
    for seq, (piece, expected) in enumerate(zip(pieces, manifest["spool_sha256"], strict=True)):
        name, left, right, size = piece
        video = next((v for v in videos if v.start_ms <= left < right <= v.end_ms), None)
        if name != f"spool-{seq:06d}.ts" or not video:
            raise ValueError("分片缺少唯一归档映射")
        _remux(
            folder / video.name, destination / name, "mpegts", left - video.start_ms, right - left
        )
        digest, _, _, _, actual = _fingerprint(destination, name)
        if (digest, actual) != (expected, size):
            raise ValueError("TS 无法逐字节重建，保留原件")
        result.append((name, "ts", left, right, digest))
    if include_input:
        proof = InputEvidence.from_metadata(run.process_info["input_capture"])
        if (
            len(videos) != 1
            or manifest.get("input_capture") != proof.metadata()
            or proof.name != input_name(proof.media_format)
        ):
            raise ValueError("原始分卷缺少完整替代证明")
        raw = destination / "remux.tmp"
        _remux(folder / videos[0].name, raw, proof.media_format, 0, end - start)
        if _fingerprint(destination, raw.name)[0] != proof.digest:
            raise ValueError("原始输入无法逐字节重建，保留原件")
        with raw.open("rb") as stream:
            for path, size in zip(
                proof.paths(destination), proof.parts or (proof.size,), strict=True
            ):
                with path.open("xb") as output:
                    remaining = size
                    while remaining:
                        block = stream.read(min(remaining, 1024**2))
                        if not block:
                            raise ValueError("重建分卷缺少数据")
                        output.write(block)
                        remaining -= len(block)
                result.append(
                    (path.name, "input", start, end, _fingerprint(destination, path.name)[0])
                )
            if stream.read(1):
                raise ValueError("原始输入长度不符")
        raw.unlink()
    return result


def prove_replicas(folder: Path, run: RecordingRun, *, include_input: bool) -> list[Replica]:
    if include_input:
        verify_input(
            folder,
            run=str(run.id),
            session=str(run.session_id),
            fence=run.fence,
            evidence=InputEvidence.from_metadata(run.process_info["input_capture"]),
        )
    with TemporaryDirectory() as tmp:
        records = rebuild(folder, run, Path(tmp).resolve(), include_input=include_input)
    files = []
    for name, kind, left, right, expected in records:
        actual, dev, inode, mtime, size = _fingerprint(folder, name)
        if actual != expected:
            raise ValueError("实际文件与重建结果不符")
        files.append(Replica(name, kind, actual, size, left, right, dev, inode, mtime))
    return files
