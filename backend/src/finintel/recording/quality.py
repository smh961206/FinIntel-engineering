"""M1-02 直播详情，仅汇总已有证据，不读取媒体或按墙钟推算漏录。"""

import errno
import re
from collections.abc import Iterable, Mapping
from datetime import datetime, timedelta
from typing import Any, Literal, cast, get_args

from pydantic import AwareDatetime, BaseModel, Field
from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import aggregate_order_by
from sqlalchemy.sql.elements import ColumnElement

from finintel.db.models import (
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingGap,
    RecordingRun,
)

from .media_discontinuity import MEDIA_DISCONTINUITY
from .retirement import recording_files_retired

StopReason = Literal[
    "NETWORK",
    "TIMEOUT",
    "STREAM_ENDED",
    "STATUS_STALE",
    "AUTH_UNKNOWN",
    "AUTH_BLOCKED",
    "OFFLINE",
    "TARGET_CHANGED",
    "MANUAL",
    "PERMISSION_DENIED",
    "PRECHECK",
    "STORAGE",
    "FAILURE",
]


class RecordingStopError(BaseModel):
    stage: Literal["PRECHECK", "CAPTURE", "FINALIZE", "PUBLISH"] | None = None
    exception_type: str | None = None
    errno: int | None = None
    errno_name: str | None = None
    ffmpeg_error_code: str | None = None
    ffmpeg_exit_code: int | None = None


class RecordingQuality(BaseModel):
    runs: int = 0
    dns_failed_candidates: int = 0
    hls_stalls: int = 0
    verified_gap_count: int = 0
    verified_gap_ms: int = 0
    video_without_gaps_ms: int | None = None
    first_media_ms: int | None = None
    longest_receipt_interval_ms: int | None = None
    last_recovery_ms: int | None = None
    incomplete: bool = False
    last_protocol: Literal["FLV", "HLS"] | None = None
    stop_error: RecordingStopError | None = None
    last_candidate_failure: str | None = None


