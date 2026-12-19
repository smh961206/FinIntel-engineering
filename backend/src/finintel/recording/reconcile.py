"""合成流及常态录制异常退出对账。仅确认数据库已登记摘要的前缀和最终清单。"""

import asyncio
import hashlib
import json
import logging
import subprocess
from dataclasses import asdict
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from finintel.db.models import (
    Creator,
    LiveSession,
    MediaSegment,
    RecordingLease,
    RecordingRun,
    ResourceRevision,
)
from finintel.db.session import Database
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic

from .lease import LeaseConflict, Ticket, register_capture
from .rolling import StoragePressure, sealed_digest, spool_gaps
from .supervisor import _claim
from .tail import Tail, verify_tail

logger = logging.getLogger(__name__)


def verify_prefix(root: Path, run: RecordingRun) -> str:
    """在同一录制锁内复核快照。未提交的磁盘文件绝不参与计算恢复位置。"""
    info = run.process_info
    batches = info.get("audio_batches")
    if batches is None:
        if any(key in info for key in ("manifest", "manifest_sha256", "last_end_ms")):
            raise ValueError("封存元数据不全")
        return "FAILED"
    if (
        type(batches) is not int
        or batches <= 0
        or run.state not in ("RECORDING", "INTERRUPTED", "STOPPING")
    ):
        raise ValueError("封存批次不符")
    folder = root / run.id.hex
    filename = f"rolling-{batches:06d}.json"
    path = folder / filename
    if (
        info.get("manifest") != filename
        or folder.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 4 * 1024**2
    ):
        raise ValueError("封存清单不可用")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != info["manifest_sha256"]:
        raise ValueError("清单摘要不符")
    data = json.loads(raw)
    if (data["session"], data["run"], data["fence"]) != (
        str(run.session_id),
        str(run.id),
        run.fence,
    ):
        raise ValueError("清单归属不符")
    records = data["segments"]
    if len(records) != 5 * batches:
        raise ValueError("封存片数不符")
    if spool_gaps(records, info["start_ms"]) != data.get("spool_gaps", []):
        raise ValueError("滚动 TS 缺口不匹配")
    for i, (piece, digest) in enumerate(zip(records, data["spool_sha256"], strict=True)):
        name, start, end, size = piece
        if (
            name != f"spool-{i:06d}.ts"
            or type(start) is not int
            or type(end) is not int
            or start < 0
            or end <= start
        ):
            raise ValueError("封存片偏移不符")
        if sealed_digest(folder / name) != digest or (folder / name).stat().st_size != size:
            raise ValueError("封存片摘要或长度不符")
    if records[-1][2] != info["last_end_ms"]:
        raise ValueError("封存终点不符")
    return "INTERRUPTED"


async def _finish(
    database: Database, creator: UUID, snapshot: RecordingRun, terminal: str, tail: Tail
) -> None:
    async with database.session() as db, db.begin():
        lease = await db.scalar(
            select(RecordingLease).where(RecordingLease.creator_id == creator).with_for_update()
        )
        run = await db.get(RecordingRun, snapshot.id, with_for_update=True)
        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        if (
            not lease
            or lease.expires_at > now
            or lease.session_id != snapshot.session_id
            or lease.owner_id != str(snapshot.id)
            or lease.fence != snapshot.fence
            or not run
            or run.ended_at is not None
            or run.run_no != snapshot.run_no
            or run.state != snapshot.state
            or run.session_id != snapshot.session_id
            or run.fence != snapshot.fence
            or run.process_info != snapshot.process_info
        ):
            raise LeaseConflict("对账期间租约或批次已变化")
        if tail.videos:
            if await db.scalar(
                select(RecordingRun.id).where(
                    RecordingRun.session_id == run.session_id, RecordingRun.run_no > run.run_no
                )
            ):
                raise LeaseConflict("已有后续录制")
            ticket = Ticket(creator, run.session_id, run.id, run.run_no, run.fence)
            await register_capture(db, ticket, tail.videos, tail.gaps, now)
        run.state = "RECONNECT_WAIT" if tail.final else terminal
        run.ended_at = now
        info = dict(run.process_info)
        info.pop("pending_final_sha256", None)
        run.process_info = {
            **info,
            **tail.final,
            "reconciled": True,
            "tail_unverified": not tail.final,
            "recovered_videos": len(tail.videos),
            "gaps": tail.gaps,
        }


