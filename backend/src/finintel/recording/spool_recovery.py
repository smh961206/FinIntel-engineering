"""从核验的已关闭 TS 恢复首段。原 MKV 和未关闭 TS 均不作为恢复输入。"""

import csv as csv_reader
import hashlib
import json
import os
import shutil
import subprocess
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from finintel.db.models import RecordingRun

from .lease import TS_VIDEO, Video
from .packet_edges import aligned, edges
from .retry import RECOVERABLE_CAPTURE_FAILURES
from .rolling import StoragePressure, sealed_digest, spool_bounds
from .supervisor import Segment, _sealed


def closed_spool_inputs(folder: Path) -> tuple[list[list[str]], str]:
    path = folder / "spool.csv"
    if folder.is_symlink() or path.is_symlink() or not path.is_file() or path.stat().st_size > 4096:
        raise ValueError("原始 TS 清单不可用")
    raw = path.read_bytes()
    if not raw.endswith(b"\n"):
        raise ValueError("原始 TS 清单未关闭")
    rows = list(csv_reader.reader(raw.decode().splitlines()))
    if not 1 <= len(rows) <= 16:
        raise ValueError("超出短时恢复范围")
    digest = hashlib.sha256(raw)
    for i, row in enumerate(rows):
        if len(row) != 3 or row[0] != f"spool-{i:06d}.ts":
            raise ValueError("TS 片序异常")
        part = folder / row[0]
        if not 0 < part.stat().st_size <= 64 * 1024**2:
            raise ValueError("TS 片大小异常")
        digest.update(bytes.fromhex(sealed_digest(part)))
    return rows, digest.hexdigest()


def verified_short_spool(folder: Path, origin: int) -> tuple[tuple[Segment, ...], str]:
    """原进程已退出时核验短时连续 TS，不能使用未关闭的活动片。"""
    rows, digest = closed_spool_inputs(folder)
    pieces = _sealed(folder, "spool", "ts", origin, allow_gap=True)
    if pieces[-1].end_ms - origin > 90000:
        raise ValueError("超出短时恢复时长")
    for i, piece in enumerate(pieces):
        track = edges(piece.path)["video"]
        if abs(track.last + track.duration - 1400 - (piece.end_ms - origin)) > 5:
            raise ValueError("TS 末端包时间与清单不一致")
        if i:
            prior = pieces[i - 1]
            left = round(Decimal(rows[i][1]) * 1000)
            end = round(Decimal(rows[i - 1][2]) * 1000)
            if prior.end_ms != piece.start_ms or not aligned(prior.path, piece.path, left, end):
                raise ValueError("TS 相邻片不连续")
    if closed_spool_inputs(folder)[1] != digest:
        raise ValueError("复核期间原始 TS 发生变化")
    return pieces, digest


def _probe(path: Path) -> tuple[Decimal, dict[str, list[Decimal]]]:
    raw = subprocess.check_output(
        [
            "ffprobe",
            "-v",
            "error",
            "-protocol_whitelist",
            "file",
            "-show_entries",
            "format=start_time:packet=codec_type,pts_time,flags",
            "-of",
            "json",
            str(path),
        ],
        timeout=15,
        stderr=subprocess.DEVNULL,
    )
    doc = json.loads(raw)
    times: dict[str, list[Decimal]] = {"video": [], "audio": []}
    for packet in doc["packets"]:
        if "C" in packet["flags"]:
            raise ValueError("分片包损坏")
        times[packet["codec_type"]].append(Decimal(packet["pts_time"]))
    if not all(times.values()):
        raise ValueError("缺少音视频轨")
    return Decimal(doc["format"]["start_time"]), times


def recover_spool(root: Path, run: RecordingRun, approved: str) -> Video:
    info = run.process_info
    folder = root / run.id.hex
    csv = folder / "spool.csv"
    if (
        run.state != "INTERRUPTED"
        or not run.ended_at
        or run.run_no != 1
        or info.get("retry_policy") != "douyin_enter_v1"
        or info.get("recoverable_failure") != "SpoolTimelineError"
        or info.get("manual_stop")
        or info.get("sealed_videos")
        or info.get("start_ms") != 0
        or info.get("pending_final_sha256")
        or info.get("manifest") != "rolling-000001.json"
        or folder.is_symlink()
        or csv.is_symlink()
        or not csv.is_file()
        or csv.stat().st_size > 4096
    ):
        raise ValueError("不适用首段恢复")
    pieces = _sealed(folder, "spool", "ts", 0, allow_gap=True)
    if not 5 <= len(pieces) <= 16 or pieces[-1].end_ms > 90000:
        raise ValueError("超出首段范围")
    digest = hashlib.sha256(csv.read_bytes())
    for p in pieces:
        digest.update(bytes.fromhex(sealed_digest(p.path)))
    if digest.hexdigest() != approved:
        raise ValueError("已关闭 TS 与人工复核副本不一致")
    rows = list(csv_reader.reader(csv.read_text().splitlines()))
    for i, (a, b) in enumerate(pairwise(pieces), start=1):
        raw_start = round(Decimal(rows[i][1]) * 1000)
        if a.end_ms != b.start_ms or not aligned(a.path, b.path, raw_start, a.end_ms):
            raise ValueError("相邻 TS 边界不连续")
    ends = edges(pieces[-1].path)["video"]
    if abs(ends.last + ends.duration - 1400 - pieces[-1].end_ms) > 5:
        raise ValueError("末片终点不符")
    return _remux(folder, pieces, 0)


