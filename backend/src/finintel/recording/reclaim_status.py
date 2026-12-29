"""单场录制副本保护。清理预览是读快照，不授予文件写权限。"""

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import UUID

from sqlalchemy import Text, case, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import InstrumentedAttribute, aliased
from sqlalchemy.sql.elements import ColumnElement

from finintel.db.models import (
    LiveSession,
    MediaArtifact,
    MediaHold,
    MediaSegment,
    MonitorCursor,
    RecordingGap,
    RecordingLease,
    RecordingRun,
    Setting,
    Task,
)

from .audio_status import confirmed_audio_clause
from .retirement import recording_files_retired

RECOVERY_BLOCK = "存在退役、未结束或待恢复的录制"
ENVELOPE_PREFIX = "recording.envelope.v1."
PLAN_PREFIX = "recording.reclaim.v1."


async def recording_protected(db: AsyncSession) -> bool:
    return bool(
        await db.scalar(
            select(LiveSession.id)
            .where(LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")))
            .limit(1)
        )
        or await db.scalar(
            select(MonitorCursor.id)
            .where(
                MonitorCursor.kind == "live",
                MonitorCursor.state.in_(("LIVE", "UNKNOWN"))
                | (MonitorCursor.cursor_data["last_known"].astext == "LIVE"),
            )
            .limit(1)
        )
        or await db.scalar(select(RecordingRun.id).where(RecordingRun.ended_at.is_(None)).limit(1))
        or await db.scalar(
            select(RecordingLease.id)
            .where(RecordingLease.expires_at > func.clock_timestamp())
            .limit(1)
        )
    )


def protections(sid: UUID | InstrumentedAttribute[UUID]) -> dict[str, ColumnElement[bool]]:
    other = aliased(MediaArtifact)
    audio = (
        select(MediaSegment.id)
        .where(MediaSegment.run_id == RecordingRun.id, MediaSegment.track == "audio")
        .correlate(RecordingRun)
        .exists()
    )
    shared = (
        select(other.id)
        .where(
            other.blob_id == MediaArtifact.blob_id,
            other.id != MediaArtifact.id,
            other.released_at.is_(None),
        )
        .correlate(MediaArtifact)
        .exists()
    )
    links = (
        select(MediaSegment.id)
        .select_from(RecordingRun)
        .join(MediaSegment, MediaSegment.run_id == RecordingRun.id)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .where(RecordingRun.session_id == sid)
        .correlate(LiveSession)
    )
    # 对本场音频引用和成功证据做集合差。逐片关联 EXISTS 或反连接在长场
    # 可能重复扫描历史占用。匹配键必须同时包含引用和内容，重复成功只能抵一片。
    refs = links.with_only_columns(MediaSegment.artifact_id, MediaArtifact.content_id).where(
        MediaSegment.track == "audio"
    )
    successful = (
        refs.join(MediaHold, MediaHold.artifact_id == MediaSegment.artifact_id)
        .join(Task, Task.id == MediaHold.task_id)
        .where(
            MediaHold.reason == "asr",
            MediaHold.released_at.is_not(None),
            Task.kind == "live_segment.asr",
            Task.state == "SUCCESS",
            Task.content_id == MediaArtifact.content_id,
        )
    )
    missing = refs.except_(successful)
    info = RecordingRun.process_info
    review = info["audio_review_v1"]
    return {
        "存在未闭合缺口或双轨断点": select(RecordingGap.id)
        .where(
            RecordingGap.session_id == sid,
            RecordingGap.end_ms.is_(None) | (RecordingGap.reason == "MEDIA_DISCONTINUITY"),
        )
        .correlate(LiveSession)
        .exists(),
        "音频尾段核验未通过": select(RecordingRun.id)
        .where(
            RecordingRun.session_id == sid,
            review.is_not(None),
            ~func.coalesce(review["state"].astext.in_(("CHECKED", "APPENDED")), False),
        )
        .correlate(LiveSession)
        .exists(),
        RECOVERY_BLOCK: select(RecordingRun.id)
        .where(
            RecordingRun.session_id == sid,
            recording_files_retired()
            | RecordingRun.ended_at.is_(None)
            | RecordingRun.state.not_in(("STOPPED", "RECONNECT_WAIT"))
            | RecordingRun.process_info["deferred_archive"].astext.is_not(None)
            | RecordingRun.process_info["independent_video_recovery"].astext.is_not(None)
            | RecordingRun.process_info["video_tail_recovery"].astext.is_not(None)
            | RecordingRun.process_info["recovered_video_end_ms"].astext.is_not(None)
            | RecordingRun.process_info["media_validation_state"].astext.in_(
                ("PENDING", "PARTIAL")
            ),
        )
        .correlate(LiveSession)
        .exists(),
        "音频尚未按最终清单完整登记": select(RecordingRun.id)
        .where(RecordingRun.session_id == sid, ~confirmed_audio_clause() | ~audio)
        .correlate(LiveSession)
        .exists(),
        "转写未全部成功或仍占用音频": missing.exists(),
        "有其他媒体引用同一文件": links.where(shared).exists(),
    }


def cleanup_columns() -> tuple[ColumnElement[Any], ...]:
    checks = protections(LiveSession.id)
    return (
        case(
            (
                LiveSession.state == "CLOSED",
                func.jsonb_build_object(*(v for pair in checks.items() for v in pair)),
            )
        ).label("cleanup_checks"),
        select(Setting.value["released_bytes"])
        .where(
            LiveSession.state == "CLOSED",
            Setting.key == PLAN_PREFIX + cast(LiveSession.id, Text),
            Setting.value["status"].astext.in_(("DONE", "TS_DONE")),
        )
        .correlate(LiveSession)
        .scalar_subquery()
        .label("released_bytes"),
    )


def cleanup_blocks(
    row: Mapping[Any, Any], blocker: str | None, runs: Sequence[Mapping[str, Any]]
) -> list[str]:
    if row.get("session_state") != "CLOSED" or not row.get("ended_at"):
        return ["场次尚未关闭"]
    reasons = ["仍有媒体占用或场次保护，请保留录制文件"] if blocker else []
    if not runs or any(
        not r.get("ended_at")
        or r.get("final") is not True
        or r.get("media_validation_state")
        or r.get("media_gap_validation") != "VERIFIED"
        or not (r.get("videos") or {}).get("count")
        for r in runs
    ):
        reasons.append("正式录像封存、登记或双轨核验不完整")
    reasons.extend(k for k, v in (row.get("cleanup_checks") or {}).items() if v is True)
    return reasons
