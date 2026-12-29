"""离线副本核对。只接受明确指定的隔离样本，不在播放、预览或录制请求中调用。"""

import hashlib
import os
import re
import selectors
import shutil
import subprocess
from collections.abc import Callable, Generator, Iterator
from contextlib import closing
from dataclasses import dataclass
from fractions import Fraction
from itertools import chain, zip_longest
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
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


def _packets(
    path: Path, container: str, *, decode: bool = True, check_idle: Callable[[], None] | None = None
) -> Generator[str]:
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
    # 长场按行核对。限制单行和无输出等待时间，避免将整场 framehash 放进内存或临时盘。
    with subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as child:
        try:
            assert child.stdout is not None
            assert child.stderr is not None
            pending = b""
            with selectors.DefaultSelector() as poll:
                poll.register(child.stdout, selectors.EVENT_READ)
                poll.register(child.stderr, selectors.EVENT_READ)
                last = checked = monotonic()
                while poll.get_map():
                    events = poll.select(1)
                    now = monotonic()
                    if check_idle and now - checked >= 1:
                        check_idle()
                        checked = now
                    if not events and now - last > 120:
                        raise subprocess.TimeoutExpired(args, 120)
                    for key, _ in events:
                        data = os.read(key.fd, 65536)
                        if not data:
                            poll.unregister(key.fd)
                            continue
                        if key.fileobj is child.stderr:
                            raise ValueError("音视频解码有误")
                        last = now
                        *rows, pending = (pending + data).split(b"\n")
                        if len(pending) > 4096:
                            raise ValueError("媒体包证据单行超限")
                        for row in rows:
                            if not row or len(row) > 4096:
                                raise ValueError("媒体包证据单行异常")
                            yield row.decode("ascii")
            if child.wait(timeout=5) or pending:
                raise ValueError("音视频解码失败或媒体包证据截断")
        finally:
            if child.poll() is None:
                child.kill()


def _lines(
    path: Path, container: str, replay: Path | None, check_idle: Callable[[], None] | None
) -> Generator[str]:
    with closing(_packets(path, container, check_idle=check_idle)) as lines:
        if replay is None or container != "matroska":
            yield from lines
            return
        # 同封装逐行核对完整包、时间和头部，任一侧提前结束都要拒绝。
        with closing(
            _packets(replay / path.name, container, decode=False, check_idle=check_idle)
        ) as other:
            for line, expected in zip_longest(lines, other):
                if line is None or line != expected:
                    raise ValueError("正式录像与复演的逐包内容或时间不一致")
                yield line


def _header(lines: Iterator[str]) -> tuple[list[str], str]:
    header: list[str] = []
    for line in lines:
        if not line.startswith("#"):
            return header, line
        if len(header) >= 64:
            raise ValueError("媒体包头部超限")
        header.append(line)
    raise ValueError("缺少音视频包")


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
        with closing(_lines(path, container, replay, check_idle)) as lines:
            header, packet = _header(lines)
            clocks = [
                Fraction(line.split(": ")[1]) * 1000 for line in header if line.startswith("#tb ")
            ]
            codecs = [line.split(": ")[1] for line in header if line.startswith("#codec_id ")]
            if len(clocks) != 2 or codecs != ["h264", "aac"]:
                raise ValueError("仅支持单路 H.264 和 AAC")
            params = [
                line
                for line in header
                if line.startswith(("#dimensions ", "#sample_rate ", "#channel_layout_name "))
            ]
            if len(params) != 3 or (config is not None and params != config):
                raise ValueError("音视频参数缺失或变化")
            if config is None:
                config = params
                for param in config:
                    payload[0 if param.startswith("#dimensions ") else 1].update(
                        param.encode() + b"\n"
                    )
            first: list[Fraction | None] = [None, None]
            last_video = Fraction(0)
            for line in chain((packet,), lines):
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
    folder: Path,
    run: RecordingRun,
    manifest: dict[str, Any],
    temp: Path,
    *,
    native: bool = False,
) -> tuple[InputEvidence, Path]:
    proof = InputEvidence.from_metadata(run.process_info["input_capture"])
    if (
        proof.name != input_name(proof.media_format)
        or manifest["input_capture"] != proof.metadata()
    ):
        raise ValueError("原始输入未完整封存")
    # 原生复演还需要五倍输入空间，合卷前一次预检，复演启动时仍需再检查。
    if native and proof.media_format != "flv":
        raise ValueError("仅支持连续 FLV 原生复演")
    if not native and proof.size > 512 * 1024**2:
        raise ValueError("超出离线输入核验上限")
    required = proof.size * (6 if native else 1)
    if shutil.disk_usage(temp).free < 5 * 1024**3 + required:
        raise ValueError("离线输入核验空间不足")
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
            proof, source = _materialize(folder, run, manifest, Path(temp).resolve())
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
        proof, source = _materialize(folder, run, manifest, directory, native=True)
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