def recover_published_spool(root: Path, run: RecordingRun) -> tuple[Video, str] | None:
    """调用方已核验滚动清单及原录制锁。只采用数据库已公布摘要的连续前缀。"""
    from .live_hls import published_tail

    info = run.process_info
    offset = info.get("start_ms")
    if (
        type(offset) is not int
        or offset < 0
        or info.get("manual_stop")
        or info.get("synthetic") is not False
        or info.get("continuous") is not True
        or not info.get("auto_identity")
        or info.get("sealed_videos")
        or info.get("pending_final_sha256")
        or info.get("stop_reason") not in (None, "FAILURE", "STORAGE")
        or info.get("recoverable_failure") not in (None, *RECOVERABLE_CAPTURE_FAILURES)
    ):
        return None
    folder = root / run.id.hex
    csv = folder / "spool.csv"
    if folder.is_symlink() or csv.is_symlink() or not csv.is_file() or csv.stat().st_size > 4096:
        return None
    batches = info.get("audio_batches", 0)
    end = info.get("last_end_ms", offset)
    if type(batches) is not int or not 0 <= batches <= 3 or type(end) is not int:
        return None
    known: list[tuple[int, int, int, str]] = []
    if batches:
        data = json.loads((folder / f"rolling-{batches:06d}.json").read_bytes())
        known.extend(
            (*part[1:], digest)
            for part, digest in zip(data["segments"], data["spool_sha256"], strict=True)
        )
    # 直播单片时长限制不适用于恢复。下方仍逐一复核 90 秒内的 CSV、摘要和包边界。
    tail = published_tail(info.get("hls_tail", []), end, offset, max_part_ms=90000)
    if tail is None:
        raise ValueError("已公布尾片元数据无效")
    known.extend(tail)
    if len(known) > 16:
        return None
    rows = list(csv_reader.reader(csv.read_text().splitlines()))
    pieces: list[Segment] = []
    evidence = hashlib.sha256()
    for i, (left, right, size, digest) in enumerate(known):
        path = folder / f"spool-{i:06d}.ts"
        if i >= len(rows) or rows[i][0] != path.name:
            raise ValueError("已公布 TS 与 CSV 不一致")
        if sealed_digest(path) != digest or path.stat().st_size != size:
            raise ValueError("已公布 TS 摘要不一致")
        previous = pieces[-1].end_ms if pieces else offset
        if left != previous or right - offset > 90000:
            break
        _, raw_start, raw_end = rows[i]
        adjacent = (pieces[-1].path, path) if pieces else None
        if spool_bounds(
            raw_start,
            raw_end,
            offset,
            previous if pieces else None,
            allow_gap=True,
            adjacent=adjacent,
        ) != (left, right):
            raise ValueError("已公布 TS 边界不一致")
        if pieces and not aligned(
            pieces[-1].path, path, round(Decimal(raw_start) * 1000), previous - offset
        ):
            break
        # 完整双轨，末帧 PTS 需与 CSV 末端相符。
        edge = edges(path)["video"]
        if abs(edge.last + edge.duration - 1400 - (right - offset)) > 5:
            break
        evidence.update(bytes.fromhex(digest))
        evidence.update(f"{left}:{right}:{size}\n".encode())
        pieces.append(Segment(path, left, right))
    # 时间轴误拒可能发生在发布前，甚至没有任何滚动批次。在同一个录制锁内，
    # 仅在进程已退出且完整 CSV/所有相邻包和双轨重封装均通过时扩展前缀。
    # 无法核验额外数据时仍保留此前已公布、可验证的前缀。
    if (
        run.ended_at
        and info.get("recoverable_failure") == "SpoolTimelineError"
        and len(pieces) == len(known)
    ):
        try:
            closed, digest = verified_short_spool(folder, offset)
            if closed[: len(pieces)] == tuple(pieces) and len(closed) > len(pieces):
                return _remux(folder, closed, offset), digest
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    if not pieces:
        return None
    return _remux(folder, tuple(pieces), offset), evidence.hexdigest()


