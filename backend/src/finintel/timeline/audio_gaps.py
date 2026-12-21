"""逐字稿只使用有音频影响的缺口。原始录制与视频回放仍保留全部缺口。"""

from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import MediaSegment, RecordingGap, RecordingRun


def video_boundary(
    gap: RecordingGap, left: MediaSegment, right: MediaSegment, sound: MediaSegment
) -> bool:
    """只接受同一运行内相邻视频边界、整段被一片有效 PCM 覆盖的取整差。"""
    samples = sound.source_pts.get("sample_count")
    return (
        gap.reason == "MEDIA_GAP"
        and gap.precision == "PTS"
        and gap.end_ms is not None
        and 0 < gap.end_ms - gap.start_ms <= 5
        and left.track == right.track == "video"
        and sound.track == "audio"
        and left.run_id == right.run_id == sound.run_id
        and right.sequence_no == left.sequence_no + 1
        and left.end_ms == gap.start_ms
        and right.start_ms == gap.end_ms
        and sound.start_ms <= gap.start_ms
        and sound.end_ms >= gap.end_ms
        and sound.source_pts.get("sample_rate") == 16000
        and type(samples) is int
        and samples > 0
        and abs(samples - (sound.end_ms - sound.start_ms) * 16) < 16
    )


async def audio_gaps(db: AsyncSession, session: UUID, *, lock: bool = False) -> list[RecordingGap]:
    query = (
        select(RecordingGap)
        .execution_options(populate_existing=True)
        .where(RecordingGap.session_id == session)
    )
    gaps = list(await db.scalars(query.with_for_update() if lock else query))
    small = [
        g
        for g in gaps
        if g.reason == "MEDIA_GAP"
        and g.precision == "PTS"
        and g.end_ms is not None
        and 0 < g.end_ms - g.start_ms <= 5
    ]
    if not small:
        return gaps
    parts = await db.scalars(
        select(MediaSegment)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .where(
            RecordingRun.session_id == session,
            MediaSegment.start_ms <= max(g.start_ms for g in small) + 5,
            MediaSegment.end_ms >= min(g.start_ms for g in small),
        )
    )
    video = {}
    audio = []
    for part in parts:
        if part.track == "video":
            video[part.run_id, part.sequence_no] = part
        else:
            audio.append(part)
    boundaries = {
        left.end_ms: (left, right)
        for (run, seq), left in video.items()
        if (right := video.get((run, seq + 1))) is not None
    }
    ignored = {
        g.id
        for g in small
        if g.start_ms in boundaries
        and any(video_boundary(g, *boundaries[g.start_ms], piece) for piece in audio)
    }
    return [g for g in gaps if g.id not in ignored]
