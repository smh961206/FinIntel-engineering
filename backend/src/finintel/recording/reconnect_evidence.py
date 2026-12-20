"""只读核对已封存的跨运行续录边界。接收时钟、回放偏移和源 PTS 各自计量。"""

import re
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import ROUND_CEILING, ROUND_FLOOR
from functools import lru_cache
from itertools import pairwise
from pathlib import Path

from finintel.db.models import RecordingRun

from .input_journal import InputEvidence, verify_input
from .packet_edges import Edge, edges


@dataclass(frozen=True)
class ReconnectEvidence:
    run_no: int
    indexed_pause_ms: int
    receipt_interval_ms: int | None
    hls_skipped_sequences: int | None
    source_dual_pts_gap_ms: int | None


def _receipt_interval(prior: RecordingRun, current: RecordingRun) -> int | None:
    last = prior.process_info.get("input_last_media_at")
    first = current.process_info.get("input_first_media_at")
    if not isinstance(first, str) or not isinstance(last, str):
        return None
    try:
        before, after = datetime.fromisoformat(last), datetime.fromisoformat(first)
        if before.tzinfo is None or after.tzinfo is None or before > after:
            return None
        return (after - before) // timedelta(milliseconds=1)
    except (OverflowError, ValueError):
        return None


def _verified_ts(root: Path, run: RecordingRun) -> dict[str, Edge] | None:
    try:
        proof = InputEvidence.from_metadata(run.process_info.get("input_capture"))
        # 复用已关闭分片的受限 ffprobe。缺证据或大文件不扩大封存校验资源上限。
        if proof.media_format != "mpegts" or proof.parts or proof.size > 128 * 1024**2:
            return None
        source = verify_input(
            root / run.id.hex,
            run=str(run.id),
            session=str(run.session_id),
            fence=run.fence,
            evidence=proof,
        )
        return edges(source)
    except (OSError, ValueError, KeyError, TypeError, ArithmeticError, subprocess.SubprocessError):
        return None


def _dual_pts_gap(left: dict[str, Edge], right: dict[str, Edge]) -> int | None:
    # 两轨交集才是均无媒体的区间。时钟回拨、重复包或轨道变化不能推断连续。
    for track, previous in left.items():
        current = right[track]
        if previous.stream != current.stream or current.first <= previous.last:
            return None
    start = max(edge.last + edge.duration for edge in left.values())
    end = min(edge.first for edge in right.values())
    return max(
        0,
        int(end.to_integral_value(rounding=ROUND_FLOOR))
        - int(start.to_integral_value(rounding=ROUND_CEILING)),
    )


def reconnect_evidence(root: Path, sealed: list[RecordingRun]) -> list[ReconnectEvidence]:
    """仅在已核验续录关系后使用。清单不一致、协议切换或旧记录缺证据时保留未知。"""

    @lru_cache(maxsize=2)
    def packets(run: RecordingRun) -> dict[str, Edge] | None:
        return _verified_ts(root, run)

    results = []
    for prior, current in pairwise(sealed):
        info = current.process_info
        if info.get("gap_reason") != "DISCONNECT":
            continue
        skipped = pts_gap = None
        left = prior.process_info.get("hls_boundary")
        right = info.get("hls_boundary")
        if (
            prior.process_info.get("input_protocol") == info.get("input_protocol") == "HLS"
            and isinstance(left, dict)
            and isinstance(right, dict)
            and re.fullmatch("[0-9a-f]{64}", str(left.get("key")))
            and left["key"] == right.get("key")
            and left.get("format") == right.get("format") in ("mpegts", "mp4")
        ):
            expected = left.get("next_sequence")
            first = right.get("first_sequence")
            after = right.get("next_sequence")
            if (
                type(expected) is int
                and type(first) is int
                and type(after) is int
                and 0 <= expected <= first < after
            ):
                skipped = first - expected
                if right["format"] == "mpegts" and right.get("first_discontinuity") is False:
                    previous_packets, current_packets = packets(prior), packets(current)
                    if previous_packets and current_packets:
                        pts_gap = _dual_pts_gap(previous_packets, current_packets)
        results.append(
            ReconnectEvidence(
                current.run_no,
                info["start_ms"] - info["previous_end_ms"],
                _receipt_interval(prior, current),
                skipped,
                pts_gap,
            )
        )
    return results
