"""离线副本核对。只接受明确指定的隔离样本，不在播放、预览或录制请求中调用。"""

import hashlib
import re
import shutil
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from typing import Any

from finintel.db.models import RecordingRun

from .cleanup_preview import _verification_blocks
from .input_journal import InputEvidence, input_name, verify_input
from .lease import Video
from .native_replay import NativeReplay, rebuild_native_ts
from .replicas import _archive, _fingerprint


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


def _packets(path: Path, container: str, *, decode: bool = True) -> list[str]:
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
    ]
    # 空输出只做解码校验。按名义帧率重采样会让不同帧落在同一时间戳。
    if decode:
        args += [
            "-map",
            "0:v",
            "-map",
            "0:a",
            "-threads",
            "1",
            "-enc_time_base:v",
            "1:90000",
            "-fps_mode:v",
            "passthrough",
            "-f",
            "null",
            "-",
        ]
    with TemporaryFile() as out, TemporaryFile() as errors:
        subprocess.run(
            args,
            stdout=out,
            stderr=errors,
            timeout=600 if path.stat().st_size > 128 * 1024**2 else 120,
            check=True,
        )
        if errors.tell() or not 0 < out.tell() <= 64 * 1024**2:
            raise ValueError("音视频解码有误或超过离线核验上限")
        out.seek(0)
        return out.read().decode("ascii").splitlines()


def _tracks(
    parts: list[tuple[Path, int, int]],
    container: str,
    *,
    replay: Path | None = None,
    check_idle: Callable[[], None] | None = None,
) -> tuple[Track, Track]:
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
        if check_idle:
            check_idle()
        lines = _packets(path, container)
        # 同封装逐片比较精确时间字段，不对跨容器的时钟差设容差。
        if (
            replay is not None
            and container == "matroska"
            and lines != _packets(replay / path.name, container, decode=False)
        ):
            raise ValueError("正式录像与复演的逐包内容或时间不一致")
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
            # TS 可不携带视频包时长。只在完整分片摘要和 CSV 已精确复现时接受缺省值。
            missing = replay is not None and container == "mpegts" and i == 0 and length == 0
            if (length <= 0 and not missing) or (prev is not None and dt <= prev):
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
        if video_start is None or audio_start is None:
            raise ValueError("分段音视频缺失或边界不符")
        # 复演时每个起止点均由原生分段器与封存清单核对，首帧展示时间可含 B 帧延迟。
        if replay is None and (
            abs(last_video - right) > 1
            or abs(
                (video_start if left else max(Fraction(0), min(video_start, audio_start))) - left
            )
            > 1
        ):
            raise ValueError("分段音视频缺失或边界不符")

    def track(i: int) -> Track:
        return Track(counts[i], payload[i].hexdigest(), timing[i].hexdigest())

    return track(0), track(1)


def _parts(
    folder: Path, run: RecordingRun
) -> tuple[dict[str, Any], tuple[Video, ...], list[tuple[Path, int, int]]]:
    manifest, videos = _archive(folder, run)
    start = videos[0].start_ms
    pieces = manifest["segments"][len(videos) :]
    spools = []
    for seq, (row, digest) in enumerate(zip(pieces, manifest["spool_sha256"], strict=True)):
        name, left, right, size = row
        if name != f"spool-{seq:06d}.ts":
            raise ValueError("播放分片归属不符")
        actual, _, _, _, length = _fingerprint(folder, name)
        if (actual, length) != (digest, size):
            raise ValueError("播放分片摘要或长度不符")
        spools.append((folder / name, left - start, right - start))
    return manifest, videos, spools


def _materialize(
    folder: Path, run: RecordingRun, manifest: dict[str, Any], temp: Path, *, limit: int
) -> tuple[InputEvidence, Path]:
    proof = InputEvidence.from_metadata(run.process_info["input_capture"])
    if (
        proof.name != input_name(proof.media_format)
        or manifest["input_capture"] != proof.metadata()
    ):
        raise ValueError("原始输入未完整封存")
    if not 0 < proof.size <= limit or shutil.disk_usage(temp).free < 5 * 1024**3 + proof.size:
        raise ValueError("超出离线输入核验上限或空间不足")
    verify_input(
        folder, run=str(run.id), session=str(run.session_id), fence=run.fence, evidence=proof
    )
    source = temp / proof.name
    with source.open("xb") as stream:
        for part in proof.paths(folder):
            with part.open("rb") as data:
                shutil.copyfileobj(data, stream, 1024**2)
    if _fingerprint(temp, source.name)[0] != proof.digest:
        raise ValueError("分卷合并后摘要不符")
    return proof, source


def compare_replicas(folder: Path, run: RecordingRun, *, include_input: bool = True) -> Comparison:
    """不借用原始封装信息的独立核验，沿用已有回收计划的严格口径。"""
    manifest, videos, spools = _parts(folder, run)
    start, end = videos[0].start_ms, videos[-1].end_ms
    archive = _tracks(
        [(folder / v.name, v.start_ms - start, v.end_ms - start) for v in videos], "matroska"
    )
    ts_equal = _tracks(spools, "mpegts") == archive
    input_equal = None
    if include_input:
        with TemporaryDirectory() as temp:
            proof, source = _materialize(
                folder, run, manifest, Path(temp).resolve(), limit=512 * 1024**2
            )
            input_equal = _tracks([(source, 0, end - start)], proof.media_format) == archive
    return Comparison(*archive, ts_equal, input_equal)


@dataclass(frozen=True)
class NativeComparison:
    replay: NativeReplay
    video: Track
    audio: Track
    ts_equal: bool
    input_equal: bool


def verify_native_replicas(
    folder: Path, run: RecordingRun, *, check_idle: Callable[[], None] | None = None
) -> NativeComparison:
    """完整解码三种封装，按原录制方式证明时间映射。仅用于离线诊断。"""
    if run.state != "STOPPED" or _verification_blocks(run):
        raise ValueError("录制未正常结束或仍有待核验证据")
    manifest, videos, spools = _parts(folder, run)
    if run.process_info.get("media_gaps") != [] or manifest.get("media_gaps") != []:
        raise ValueError("缺少无双轨缺口的证据")
    start = videos[0].start_ms
    with TemporaryDirectory() as temp:
        directory = Path(temp).resolve()
        proof, source = _materialize(folder, run, manifest, directory, limit=1024**3)
        target = directory / "replay"
        target.mkdir()
        replay = rebuild_native_ts(folder, run, videos, proof, source, target)
        archive = _tracks(
            [(folder / v.name, v.start_ms - start, v.end_ms - start) for v in videos],
            "matroska",
            replay=target,
            check_idle=check_idle,
        )
        ts = _tracks(spools, "mpegts", replay=target, check_idle=check_idle)
        raw = _tracks(
            [(source, 0, videos[-1].end_ms - start)], "flv", replay=target, check_idle=check_idle
        )
        if _parts(folder, run) != (manifest, videos, spools):
            raise ValueError("录制文件核验期间发生变化")
        verify_input(
            folder, run=str(run.id), session=str(run.session_id), fence=run.fence, evidence=proof
        )

    def matches(tracks: tuple[Track, Track]) -> bool:
        return all(
            (x.packets, x.payload) == (y.packets, y.payload)
            for x, y in zip(archive, tracks, strict=True)
        )

    return NativeComparison(
        replay, *archive, matches(ts), replay.normalized_matches_input and matches(raw)
    )
