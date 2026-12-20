"""M1-02 直播详情，仅汇总已有证据，不读取媒体或按墙钟推算漏录。"""

from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.sql.elements import ColumnElement

from finintel.db.models import LiveSession, RecordingGap, RecordingRun

from .media_discontinuity import MEDIA_DISCONTINUITY


class RecordingQuality(BaseModel):
    runs: int = 0
    dns_failed_candidates: int = 0
    hls_stalls: int = 0
    verified_gap_count: int = 0
    verified_gap_ms: int = 0
    first_media_ms: int | None = None
    longest_receipt_interval_ms: int | None = None
    last_recovery_ms: int | None = None
    incomplete: bool = False
    last_protocol: Literal["FLV", "HLS"] | None = None


def _stamp(value: object) -> datetime | None:
    if isinstance(value, str):
        try:
            stamp = datetime.fromisoformat(value)
            return stamp if stamp.tzinfo else None
        except (ValueError, OverflowError):
            pass
    return None


def _elapsed(start: datetime | None, end: datetime | None) -> int | None:
    if start is None or end is None or start > end:
        return None
    return (end - start) // timedelta(milliseconds=1)


def summarize(
    detected: datetime, runs: Iterable[Mapping[str, object]], gaps: Iterable[tuple[int, int]]
) -> RecordingQuality | None:
    result = RecordingQuality()
    previous = stalled = None
    seen_media = False
    intervals: list[int] = []
    for info in runs:
        result.runs += 1
        failures = info.get("candidate_failures")
        if isinstance(failures, dict):
            result.dns_failed_candidates += sum(
                count
                for key, count in failures.items()
                if isinstance(key, str) and ":FLV:DNS_" in key and type(count) is int and count > 0
            )
        if info.get("hls_failure") == "MediaStalled":
            result.hls_stalls += 1
        first = _stamp(info.get("input_first_media_at"))
        if not first:
            result.incomplete = True
            continue
        if not seen_media:
            seen_media = True
            result.first_media_ms = _elapsed(detected, first)
        protocol = info.get("input_protocol")
        result.last_protocol = "FLV" if protocol == "FLV" else "HLS" if protocol == "HLS" else None
        interval = _elapsed(previous, first)
        if interval is not None:
            intervals.append(interval)
        recovery = _elapsed(stalled, first)
        if recovery is not None:
            result.last_recovery_ms = recovery
        within = info.get("last_stream_recovery_ms")
        if type(within) is int and within >= 0:
            result.last_recovery_ms = within
        gap = info.get("max_stream_input_gap_ms") or info.get("last_stream_input_gap_ms")
        if type(gap) is int and gap >= 0:
            intervals.append(gap)
        previous = _stamp(info.get("input_last_media_at"))
        stalled = _stamp(info.get("media_stall_at"))
        # 跨运行边界未做双轨比对，不能拿时间轴或接收间隔补齐证据。
        if result.runs > 1 or info.get("media_gap_validation") != "VERIFIED":
            result.incomplete = True
    if not result.runs:
        return None
    result.longest_receipt_interval_ms = max(intervals, default=None)
    right = -1
    for start, end in gaps:
        if end <= start:
            continue
        if start > right:
            result.verified_gap_count += 1
        result.verified_gap_ms += max(0, end - max(start, right))
        right = max(right, end)
    return result


def quality_columns() -> tuple[ColumnElement[Any], ColumnElement[Any]]:
    # 只投影固定字段，不把完整运行清单、地址摘要或原始分片列表读入 API。
    keys = (
        "candidate_failures",
        "hls_failure",
        "input_first_media_at",
        "input_last_media_at",
        "media_stall_at",
        "input_protocol",
        "media_gap_validation",
        "last_stream_recovery_ms",
        "max_stream_input_gap_ms",
        "last_stream_input_gap_ms",
    )
    info = func.jsonb_build_object(
        *(part for k in keys for part in (k, RecordingRun.process_info[k]))
    )
    runs = (
        select(func.jsonb_agg(aggregate_order_by(info, RecordingRun.run_no)))
        .where(RecordingRun.session_id == LiveSession.id)
        .correlate(LiveSession)
        .scalar_subquery()
    )
    span = func.jsonb_build_array(RecordingGap.start_ms, RecordingGap.end_ms)
    gaps = (
        select(func.jsonb_agg(aggregate_order_by(span, RecordingGap.start_ms)))
        .where(
            RecordingGap.session_id == LiveSession.id,
            RecordingGap.reason == MEDIA_DISCONTINUITY,
            RecordingGap.precision == "PTS",
            RecordingGap.end_ms.is_not(None),
        )
        .correlate(LiveSession)
        .scalar_subquery()
    )
    return runs.label("quality_runs"), gaps.label("quality_gaps")
