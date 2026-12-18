"""仅按合成场次已登记的会话区间定位候选录像，不生成逐帧时间或播放地址。"""

from collections.abc import Iterable
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingGap,
    RecordingRun,
)


class VideoSlice(BaseModel):
    model_config = ConfigDict(frozen=True)
    segment_id: UUID
    artifact_id: UUID
    sequence_no: int
    start_ms: int
    end_ms: int
    offset_ms: int


class VideoMapping(BaseModel):
    model_config = ConfigDict(frozen=True)
    status: Literal["MAPPED", "GAP", "INCOMPLETE", "INVALID", "UNAVAILABLE"]
    items: tuple[VideoSlice, ...] = ()


def _cover(audio: MediaSegment, origin: int, videos: Iterable[MediaSegment]) -> VideoMapping:
    """要求有序半开区间相接且完整覆盖，失败时不返回局部结果。"""
    pts = audio.source_pts
    count = pts.get("sample_count") if isinstance(pts, dict) else None
    if (
        audio.track != "audio"
        or audio.precision != "SEGMENT"
        or type(count) is not int
        or count <= 0
        or type(pts.get("sample_rate")) is not int
        or pts.get("sample_rate") != 16000
        or audio.end_ms - audio.start_ms != (count + 15) // 16
    ):
        return VideoMapping(status="INVALID")
    slices: list[VideoSlice] = []
    cursor = audio.start_ms
    for video in videos:
        start = max(audio.start_ms, video.start_ms)
        end = min(audio.end_ms, video.end_ms)
        if (
            video.run_id != audio.run_id
            or video.track != "video"
            or video.precision != "PTS"
            or video.start_ms < origin
            or not isinstance(video.source_pts, dict)
            or type(video.source_pts.get("run_start_ms")) is not int
            or type(video.source_pts.get("run_end_ms")) is not int
            or video.source_pts
            != {
                "source": "ffmpeg_segment_csv",
                "run_start_ms": video.start_ms - origin,
                "run_end_ms": video.end_ms - origin,
            }
            or start >= end
            or start < cursor
        ):
            return VideoMapping(status="INVALID")
        if start > cursor or (slices and video.sequence_no != slices[-1].sequence_no + 1):
            return VideoMapping(status="INCOMPLETE")
        slices.append(
            VideoSlice(
                segment_id=video.id,
                artifact_id=video.artifact_id,
                sequence_no=video.sequence_no,
                start_ms=start,
                end_ms=end,
                offset_ms=start - video.start_ms,
            )
        )
        cursor = end
    if cursor != audio.end_ms:
        return VideoMapping(status="INCOMPLETE")
    return VideoMapping(status="MAPPED", items=tuple(slices))


async def map_audio(db: AsyncSession, session_id: UUID, segment_id: UUID) -> VideoMapping:
    """调用方须维持同一个可重复读快照。仅核查数据库登记，不声称文件可播放。"""
    audio = await db.get(MediaSegment, segment_id)
    if not audio or audio.track != "audio":
        return VideoMapping(status="INVALID")
    run = await db.get(RecordingRun, audio.run_id)
    live = await db.get(LiveSession, session_id)
    source = await db.get(MediaArtifact, audio.artifact_id)
    if (
        not live
        or not run
        or run.session_id != session_id
        or not isinstance(run.process_info, dict)
        or run.process_info.get("synthetic") is not True
        or not source
        or source.content_id != live.content_id
        or source.kind != "audio"
        or source.duration_ms != audio.end_ms - audio.start_ms
    ):
        return VideoMapping(status="INVALID")
    if run.state != "RECONNECT_WAIT" or run.process_info.get("manifest") != "manifest.json":
        return VideoMapping(status="INCOMPLETE")
    gap = await db.scalar(
        select(RecordingGap.id)
        .where(
            RecordingGap.session_id == session_id,
            RecordingGap.start_ms < audio.end_ms,
            or_(RecordingGap.end_ms.is_(None), RecordingGap.end_ms > audio.start_ms),
        )
        .limit(1)
    )
    if gap:
        return VideoMapping(status="GAP")
    scope = (MediaSegment.run_id == run.id, MediaSegment.track == "video")
    origin = await db.scalar(
        select(MediaSegment.start_ms).where(*scope, MediaSegment.sequence_no == 0)
    )
    if origin is None:
        return VideoMapping(status="INCOMPLETE")
    rows = await db.execute(
        select(MediaSegment, MediaArtifact, MediaBlob)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .outerjoin(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(*scope, MediaSegment.start_ms < audio.end_ms, MediaSegment.end_ms > audio.start_ms)
        .order_by(MediaSegment.start_ms)
    )
    videos = []
    for video, artifact, blob in rows:
        if (
            artifact.content_id != live.content_id
            or artifact.kind != "video"
            or artifact.duration_ms != video.end_ms - video.start_ms
        ):
            return VideoMapping(status="INVALID")
        if (
            artifact.released_at is not None
            or not blob
            or blob.state != "ready"
            or blob.deleted_at is not None
            or blob.mime_type != "video/x-matroska"
            or blob.size_bytes <= 0
        ):
            return VideoMapping(status="UNAVAILABLE")
        videos.append(video)
    return _cover(audio, origin, videos)
