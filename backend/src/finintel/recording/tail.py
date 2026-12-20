"""故障恢复仅使用租约内已提交的摘要，不从未登记尾片推断连续时长。"""

import hashlib
import json
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from finintel.db.models import RecordingRun

from .lease import TS_VIDEO, Video
from .rolling import sealed_digest, spool_gaps
from .session import Session


@dataclass(frozen=True)
class Tail:
    videos: tuple[Video, ...]
    gaps: list[dict[str, Any]]
    final: dict[str, Any]


def _final(folder: Path, run: RecordingRun, digest: str) -> tuple[tuple[Video, ...], int]:
    path = folder / "manifest.json"
    if (
        folder.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 4 * 1024**2
    ):
        raise ValueError("最终清单不可用")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("最终清单摘要不匹配")
    data = json.loads(raw)
    if (data["run"], data["session"], data["fence"]) != (
        str(run.id),
        str(run.session_id),
        run.fence,
    ):
        raise ValueError("最终清单不属于当前运行")
    videos = tuple(Video(**item) for item in data["videos"])
    records = data["segments"]
    if not videos or records[: len(videos)] != [
        [v.name, v.start_ms, v.end_ms, v.size] for v in videos
    ]:
        raise ValueError("最终录像清单不一致")
    pieces = records[len(videos) :]
    if spool_gaps(pieces, run.process_info["start_ms"]) != data.get("spool_gaps", []):
        raise ValueError("最终 TS 缺口不匹配")
    for i, (piece, sha) in enumerate(zip(pieces, data["spool_sha256"], strict=True)):
        name, start, end, size = piece
        if (
            name != f"spool-{i:06d}.ts"
            or end <= start
            or sealed_digest(folder / name) != sha
            or (folder / name).stat().st_size != size
        ):
            raise ValueError("最终音频源不完整")
    if not pieces or len(pieces) < 5 * run.process_info.get("audio_batches", 0):
        raise ValueError("最终清单缺少已提交的音频批次")
    return videos, (len(pieces) + 4) // 5


def verify_tail(root: Path, run: RecordingRun) -> Tail:
    info = run.process_info
    folder = root / run.id.hex
    prefix = tuple(Video(**v) for v in info.get("sealed_videos", []))
    supplement = info.get("video_backfill")
    tail_recovery = info.get("video_tail_recovery")
    videos = prefix
    recovery = info.get("ts_recovery")
    if recovery:
        if (
            prefix
            or supplement
            or info.get("pending_final_sha256")
            or run.state != "INTERRUPTED"
            or not run.ended_at
        ):
            raise ValueError("首段恢复与已有录像冲突")
        video = Video(**recovery["video"])
        recovery_end = (
            tail_recovery["original_end_ms"] if tail_recovery else info["recovered_video_end_ms"]
        )
        if video.end_ms != recovery_end or video.start_ms != info["start_ms"]:
            raise ValueError("首段恢复边界不符")
        videos = (video,)
    if supplement:
        if (
            run.state != "INTERRUPTED"
            or not run.ended_at
            or not prefix
            or info.get("pending_final_sha256")
            or supplement["original_end_ms"] != prefix[-1].end_ms
            or not supplement["videos"]
        ):
            raise ValueError("补登记来源与原始前缀不符")
        videos += tuple(Video(**v) for v in supplement["videos"])
        if videos[-1].end_ms != info["recovered_video_end_ms"]:
            raise ValueError("补登记终点不符")
    if tail_recovery:
        if (
            supplement
            or run.state != "INTERRUPTED"
            or not run.ended_at
            or not videos
            or info.get("pending_final_sha256")
            or tail_recovery["original_end_ms"] != videos[-1].end_ms
            or not tail_recovery["videos"]
        ):
            raise ValueError("完整尾片自动恢复来源与原始前缀不符")
        videos += tuple(Video(**v) for v in tail_recovery["videos"])
        if videos[-1].end_ms != info["recovered_video_end_ms"]:
            raise ValueError("完整尾片自动恢复终点不符")
    final = {}
    digest = info.get("pending_final_sha256")
    if digest:
        videos, batches = _final(folder, run, digest)
        if videos[: len(prefix)] != prefix or videos[-1].end_ms < info.get("last_end_ms", 0):
            raise ValueError("最终录像与滚动前缀冲突")
        final = {
            "manifest": "manifest.json",
            "manifest_sha256": digest,
            "last_end_ms": videos[-1].end_ms,
            "audio_batches": batches,
        }
    if not videos:
        return Tail((), [], {})
    session = Session(
        run.session_id,
        run.started_at,
        run_no=run.run_no,
        recorder="STARTING",
        last_end_ms=info.get("previous_end_ms"),
        gap_reason=info.get("gap_reason"),
        # 旧版同场续录没有单独保存时间精度。
        gap_precision=(
            "WALL_CLOCK_ESTIMATE" if info.get("continued_from") else info.get("gap_precision")
        ),
    )
    gaps = []
    for i, video in enumerate(videos):
        path = folder / video.name
        expected_name = TS_VIDEO if recovery and i == 0 else f"video-{i:06d}.mkv"
        recovered_tail_name = (
            f"recovered-tail-{i:06d}.mkv" if tail_recovery and i >= len(prefix) else None
        )
        if (
            folder.is_symlink()
            or video.name not in {expected_name, recovered_tail_name}
            or (i == 0 and video.start_ms != info["start_ms"])
            or (not final and i < len(prefix) and video.end_ms > info["last_end_ms"])
            or sealed_digest(path) != video.digest
            or path.stat().st_size != video.size
        ):
            raise ValueError("录像摘要或边界不符")
        session, gap = session.media(run.run_no, video.start_ms, video.end_ms, precision="PTS")
        if gap:
            gaps.append(asdict(gap))
    return Tail(videos, gaps, final)
