"""录制短事务。外层必须持有传给 FFmpeg 的同一博主排他锁。"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    Creator,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingGap,
    RecordingLease,
    RecordingRun,
)
from finintel.db.session import Database


class LeaseConflict(RuntimeError):
    """旧进程、租约或场次不允许本轮接管。"""


@dataclass(frozen=True, slots=True)
class Ticket:
    creator_id: UUID
    session_id: UUID
    run_id: UUID
    run_no: int
    fence: int


class LeaseStore(Protocol):
    async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket: ...

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class Video:
    name: str
    digest: str
    size: int
    start_ms: int
    end_ms: int


async def _register_video(
    db: AsyncSession, ticket: Ticket, items: tuple[Video, ...], now: datetime
) -> None:
    live = await db.get(LiveSession, ticket.session_id)
    if not live or live.creator_id != ticket.creator_id:
        raise LeaseConflict("缺少录制场次")
    for seq, video in enumerate(items):
        if video.name != f"video-{seq:06d}.mkv":
            raise ValueError("封存片序号不匹配")
        await db.execute(
            insert(MediaBlob)
            .values(
                sha256=video.digest,
                relative_path=f"{ticket.run_id.hex}/{video.name}",
                size_bytes=video.size,
                mime_type="video/x-matroska",
                state="ready",
                sealed_at=now,
            )
            .on_conflict_do_nothing()
        )
        blob = await db.scalar(
            select(MediaBlob)
            .where(
                MediaBlob.sha256 == video.digest,
                MediaBlob.state == "ready",
                MediaBlob.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if not blob or blob.size_bytes != video.size or blob.mime_type != "video/x-matroska":
            raise ValueError("封存录像摘要冲突")
        artifact = MediaArtifact(
            content_id=live.content_id,
            blob_id=blob.id,
            kind="video",
            part_no=1,
            duration_ms=video.end_ms - video.start_ms,
            retention_class="seven_days",
        )
        db.add(artifact)
        await db.flush()
        db.add(
            MediaSegment(
                run_id=ticket.run_id,
                artifact_id=artifact.id,
                track="video",
                sequence_no=seq,
                start_ms=video.start_ms,
                end_ms=video.end_ms,
                precision="PTS",
                source_pts={
                    "source": "ffmpeg_segment_csv",
                    "run_start_ms": video.start_ms - items[0].start_ms,
                    "run_end_ms": video.end_ms - items[0].start_ms,
                },
            )
        )


async def register_capture(
    db: AsyncSession,
    ticket: Ticket,
    videos: tuple[Video, ...],
    gaps: list[dict[str, Any]],
    now: datetime,
) -> None:
    if not videos:
        raise ValueError("缺少封存录像")
    await _register_video(db, ticket, videos, now)
    for gap in gaps:
        db.add(RecordingGap(session_id=ticket.session_id, **gap))


class PgLeaseStore:
    """每博主保留租约行，释放只缩短到期时间，接管递增 fence。"""

    def __init__(self, database: Database) -> None:
        self.database = database
        self.ttl = timedelta(seconds=30)

    async def recovery_point(self, creator_id: UUID, session_id: UUID) -> int | None:
        """只读合成场次的最后可恢复偏移。接管时仍须重新检查文件锁、租约和起点。"""
        async with self.database.session() as db:
            live = await db.get(LiveSession, session_id)
            if not live or live.creator_id != creator_id:
                raise LeaseConflict("恢复场次归属不符")
            active = await db.scalar(
                select(
                    or_(
                        select(RecordingLease.id)
                        .where(
                            RecordingLease.creator_id == creator_id,
                            RecordingLease.expires_at > func.clock_timestamp(),
                        )
                        .exists(),
                        select(RecordingRun.id)
                        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
                        .where(
                            LiveSession.creator_id == creator_id, RecordingRun.ended_at.is_(None)
                        )
                        .exists(),
                    ),
                )
            )
            if active:
                raise LeaseConflict("上个录制租约仍有效或尚未对账")
            last = await db.scalar(
                select(RecordingRun)
                .where(
                    RecordingRun.session_id == session_id,
                    RecordingRun.state.in_(("RECONNECT_WAIT", "INTERRUPTED")),
                    RecordingRun.process_info["audio_batches"].as_integer() > 0,
                )
                .order_by(RecordingRun.run_no.desc())
                .limit(1)
            )
            if last is None:
                return None
            end = last.process_info.get("last_end_ms")
            if last.process_info.get("synthetic") is not True or type(end) is not int or end <= 0:
                raise LeaseConflict("无可信封存终点")
            return end

    async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
        async with self.database.session() as db, db.begin():
            creator = await db.get(Creator, creator_id, with_for_update=True)
            live = await db.get(LiveSession, session_id, with_for_update=True)
            if (
                not creator
                or not creator.active
                or creator.archived_at
                or not live
                or live.creator_id != creator_id
                or live.state != "ACTIVE"
                or live.platform_state != "LIVE"
            ):
                raise LeaseConflict("博主或直播场次不可录制")
            lease = await db.scalar(
                select(RecordingLease)
                .where(RecordingLease.creator_id == creator_id)
                .with_for_update()
            )
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            if lease and lease.expires_at > now:
                raise LeaseConflict("上个录制租约仍有效")
            if await db.scalar(
                select(RecordingRun.id)
                .join(LiveSession, LiveSession.id == RecordingRun.session_id)
                .where(LiveSession.creator_id == creator_id, RecordingRun.ended_at.is_(None))
                .limit(1)
            ):
                raise LeaseConflict("旧录制尚未对账")
            last = await db.scalar(
                select(RecordingRun)
                .where(
                    RecordingRun.session_id == session_id,
                    RecordingRun.state.in_(("RECONNECT_WAIT", "INTERRUPTED")),
                )
                .order_by(RecordingRun.run_no.desc())
                .limit(1)
            )
            if last:
                previous = last.process_info.get("last_end_ms")
                if not isinstance(previous, int) or info.get("previous_end_ms") != previous:
                    raise LeaseConflict("会话封存位置已变化，须先恢复时间轴")
                if info["start_ms"] < previous:
                    raise LeaseConflict("会话起点早于上次封存位置")
            number = await db.scalar(
                select(func.max(RecordingRun.run_no)).where(RecordingRun.session_id == session_id)
            )
            if not lease:
                lease = RecordingLease(creator_id=creator_id, fence=0)
                db.add(lease)
            ticket = Ticket(creator_id, session_id, uuid4(), (number or 0) + 1, lease.fence + 1)
            lease.session_id = session_id
            lease.fence = ticket.fence
            lease.owner_id = str(ticket.run_id)
            lease.heartbeat_at = now
            lease.expires_at = now + self.ttl
            db.add(
                RecordingRun(
                    id=ticket.run_id,
                    session_id=session_id,
                    run_no=ticket.run_no,
                    fence=ticket.fence,
                    state="STARTING",
                    started_at=now,
                    process_info=info,
                )
            )
        return ticket

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        async with self.database.session() as db, db.begin():
            lease = await db.scalar(
                select(RecordingLease)
                .where(RecordingLease.creator_id == ticket.creator_id)
                .with_for_update()
            )
            run = await db.get(RecordingRun, ticket.run_id, with_for_update=True)
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            if (
                not lease
                or lease.fence != ticket.fence
                or lease.expires_at <= now
                or lease.owner_id != str(ticket.run_id)
                or lease.session_id != ticket.session_id
                or not run
                or run.ended_at is not None
                or run.fence != ticket.fence
                or run.session_id != ticket.session_id
                or run.run_no != ticket.run_no
            ):
                raise LeaseConflict("录制租约已失效")
            lease.heartbeat_at = now
            lease.expires_at = now if terminal else now + self.ttl
            info = dict(info)
            videos = info.pop("videos", ())
            run.process_info = {**run.process_info, **info}
            if terminal == "RECONNECT_WAIT":
                await register_capture(db, ticket, videos, info.get("gaps", []), now)
                run.process_info = {
                    k: v
                    for k, v in run.process_info.items()
                    if k not in ("pending_final_sha256", "sealed_videos")
                }
            if terminal:
                run.ended_at = now
                run.state = (
                    "INTERRUPTED"
                    if terminal == "FAILED" and run.process_info.get("audio_batches")
                    else terminal
                )
            elif info.get("media_started"):
                run.state = "RECORDING"