def _stop_error(info: Mapping[str, object]) -> RecordingStopError | None:
    stage = info.get("stop_error_stage")
    kind = info.get("stop_error_type") or info.get("recoverable_failure")
    number = info.get("stop_error_errno")
    ffmpeg_code = info.get("ffmpeg_error_code")
    exit_code = info.get("ffmpeg_exit_code")
    error = RecordingStopError(
        stage=stage if stage in ("PRECHECK", "CAPTURE", "FINALIZE", "PUBLISH") else None,
        exception_type=kind
        if isinstance(kind, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", kind)
        else None,
        errno=number if type(number) is int else None,
        errno_name=errno.errorcode.get(number) if type(number) is int else None,
        ffmpeg_error_code=ffmpeg_code
        if isinstance(ffmpeg_code, str)
        and ffmpeg_code
        in (
            "STORAGE",
            "OUTPUT_PERMISSION",
            "TIMESTAMP",
            "INPUT",
            "FORMAT",
            "EARLY_EXIT",
            "SIGNAL",
            "EXIT",
            "UNKNOWN",
        )
        else None,
        ffmpeg_exit_code=exit_code if type(exit_code) is int else None,
    )
    return error if any(value is not None for value in error.model_dump().values()) else None


def _candidate_failure(info: Mapping[str, object]) -> str | None:
    key = info.get("last_candidate_failure")
    if not isinstance(key, str):
        return None
    parts = key.split(":")
    if len(parts) != 3:
        return None
    _, protocol, code = parts
    # API 与采集出口可独立发布。这里只接受诊断协议中的固定历史及当前分类，
    # 不依赖 API 容器内的取流实现版本。
    valid = {
        "NETWORK",
        "DNS_TIMEOUT",
        "DNS_FAILED",
        "DNS_TEMPORARY_FAILURE",
        "DNS_NAME_NOT_FOUND",
        "DNS_SYSTEM_ERROR",
        "DNS_EMPTY_RESULT",
        "TCP_REFUSED",
        "TCP_RESET",
        "TCP_TIMEOUT",
        "TCP_FAILED",
        "CONNECT_RESET",
        "CONNECT_TIMEOUT",
        "CONNECT_FAILED",
        "TLS_CERTIFICATE",
        "TLS_RESET",
        "TLS_TIMEOUT",
        "TLS_FAILED",
        "HTTP_EOF",
        "HTTP_TIMEOUT",
        "HTTP_RESET",
        "HTTP_PROTOCOL",
        "HTTP_FAILED",
        "HTTP_408",
        "HTTP_500",
        "HTTP_502",
        "HTTP_503",
        "HTTP_504",
        "FIRST_BYTE_EOF",
        "FIRST_BYTE_TIMEOUT",
        "FIRST_BYTE_RESET",
        "HLS_FIRST_BYTE_TIMEOUT",
        "HLS_RESOURCE_TIMEOUT",
        "HLS_PROTOCOL_ERROR",
        "HLS_NETWORK_ERROR",
        "HLS_HTTP_ERROR",
        "IPC_UNAVAILABLE",
        "IPC_EOF",
        "IPC_TIMEOUT",
        "REDIRECT_REJECTED",
        "HLS_REFERENCE_REJECTED",
        "FIRST_SEGMENT_STALLED",
        "FIRST_SEGMENT_FAILED",
        "PLAYLIST_FAILED",
        "NOT_FOUND",
        "HEADER_INTERRUPTED",
    }
    if protocol in ("FLV", "HLS") and code in valid:
        return f"{protocol}:{code}"
    return None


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


class RecordingRunTrace(BaseModel):
    run_no: int
    started_at: AwareDatetime
    ended_at: AwareDatetime | None
    first_at: AwareDatetime | None
    last_at: AwareDatetime | None
    recovered_at: AwareDatetime | None
    stalled_at: AwareDatetime | None
    local_wait_ms: int | None = Field(default=None, ge=0)
    reconnect_open_ms: int | None = Field(default=None, ge=0)
    config_change: Literal["audio", "video"] | None = None
    reused_connection: bool = False
    protocol: Literal["FLV", "HLS"] | None
    stop_reason: StopReason | None
    candidate_failure: str | None
    stop_error: RecordingStopError | None
    archive: Literal["FINAL", "PARTIAL", "PENDING", "UNKNOWN"]
    retired: bool
    first_registered_at: AwareDatetime | None
    input_bytes: int | None
    input_parts: int | None
    mkv_count: int | None
    mkv_bytes: int | None
    ts_count: int | None
    ts_bytes: int | None


def _count(value: object) -> int | None:
    return value if type(value) is int and value >= 0 else None


def run_trace(info: Mapping[str, object]) -> RecordingRunTrace | None:
    started = _stamp(info.get("started_at"))
    number = _count(info.get("run_no"))
    if not started or not number:
        return None
    reason = info.get("stop_reason")
    if info.get("manual_stop") is True:
        reason = "MANUAL"
    elif info.get("permission_review") is True:
        reason = "PERMISSION_DENIED"
    protocol = info.get("input_protocol")
    videos = info.get("videos")
    if not isinstance(videos, dict):
        videos = {}
    validation = info.get("media_validation_state")
    final = info.get("final") is True
    size = _count(info.get("input_bytes"))
    parts = _count(info.get("input_parts"))
    return RecordingRunTrace(
        run_no=number,
        started_at=started,
        ended_at=_stamp(info.get("ended_at")),
        first_at=_stamp(info.get("input_first_media_at")),
        last_at=_stamp(info.get("input_last_media_at")),
        recovered_at=_stamp(info.get("stream_first_media_after_reconnect_at")),
        stalled_at=_stamp(info.get("media_stall_at")),
        local_wait_ms=_count(info.get("local_wait_ms")),
        reconnect_open_ms=_count(info.get("reconnect_open_ms")),
        config_change="audio"
        if info.get("source_config_changed_track") == "audio"
        else "video"
        if info.get("source_config_changed_track") == "video"
        else None,
        reused_connection=info.get("reused_connection") is True,
        protocol="FLV" if protocol == "FLV" else "HLS" if protocol == "HLS" else None,
        stop_reason=cast(StopReason, reason) if reason in get_args(StopReason) else None,
        candidate_failure=_candidate_failure(info),
        stop_error=_stop_error(info),
        archive="PENDING"
        if validation == "PENDING" or info.get("deferred") is True
        else "PARTIAL"
        if validation == "PARTIAL"
        else "FINAL"
        if final
        else "UNKNOWN",
        retired=info.get("retired") is True,
        first_registered_at=_stamp(videos.get("first")),
        input_bytes=size,
        input_parts=(parts or 1) if size else None,
        mkv_count=_count(videos.get("count")),
        mkv_bytes=_count(videos.get("size")),
        ts_count=_count(info.get("ts_count")) if final else None,
        ts_bytes=_count(info.get("ts_bytes")) if final else None,
    )


def _video_stats() -> ColumnElement[Any]:
    # 按登记引用统计。共享文件可能被多次引用，不能当成可释放空间。
    return (
        select(
            func.jsonb_build_object(
                "count",
                func.count(MediaSegment.id),
                "size",
                func.sum(MediaBlob.size_bytes),
                "first",
                func.min(MediaSegment.created_at),
            )
        )
        .select_from(MediaSegment)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(
            MediaSegment.run_id == RecordingRun.id,
            MediaSegment.track == "video",
            MediaBlob.mime_type == "video/x-matroska",
        )
        .correlate(RecordingRun)
        .scalar_subquery()
    )


def summarize(
    detected: datetime, runs: Iterable[Mapping[str, object]], gaps: Iterable[tuple[int, int]]
) -> RecordingQuality | None:
    result = RecordingQuality()
    previous = stalled = None
    seen_media = False
    intervals: list[int] = []
    for info in runs:
        result.runs += 1
        # 只取最近运行的停录与候选失败信息，不沿用上一运行的旧异常。
        result.stop_error = _stop_error(info)
        result.last_candidate_failure = _candidate_failure(info)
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
        "local_wait_ms",
        "reconnect_open_ms",
        "source_config_changed_track",
        "reused_connection",
        "stream_first_media_after_reconnect_at",
        "input_protocol",
        "media_gap_validation",
        "last_stream_recovery_ms",
        "max_stream_input_gap_ms",
        "last_stream_input_gap_ms",
        "stop_error_stage",
        "stop_error_type",
        "stop_error_errno",
        "recoverable_failure",
        "ffmpeg_error_code",
        "ffmpeg_exit_code",
        "last_candidate_failure",
        "manual_stop",
        "stop_reason",
        "media_validation_state",
        "ts_count",
        "ts_bytes",
    )
    data = RecordingRun.process_info
    parts = data["input_capture"]["parts"]
    info = func.jsonb_build_object(
        "run_no",
        RecordingRun.run_no,
        "started_at",
        RecordingRun.started_at,
        "ended_at",
        RecordingRun.ended_at,
        "retired",
        recording_files_retired(),
        "permission_review",
        RecordingRun.state == "PERMISSION_REVIEW",
        "final",
        data["manifest"].astext == "manifest.json",
        "deferred",
        data["deferred_archive"].astext.is_not(None),
        "input_bytes",
        data["input_capture"]["size"],
        "input_parts",
        case((func.jsonb_typeof(parts) == "array", func.jsonb_array_length(parts))),
        "videos",
        _video_stats(),
        *(part for k in keys for part in (k, RecordingRun.process_info[k])),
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