def _remux(
    folder: Path,
    pieces: tuple[Segment, ...],
    offset: int,
    *,
    start_ms: int | None = None,
    target_name: str = TS_VIDEO,
) -> Video:
    target = folder / target_name
    # 恢复写入也必须保留业务盘安全余量，原录像与未验证尾片均保留。
    size = sum(piece.path.stat().st_size for piece in pieces)
    if shutil.disk_usage(folder).free < 5 * 1024**3 + 2 * size:
        raise StoragePressure("恢复录像空间不足")
    origin = Decimal("1.4")
    expected: dict[str, list[Decimal]] = {"video": [], "audio": []}
    with TemporaryDirectory(dir=folder) as tmp:
        work = Path(tmp)
        starts = []
        for p in pieces:
            os.link(p.path, work / p.path.name)
            start, times = _probe(p.path)
            starts.append(start)
            for track, pts in times.items():
                expected[track].extend(t - origin for t in pts)
        plan = work / "parts.ffconcat"
        with plan.open("x") as f:
            for i, p in enumerate(pieces):
                print("file", p.path.name, file=f)
                if i + 1 < len(pieces):
                    print("duration", starts[i + 1] - starts[i], file=f)
        out = work / "recovered.mkv"
        base = [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            "-xerror",
            "-threads",
            "1",
            "-protocol_whitelist",
            "file",
        ]
        tracks = ["-map", "0:v:0", "-map", "0:a:0"]
        if target.is_symlink():
            raise ValueError("恢复文件路径异常")
        subprocess.run(
            [
                *base,
                "-copyts",
                "-f",
                "concat",
                "-safe",
                "1",
                "-i",
                str(plan),
                *tracks,
                "-c",
                "copy",
                "-bsf:a",
                "aac_adtstoasc",
                "-output_ts_offset",
                str(starts[0] - origin),
                "-avoid_negative_ts",
                "disabled",
                "-fflags",
                "+bitexact",
                str(out),
            ],
            check=True,
            timeout=45,
            stderr=subprocess.DEVNULL,
        )
        _, actual = _probe(out)
        for track, pts in expected.items():
            if any(abs(a - b) > Decimal("0.001") for a, b in zip(pts, actual[track], strict=True)):
                raise ValueError("恢复音视频包偏移不符")
        subprocess.run(
            [
                *base,
                "-i",
                str(out),
                *tracks,
                "-fps_mode:v",
                "passthrough",
                "-enc_time_base:v",
                "1/90000",
                "-f",
                "null",
                "-",
            ],
            check=True,
            timeout=90,
            stderr=subprocess.DEVNULL,
        )
        video = Video(
            target_name,
            sealed_digest(out),
            out.stat().st_size,
            pieces[0].start_ms if start_ms is None else start_ms,
            pieces[-1].end_ms,
        )
        # DB 事务失败后可重复核验，绝不覆盖原有目标。
        if target.exists():
            if sealed_digest(target) != video.digest or target.stat().st_size != video.size:
                raise ValueError("既有恢复文件与核验结果不同")
        else:
            os.link(out, target)
            directory = os.open(folder, os.O_DIRECTORY)
            try:
                os.fsync(directory)
            finally:
                os.close(directory)
    return video


def recover_closed_ts_tail(
    root: Path, run: RecordingRun, videos: tuple[Video, ...]
) -> Video | None:
    """从已核验视频前缀后的已关闭 TS 恢复真实尾段，保留原活动 MKV。"""
    info = run.process_info
    origin = info.get("start_ms")
    batches = info.get("audio_batches")
    folder = root / run.id.hex
    csv = folder / "spool.csv"
    if (
        run.state != "INTERRUPTED"
        or not run.ended_at
        or info.get("synthetic") is not False
        or info.get("continuous") is not True
        or info.get("manual_stop")
        or info.get("tail_unverified") is not True
        or info.get("recoverable_failure") != "SpoolTimelineError"
        or info.get("video_backfill")
        or info.get("video_tail_recovery")
        or info.get("pending_final_sha256")
        or not videos
        or type(origin) is not int
        or type(batches) is not int
        or batches <= 0
        or folder.is_symlink()
        or csv.is_symlink()
        or not csv.is_file()
        or csv.stat().st_size > 4 * 1024**2
    ):
        return None
    pieces = _sealed(folder, "spool", "ts", origin, allow_gap=True)
    published = batches * 5
    if (
        len(pieces) <= published
        or pieces[published - 1].end_ms != info.get("last_end_ms")
        or len(pieces) - published > 16
    ):
        return None
    # 已公布的两片必须与数据库中的摘要和长度一致；其余仅采用 CSV 已关闭、
    # 边界核验和完整重封装解码全部通过的文件，不读取仍在写的活动 MKV。
    for position, (left, right, size, digest) in enumerate(info.get("hls_tail", [])):
        piece = pieces[published + position]
        if (
            piece.start_ms != left
            or piece.end_ms != right
            or sealed_digest(piece.path) != digest
            or piece.path.stat().st_size != size
        ):
            raise ValueError("已公布 TS 尾片不一致")
    tail = tuple(pieces[published:])
    if (
        tail[0].start_ms < videos[-1].end_ms
        or sum(p.path.stat().st_size for p in tail) > 512 * 1024**2
    ):
        raise ValueError("TS 尾段范围异常")
    name = f"recovered-tail-{len(videos):06d}.mkv"
    return _remux(folder, tail, origin, start_ms=tail[0].start_ms, target_name=name)
