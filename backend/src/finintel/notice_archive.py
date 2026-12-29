"""关场后从登记事实巡检录像和转写尾部。无媒体读取，不触发重跑。"""

from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from finintel.db.models import (
    LiveSession,
    MediaSegment,
    Notification,
    PlatformAccount,
    RecordingRun,
)
from finintel.history import visible
from finintel.notice_live import PLATFORMS, LiveAssessment
from finintel.notices import Signal
from finintel.recording.retirement import recording_files_retired
from finintel.recording.tail_note import reviewed_tail


def archive_alerts(
    session: UUID,
    run: UUID,
    platform: str,
    failure: bool,
    recovered: bool,
    video_end: int | None,
    audio_end: int | None,
    review: str | None,
    assessment: LiveAssessment,
    *,
    tail_resolution: str | None = None,
) -> list[Signal]:
    result = []
    key = f"archive:{run}"
    if failure and not recovered:
        result.append(
            Signal(
                key=key,
                reason="RECORDING_ARCHIVE",
                severity="critical",
                title=f"{PLATFORMS[platform]}录像封存未完成",
                body=(
                    "已有部分录像登记，请在回放中核对可用片段。其余部分尚未核实。"
                    if video_end
                    else "本次录制尚无录像登记，请在录制诊断中查看封存记录。"
                ),
                target="live",
                object_id=session,
                platform=platform,
                evidence="partial" if video_end else "missing",
            )
        )
    elif recovered:
        assessment.resolutions[key] = "已核对本次录像的恢复凭据和登记终点。原始异常保留。"

    tail_key = f"audio-tail:{run}"
    if recovered and video_end and audio_end and video_end - audio_end >= 1000 and tail_resolution:
        assessment.resolutions[tail_key] = tail_resolution
    elif (
        video_end
        and (
            review in ("UNVERIFIED", "FROZEN")
            or (review is None and recovered and audio_end is not None)
        )
        and (audio_end is None or video_end - audio_end >= 1000)
    ):
        amount = (
            f"录像末尾有 {(video_end - audio_end) / 1000:.3f} 秒未登记为转写音频。"
            if audio_end is not None
            else "本次录像未登记转写音频。"
        )
        result.append(
            Signal(
                key=tail_key,
                reason="RECORDING_AUDIO_TAIL",
                severity="warning",
                title=f"{PLATFORMS[platform]}录像与转写音频范围不一致",
                body=amount + "请对照回放核实是否有讲话。已生成的总结不会自动改写。",
                target="live",
                object_id=session,
                platform=platform,
                evidence=f"{video_end}:{audio_end}",
            )
        )
    elif video_end and audio_end and video_end - audio_end < 1000:
        assessment.resolutions[tail_key] = "录像与转写音频登记终点差已小于一秒。"
    elif review not in ("CHECKED", "APPENDED", "SUPERSEDED"):
        assessment.unverified_prefixes += (tail_key,)
    return result


async def archive_signals(
    db: AsyncSession, now: datetime, assessment: LiveAssessment
) -> list[Signal]:
    # 短期扫描最近的自然关场。未解除通知跨窗继续查，避免到期自动报恢复。
    later = aliased(RecordingRun)
    info = RecordingRun.process_info
    review = info["audio_review_v1"]["state"].astext
    failed = info["stop_error_stage"].astext.in_(("FINALIZE", "PUBLISH"))
    active = select(Notification.object_id).where(
        Notification.reason.in_(("RECORDING_ARCHIVE", "RECORDING_AUDIO_TAIL")),
        Notification.resolved_at.is_(None),
    )

    def end(track: str) -> ColumnElement[int]:
        return (
            select(func.max(MediaSegment.end_ms))
            .where(MediaSegment.run_id == RecordingRun.id, MediaSegment.track == track)
            .correlate(RecordingRun)
            .scalar_subquery()
        )

    rows = await db.execute(
        select(
            LiveSession.id,
            RecordingRun.id,
            PlatformAccount.platform,
            RecordingRun.state,
            failed,
            review,
            end("video"),
            end("audio"),
            info["independent_video_recovery"]["after_end"]["event_id"].astext,
            info["recovered_video_end_ms"],
            info["video_tail_recovery"]["after_live_end"],
            info["video_tail_recovery"]["end_ms"],
        )
        .select_from(LiveSession)
        .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
        .join(RecordingRun, RecordingRun.session_id == LiveSession.id)
        .where(
            LiveSession.state == "CLOSED",
            LiveSession.platform_state == "OFFLINE",
            LiveSession.ended_at <= now - timedelta(seconds=90),
            or_(LiveSession.ended_at >= now - timedelta(days=7), LiveSession.id.in_(active)),
            visible("live", LiveSession.id),
            ~recording_files_retired(),
            RecordingRun.ended_at.is_not(None),
            func.jsonb_typeof(info["synthetic"]) == "boolean",
            info["synthetic"].astext == "false",
            info["auto_identity"].astext.is_not(None),
            info["manual_stop"].astext.is_distinct_from("true"),
            info["stop_reason"].astext.is_distinct_from("MANUAL"),
            info["deferred_archive"].astext.is_(None),
            or_(
                failed,
                review.in_(("UNVERIFIED", "FROZEN")),
                info["independent_video_recovery"].astext.is_not(None),
                info["video_tail_recovery"].astext.is_not(None),
                LiveSession.id.in_(active),
            ),
            ~select(later.id)
            .where(later.session_id == LiveSession.id, later.run_no > RecordingRun.run_no)
            .exists(),
        )
    )
    result = []
    for (
        sid,
        rid,
        platform,
        state,
        failure,
        status,
        video,
        audio,
        proof,
        extent,
        tail,
        tail_end,
    ) in rows:
        recovered = video is not None and (
            (bool(proof) and type(extent) is int and extent == video)
            or (tail is True and type(tail_end) is int and tail_end == video)
        )
        resolution = None
        if (
            recovered
            and video
            and audio
            and video - audio >= 1000
            and status in (None, "FROZEN", "UNVERIFIED")
        ):
            resolution = await reviewed_tail(db, sid, rid, audio, video)
        result.extend(
            archive_alerts(
                sid,
                rid,
                platform,
                bool(failure and state in ("FAILED", "INTERRUPTED")),
                recovered,
                video,
                audio,
                status,
                assessment,
                tail_resolution=resolution,
            )
        )
    return result
