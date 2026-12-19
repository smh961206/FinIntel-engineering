"""ADR-092 仅人工复核首段中断。原 MKV 和未关闭 TS 均不作为恢复输入。"""

import csv as csv_reader
import hashlib
import json
import os
import subprocess
from decimal import Decimal
from itertools import pairwise
from pathlib import Path
from tempfile import TemporaryDirectory

from finintel.db.models import RecordingRun

from .lease import TS_VIDEO, Video
from .packet_edges import aligned, edges
from .rolling import sealed_digest
from .supervisor import _sealed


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
    target = folder / TS_VIDEO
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
        if target.exists() or target.is_symlink():
            raise ValueError("恢复文件已存在，禁止覆盖")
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
        video = Video(TS_VIDEO, sealed_digest(out), out.stat().st_size, 0, pieces[-1].end_ms)
        os.link(out, target)
    return video