async def reconcile_page(
    database: Database, root: Path, *, after: UUID | None = None, limit: int = 8
) -> UUID | None:
    """分页扫描过期合成租约。上一页返回游标，末页返回 None。"""
    if not 1 <= limit <= 100:
        raise ValueError("对账批量无效")
    query = (
        select(RecordingRun, LiveSession.creator_id)
        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
        .join(RecordingLease, RecordingLease.creator_id == LiveSession.creator_id)
        .where(
            RecordingLease.expires_at <= func.clock_timestamp(),
            RecordingLease.session_id == RecordingRun.session_id,
            RecordingLease.fence == RecordingRun.fence,
            RecordingRun.ended_at.is_(None),
            RecordingRun.state.in_(("STARTING", "RECORDING")),
            RecordingRun.process_info["synthetic"].as_boolean().is_(True),
        )
        .order_by(RecordingRun.id)
        .limit(limit)
    )
    if after is not None:
        query = query.where(RecordingRun.id > after)
    async with database.session() as db:
        page = (await db.execute(query)).all()
    for run, creator in page:
        try:
            lock = root / f"{creator}.lock"
            if not lock.is_file() or lock.stat().st_size != 32:
                raise LeaseConflict("缺少原录制锁")
            with _claim(root, creator) as (_, lock_id):
                if (
                    lock_id != run.process_info["lock_id"]
                    or run.process_info.get("synthetic") is not True
                ):
                    raise LeaseConflict("锁或运行类型不符")
                terminal = await asyncio.to_thread(verify_prefix, root, run)
                tail = await asyncio.to_thread(verify_tail, root, run)
                await _finish(database, creator, run, terminal, tail)
        except (
            LeaseConflict,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            StoragePressure,
            subprocess.SubprocessError,
        ) as exc:
            logger.warning("录制待对账 run=%s error=%s", run.id, type(exc).__name__)
    return page[-1][0].id if len(page) == limit else None


async def recover_real_prefix(
    database: Database,
    root: Path,
    session_id: UUID,
    run_id: UUID,
    *,
    expired: bool = False,
    reviewed_spool: str | None = None,
) -> None:
    """持原博主锁核对已结束的真实运行，或过期且原进程已退出的常态录制。"""
    async with database.session() as db:
        live = await db.get(LiveSession, session_id)
        snapshot = await db.get(RecordingRun, run_id)
        if not live or not snapshot or snapshot.session_id != session_id:
            raise LeaseConflict("恢复场次与运行不匹配")
        creator_id = live.creator_id
    lock = root / f"{creator_id}.lock"
    if not lock.is_file() or lock.is_symlink() or lock.stat().st_size != 32:
        raise LeaseConflict("缺少原录制锁")
    with _claim(root, creator_id) as (_, lock_id):
        async with database.session() as db:
            lease = await db.scalar(
                select(RecordingLease).where(RecordingLease.creator_id == creator_id)
            )
            now = await db.scalar(select(func.clock_timestamp()))
            if (
                not lease
                or not now
                or lease.expires_at > now
                or lease.owner_id != str(run_id)
                or lease.fence != snapshot.fence
            ):
                raise LeaseConflict("录制租约未释放或代次已更新")
        if (
            snapshot.process_info.get("synthetic") is not False
            or snapshot.process_info.get("continuous") is not True
            or snapshot.process_info.get("lock_id") != lock_id
        ):
            raise LeaseConflict("真实录制恢复条件不符")
        if expired:
            if (
                snapshot.ended_at
                or snapshot.state not in ("STARTING", "RECORDING", "STOPPING")
                or not snapshot.process_info.get("auto_identity")
            ):
                raise LeaseConflict("不是待恢复的常态录制")
        elif (
            snapshot.state != "INTERRUPTED"
            or not snapshot.ended_at
            or snapshot.process_info.get("manual_stop")
        ):
            raise LeaseConflict("非异常结束的录制")
        await asyncio.to_thread(verify_prefix, root, snapshot)
        tail = await asyncio.to_thread(verify_tail, root, snapshot)
        spool_evidence: dict[str, object] | None = None
        if reviewed_spool is not None:
            from .spool_recovery import recover_spool

            if expired or tail.videos or tail.final:
                raise LeaseConflict("不是待核验的首段中断")
            video = await asyncio.to_thread(recover_spool, root, snapshot, reviewed_spool)
            tail = Tail((video,), [], {})
            spool_evidence = {"sha256": reviewed_spool, "video": asdict(video)}
        elif (
            not tail.videos
            and not tail.final
            and (
                expired
                or snapshot.process_info.get("stop_reason") == "STORAGE"
                or snapshot.process_info.get("recoverable_failure")
                in ("RecorderProcessFailed", "SpoolTimelineError")
            )
        ):
            from .spool_recovery import recover_published_spool

            restored = await asyncio.to_thread(recover_published_spool, root, snapshot)
            if restored:
                video, digest = restored
                # 续录首段也须登记上一运行的真实缺口。
                from .session import Session

                session = Session(
                    snapshot.session_id,
                    snapshot.started_at,
                    run_no=snapshot.run_no,
                    recorder="STARTING",
                    last_end_ms=snapshot.process_info.get("previous_end_ms"),
                    gap_reason=snapshot.process_info.get("gap_reason"),
                    gap_precision=snapshot.process_info.get("gap_precision"),
                )
                _, gap = session.media(
                    snapshot.run_no, video.start_ms, video.end_ms, precision="PTS"
                )
                tail = Tail((video,), [asdict(gap)] if gap else [], {})
                spool_evidence = {"sha256": digest, "video": asdict(video), "automatic": True}
        if not expired and (not tail.videos or tail.final):
            raise LeaseConflict("缺少已核验滚动录像前缀")
        async with database.session() as db, db.begin():
            await db.get(Creator, creator_id, with_for_update=True)
            current = await db.get(LiveSession, session_id, with_for_update=True)
            lease = await db.scalar(
                select(RecordingLease)
                .where(RecordingLease.creator_id == creator_id)
                .with_for_update()
            )
            run = await db.get(RecordingRun, run_id, with_for_update=True)
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            if (
                not current
                or not run
                or not lease
                or lease.expires_at > now
                or lease.session_id != session_id
                or lease.fence != snapshot.fence
                or lease.owner_id != str(run_id)
                or run.session_id != session_id
                or run.fence != snapshot.fence
                or run.run_no != snapshot.run_no
                or run.state != snapshot.state
                or run.ended_at != snapshot.ended_at
                or run.process_info != snapshot.process_info
                or await db.scalar(
                    select(RecordingRun.id)
                    .where(
                        RecordingRun.session_id == session_id, RecordingRun.run_no > snapshot.run_no
                    )
                    .limit(1)
                )
            ):
                raise LeaseConflict("恢复期间运行或租约发生变化")
            if (
                tail.videos
                and run.process_info.get("recovered_video_end_ms") == tail.videos[-1].end_ms
            ):
                return
            if await db.scalar(
                select(MediaSegment.id).where(MediaSegment.run_id == run_id).limit(1)
            ):
                raise LeaseConflict("已有未对账的录像登记")
            ticket = Ticket(creator_id, session_id, run_id, run.run_no, run.fence, True)
            if tail.videos:
                await register_capture(
                    db, ticket, tail.videos, tail.gaps, now, from_spool=spool_evidence is not None
                )
            info = dict(run.process_info)
            if reviewed_spool is not None and (
                current.state != "ACTIVE" or current.platform_state != "LIVE" or current.ended_at
            ):
                raise LeaseConflict("仅允许复核本场直播中断")
            if spool_evidence:
                info["ts_recovery"] = spool_evidence
            if expired:
                run.ended_at = now
                run.state = (
                    "STOPPED" if tail.final else ("INTERRUPTED" if tail.videos else "FAILED")
                )
                info["orphaned_at"] = lease.heartbeat_at.isoformat()
                info.setdefault("stop_reason", "FAILURE")
                if run.run_no == 1 and info.get("auto_identity"):
                    info.setdefault("reconnect_attempt", 0)
                if tail.final:
                    info.pop("pending_final_sha256", None)
                    info.pop("sealed_videos", None)
            if tail.videos and not tail.final:
                info["recovered_video_end_ms"] = tail.videos[-1].end_ms
            run.process_info = {
                **info,
                **tail.final,
                "recovered_videos": len(tail.videos),
                "tail_unverified": not tail.final,
                "gaps": tail.gaps,
            }
            version = await db.get(
                ResourceRevision, ("live_session", str(session_id)), with_for_update=True
            )
            if version:
                version.revision += 1
                version.updated_at = now
            await DomainEventWriter().append(
                db,
                topic=EventTopic.LIVE_RECORDING_UPDATED,
                object_id=session_id,
                payload={
                    "session_id": session_id,
                    "recording_state": run.state,
                    "session_state": current.state,
                    "recorded_ms": sum(v.end_ms - v.start_ms for v in tail.videos),
                },
            )


