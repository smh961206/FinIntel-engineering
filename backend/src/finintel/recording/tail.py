"""故障恢复仅使用租约内已提交的摘要，不从未登记尾片推断连续时长。"""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from finintel.db.models import RecordingRun

from .input_journal import InputEvidence, verify_input
from .lease import TS_VIDEO, Video, matching_video_end
from .rolling import sealed_digest, spool_gaps
from .session import Session


@dataclass(frozen=True)
class Tail:
    videos: tuple[Video, ...]
    gaps: list[dict[str, Any]]
    final: dict[str, Any]


def _verify_raw_recovery(
    folder: Path, run: RecordingRun, videos: tuple[Video, ...], record: object
) -> None:
    if not isinstance(record, dict):
        raise ValueError("原始输入恢复片证据不符")
    proof = record.get("input")
    added = record.get("videos")
    if (
        proof != run.process_info.get("input_capture")
        or not isinstance(added, list)
        or added
        != [asdict(v) for i, v in enumerate(videos) if v.name == f"recovered-tail-{i:06d}.mkv"]
        or any(
            v.name not in (f"video-{i:06d}.mkv", f"recovered-tail-{i:06d}.mkv")
            for i, v in enumerate(videos)
        )
    ):
        raise ValueError("原始输入恢复片证据不符")
    verify_input(
        folder,
        run=str(run.id),
        session=str(run.session_id),
        fence=run.fence,
        evidence=InputEvidence.from_metadata(proof),
    )


def _final(
    folder: Path, run: RecordingRun, digest: str, *, check_idle: Callable[[], None] | None = None
) -> tuple[tuple[Video, ...], int, bool]:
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
    raw_recovery = data.get("raw_recovery")
    if raw_recovery is not None:
        if raw_recovery != run.process_info.get("raw_recovery"):
            raise ValueError("原始输入恢复证据未提交")
        _verify_raw_recovery(folder, run, videos, raw_recovery)
    records = data["segments"]
    if not videos or records[: len(videos)] != [
        [v.name, v.start_ms, v.end_ms, v.size] for v in videos
    ]:
        raise ValueError("最终录像清单不一致")
    pieces = records[len(videos) :]
    validation = data.get("spool_validation")
    partial = validation is not None
    if partial and validation != {
        "state": "PARTIAL",
        "reason": "SPOOL_EVIDENCE",
        "verified_count": len(pieces),
    }:
        raise ValueError("TS 核验标记不符")
    if spool_gaps(pieces, run.process_info["start_ms"]) != data.get("spool_gaps", []):
        raise ValueError("最终 TS 缺口不匹配")
    for i, (piece, sha) in enumerate(zip(pieces, data["spool_sha256"], strict=True)):
        if check_idle and i % 5 == 0:
            check_idle()
        name, start, end, size = piece
        if (
            name != f"spool-{i:06d}.ts"
            or end <= start
            or sealed_digest(folder / name) != sha
            or (folder / name).stat().st_size != size
        ):
            raise ValueError("最终音频源不完整")
    if (not pieces and not partial) or len(pieces) < 5 * run.process_info.get("audio_batches", 0):
        raise ValueError("最终清单缺少已提交的音频批次")
    return videos, (len(pieces) + 4) // 5, partial


def verify_tail(
    root: Path, run: RecordingRun, *, check_idle: Callable[[], None] | None = None
) -> Tail:
    info = run.process_info
    if "recovered_video_end_ms" in info:
        end = info["recovered_video_end_ms"]
        if type(end) is not int or end <= 0:
            raise ValueError("录像恢复终点无效")
    folder = root / run.id.hex
    prefix = tuple(Video(**v) for v in info.get("sealed_videos", []))
    supplement = info.get("video_backfill")
    tail_recovery = info.get("video_tail_recovery")
    videos = prefix
    recovery = info.get("ts_recovery")
    independent = info.get("independent_video_recovery")
    if independent:
        if (
            recovery
            or supplement
            or tail_recovery
            or info.get("pending_final_sha256")
            or run.state != "INTERRUPTED"
            or not run.ended_at
            or info.get("media_validation_state") != "PARTIAL"
            or sealed_digest(folder / "video.csv") != independent["csv_sha256"]
        ):
            raise ValueError("独立录像核验依据不符")
        videos = tuple(Video(**video) for video in independent["videos"])
        if (
            not videos
            or videos[: len(prefix)] != prefix
            or not matching_video_end(videos[-1].end_ms, info.get("recovered_video_end_ms"))
        ):
            raise ValueError("独立录像核验范围不符")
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
            tail_recovery["original_end_ms"]
            if tail_recovery
            else info.get("recovered_video_end_ms")
        )
        if not matching_video_end(video.end_ms, recovery_end) or video.start_ms != info["start_ms"]:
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
        if not matching_video_end(videos[-1].end_ms, info.get("recovered_video_end_ms")):
            raise ValueError("补登记终点不符")
    if tail_recovery:
        if (
            supplement
            or run.state != "INTERRUPTED"
            or not run.ended_at
            or not videos
            or info.get("pending_final_sha256")
            or not matching_video_end(tail_recovery["original_end_ms"], videos[-1].end_ms)
            or not tail_recovery["videos"]
        ):
            raise ValueError("完整尾片自动恢复来源与原始前缀不符")
        videos += tuple(Video(**v) for v in tail_recovery["videos"])
        if not matching_video_end(videos[-1].end_ms, info.get("recovered_video_end_ms")):
            raise ValueError("完整尾片自动恢复终点不符")
    raw_recovery = info.get("raw_recovery")
    if raw_recovery and not info.get("pending_final_sha256") and run.state == "INTERRUPTED":
        if recovery or supplement or independent or not run.ended_at:
            raise ValueError("原始输入恢复与其他恢复证据冲突")
        raw_videos = tuple(Video(**v) for v in raw_recovery["videos"])
        if tail_recovery and videos != prefix + raw_videos:
            raise ValueError("原始输入恢复与追加尾片证据不一致")
        videos = prefix + raw_videos
        if not videos or not matching_video_end(
            videos[-1].end_ms, info.get("recovered_video_end_ms")
        ):
            raise ValueError("原始输入恢复终点不符")
        _verify_raw_recovery(folder, run, videos, raw_recovery)
    final = {}
    digest = info.get("pending_final_sha256")
    if digest:
        videos, batches, partial = _final(folder, run, digest, check_idle=check_idle)
        if videos[: len(prefix)] != prefix or videos[-1].end_ms < info.get("last_end_ms", 0):
            raise ValueError("最终录像与滚动前缀冲突")
        final = {
            "manifest": "manifest.json",
            "manifest_sha256": digest,
            "last_end_ms": videos[-1].end_ms,
            "audio_batches": batches,
            "media_validation_state": "PARTIAL" if partial else None,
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
        if check_idle:
            check_idle()
        path = folder / video.name
        expected_name = TS_VIDEO if recovery and i == 0 else f"video-{i:06d}.mkv"
        recovered_tail_name = (
            f"recovered-tail-{i:06d}.mkv"
            if (tail_recovery and i >= len(prefix))
            or (raw_recovery and (final or run.state == "INTERRUPTED"))
            else None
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
