"""离线副本核对。只接受明确指定的隔离样本，不在播放、预览或录制请求中调用。"""

import hashlib
import re
import subprocess
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile

from finintel.db.models import RecordingRun

from .input_journal import InputEvidence, input_name, verify_input
from .replicas import _archive, _fingerprint
from .rolling import spool_gaps


@dataclass(frozen=True)
class Track:
    packets: int
    payload: str
    timing: str


@dataclass(frozen=True)
class Comparison:
    video: Track
    audio: Track
    ts_equal: bool
    input_equal: bool | None


def _packets(path: Path, container: str) -> list[str]:
    # 同一输入一路做包摘要，另一路全量解码。保留 SEI、参数集和压缩内容。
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
        "-copyts",
        "-f",
        container,
        "-i",
        str(path),
        "-map",
        "0:v",
        "-map",
        "0:a",
        "-c",
        "copy",
        "-bsf:v",
        "h264_mp4toannexb,filter_units=remove_types=9",
        "-bsf:a",
        "aac_adtstoasc",
        "-hash",
        "sha256",
        "-f",
        "framehash",
        "pipe:1",
        "-map",
        "0:v",
        "-map",
        "0:a",
        "-threads",
        "1",
        "-f",
        "null",
        "-",
    ]
    with TemporaryFile() as out, TemporaryFile() as errors:
        subprocess.run(args, stdout=out, stderr=errors, timeout=120, check=True)
        if errors.tell() or not 0 < out.tell() <= 32 * 1024**2:
            raise ValueError("音视频解码有误或超过离线核验上限")
        out.seek(0)
        return out.read().decode("ascii").splitlines()


def _tracks(parts: list[tuple[Path, int, int]], container: str) -> tuple[Track, Track]:
    # 整组片段只扣一次封装起点。两轨共用原点，不得逐片或逐轨归零掩盖偏移。
    origin: Fraction | None = None
    payload = [hashlib.sha256(), hashlib.sha256()]
    timing = [hashlib.sha256(), hashlib.sha256()]
    counts = [0, 0]
    previous: list[Fraction | None] = [None, None]
    if not parts:
        raise ValueError("缺少分片")
    config: list[str] | None = None
    for path, left, right in parts:
        lines = _packets(path, container)
        clocks = [Fraction(line.split(": ")[1]) * 1000 for line in lines if line.startswith("#tb ")]
        codecs = [line.split(": ")[1] for line in lines if line.startswith("#codec_id ")]
        if len(clocks) != 2 or codecs != ["h264", "aac"]:
            raise ValueError("仅支持单路 H.264 和 AAC")
        params = [
            line
            for line in lines
            if line.startswith(("#dimensions ", "#sample_rate ", "#channel_layout_name "))
        ]
        if len(params) != 3 or (config is not None and params != config):
            raise ValueError("音视频参数缺失或变化")
        if config is None:
            config = params
            for param in config:
                payload[0 if param.startswith("#dimensions ") else 1].update(param.encode() + b"\n")
        first: list[Fraction | None] = [None, None]
        last_video = Fraction(0)
        for line in lines:
            if line.startswith("#"):
                continue
            index, dts, pts, duration, size, digest, *_ = (v.strip() for v in line.split(","))
            i = int(index)
            if i not in (0, 1) or not re.fullmatch("[0-9a-f]{64}", digest) or int(size) <= 0:
                raise ValueError("媒体包证据不完整")
            dt, pt, length = (int(value) * clocks[i] for value in (dts, pts, duration))
            if origin is None:
                origin = max(Fraction(0), dt)
            prev = previous[i]
            if length <= 0 or (prev is not None and dt <= prev):
                raise ValueError("媒体包时间不连续")
            previous[i] = dt
            if first[i] is None:
                first[i] = pt - origin
            if i == 0:
                last_video = max(last_video, pt - origin + length)
            payload[i].update(bytes.fromhex(digest))
            timing[i].update(
                f"{round(dt - origin)},{round(pt - origin)},{round(length)}\n".encode()
            )
            counts[i] += 1
        video_start, audio_start = first
        if (
            video_start is None
            or audio_start is None
            or abs(last_video - right) > 1
            or abs(
                (video_start if left else max(Fraction(0), min(video_start, audio_start))) - left
            )
            > 1
        ):
            raise ValueError("分段音视频缺失或边界不符")

    def track(i: int) -> Track:
        return Track(counts[i], payload[i].hexdigest(), timing[i].hexdigest())

    return track(0), track(1)


def compare_replicas(folder: Path, run: RecordingRun, *, include_input: bool = True) -> Comparison:
    """逐运行核对完整样本。任何证据异常均终止，结果不授予清理权限。"""
    manifest, videos = _archive(folder, run)
    start, end = videos[0].start_ms, videos[-1].end_ms
    pieces = manifest["segments"][len(videos) :]
    if not pieces or spool_gaps(pieces, start) or pieces[-1][2] != end:
        raise ValueError("播放分片未完整覆盖正式录像")
    spools = []
    for seq, (row, digest) in enumerate(zip(pieces, manifest["spool_sha256"], strict=True)):
        name, left, right, size = row
        if name != f"spool-{seq:06d}.ts":
            raise ValueError("播放分片归属不符")
        actual, _, _, _, length = _fingerprint(folder, name)
        if (actual, length) != (digest, size):
            raise ValueError("播放分片摘要或长度不符")
        spools.append((folder / name, left - start, right - start))
    archive = _tracks(
        [(folder / v.name, v.start_ms - start, v.end_ms - start) for v in videos], "matroska"
    )
    ts_equal = _tracks(spools, "mpegts") == archive
    input_equal = None
    if include_input:
        proof = InputEvidence.from_metadata(run.process_info["input_capture"])
        if (
            proof.name != input_name(proof.media_format)
            or manifest["input_capture"] != proof.metadata()
        ):
            raise ValueError("原始输入未完整封存")
        if proof.size > 512 * 1024**2:
            raise ValueError("超出离线输入核验上限")
        verify_input(
            folder, run=str(run.id), session=str(run.session_id), fence=run.fence, evidence=proof
        )
        with TemporaryDirectory() as temp:
            source = Path(temp) / proof.name
            with source.open("xb") as stream:
                for part in proof.paths(folder):
                    with part.open("rb") as data:
                        while block := data.read(1024**2):
                            stream.write(block)
            if _fingerprint(Path(temp).resolve(), source.name)[0] != proof.digest:
                raise ValueError("分卷合并后摘要不符")
            input_equal = _tracks([(source, 0, end - start)], proof.media_format) == archive
    return Comparison(*archive, ts_equal, input_equal)