async def reconcile_expired(database: Database, root: Path) -> None:
    """在轮询之外对账，即使已下播也不能让过期运行阻塞关场。"""
    async with database.session() as db:
        candidates = (
            await db.execute(
                select(RecordingRun.session_id, RecordingRun.id)
                .join(RecordingLease, RecordingLease.session_id == RecordingRun.session_id)
                .where(
                    RecordingLease.expires_at <= func.clock_timestamp(),
                    RecordingLease.fence == RecordingRun.fence,
                    RecordingRun.ended_at.is_(None),
                    RecordingRun.state.in_(("STARTING", "RECORDING", "STOPPING")),
                    RecordingRun.process_info["auto_identity"].astext.is_not(None),
                )
            )
        ).all()
    for session_id, run_id in candidates:
        try:
            await recover_real_prefix(database, root, session_id, run_id, expired=True)
        except (
            LeaseConflict,
            OSError,
            ValueError,
            TypeError,
            KeyError,
            StoragePressure,
            subprocess.SubprocessError,
        ) as exc:
            logger.warning("常态录制待对账 run=%s error=%s", run_id, type(exc).__name__)


async def watch_expired(database: Database, root: Path) -> None:
    while True:
        try:
            await reconcile_expired(database, root)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            logger.warning("常态录制对账暂不可用 error=%s", type(exc).__name__)
        await asyncio.sleep(15)
