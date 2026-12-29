"""采集代次已释放后的旧运行独立封存。预约只保留时间轴边界，不冒充已登记录像。"""

import asyncio
import csv
import fcntl
import hashlib
import json
import logging
import os
import subprocess
import time
from dataclasses import asdict
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError

from finintel.db.models import AuditLog, LiveSession, MediaSegment, RecordingRun, ResourceRevision
from finintel.db.session import Database
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic

from .access import media_directory
from .deferred_gap import reconcile_boundary
from .input_journal import InputEvidence
from .input_reservation import INPUT_KIND, valid_reservation
from .lease import LeaseConflict, Ticket, Video, register_capture
from .packet_edges import edges
from .retirement import recording_files_retired, recording_is_retired
from .retry import stable_run
from .rolling import (
    RollingIndex,
    StoragePressure,
    live_rolling_policy,
    publish_manifest,
    sealed_digest,
    spool_inventory,
)
from .session import Session

logger = logging.getLogger(__name__)

if TYPE_CHECKING:
    from .supervisor import Capture


def deferred_boundary(folder: Path, origin: int, evidence: InputEvidence) -> dict[str, object]:
    """进程已退出，仅快速预约关闭 CSV 中的最终展示时间。后台再完整核验。"""
    path = folder / "video.csv"
    if (
        folder.is_symlink()
        or path.is_symlink()
        or not path.is_file()
        or path.stat().st_size > 4 * 1024**2
    ):
        raise ValueError("封存预约缺少录像清单")
    raw = path.read_bytes()
    if not raw.endswith(b"\n"):
        raise ValueError("封存预约清单未关闭")
    rows = list(csv.reader(raw.decode("utf-8").splitlines()))
    previous = origin
    if not rows:
        raise ValueError("封存预约没有录像")
    for i, row in enumerate(rows):
        name = f"video-{i:06d}.mkv"
        if len(row) != 3 or row[0] != name:
            raise ValueError("封存预约清单编号不符")
        start, end = (origin + round(Decimal(v) * 1000) for v in row[1:])
        media = folder / name
        if (
            start < previous - 40
            or end <= max(start, previous)
            or (i == 0 and abs(start - origin) > 40)
            or media.is_symlink()
            or not media.is_file()
            or not media.stat().st_size
        ):
            raise ValueError("封存预约边界不符")
        previous = end
    tail = edges(folder / rows[-1][0])["video"]
    if abs(tail.last + tail.duration - (previous - origin)) > 5:
        raise ValueError("封存预约终点与尾片包时间不符")
    return {
        "end_ms": previous,
        "video_csv_sha256": hashlib.sha256(raw).hexdigest(),
        "input": evidence.metadata(),
    }


def _prepare(
    folder: Path, run: RecordingRun, ticket: Ticket, lock: int
) -> tuple["Capture", tuple[Video, ...], dict[str, object], str]:
    from .input_recovery import recover_input
    from .reconcile import verify_prefix
    from .supervisor import _prepare_manifest, verify_closed_videos
    from .tail import verify_tail

    info = run.process_info
    deferred = info["deferred_archive"]
    proof = InputEvidence.from_metadata(info["input_capture"])
    if not valid_reservation(info, deferred):
        raise ValueError("异步封存预约证据不符")
    original = deferred.get("kind") == INPUT_KIND
    if not original and deferred != deferred_boundary(folder, info["start_ms"], proof):
        raise ValueError("异步封存预约或录像清单发生变化")
    verify_prefix(folder.parent, run)
    tail = verify_tail(folder.parent, run)
    index = RollingIndex(folder, ticket, info["start_ms"])
    index.closed_videos = list(tail.videos)
    if info.get("audio_batches"):
        rolling = json.loads((folder / info["manifest"]).read_bytes())
        index.pieces = [tuple(row) for row in rolling["segments"]]
        index.digests = rolling["spool_sha256"]
    index.pending = [tuple(row) for row in info.get("hls_tail", [])]
    session = Session(
        ticket.session_id,
        run.started_at,
        run_no=ticket.run_no,
        recorder="STARTING",
        last_end_ms=info.get("previous_end_ms"),
        gap_reason=info.get("gap_reason"),
        gap_precision=info.get("gap_precision"),
    )

    def recover() -> tuple["Capture", tuple[Video, ...], dict[str, object]]:
        return recover_input(
            folder,
            ticket,
            session,
            info["start_ms"],
            index,
            proof,
            live_rolling_policy(folder.parent),
            (lock,),
        )

    if original:
        result, videos, manifest = recover()
        # 出错派生的 CSV 无完整性保证，只能重放原件，绝不能回退为可播前缀。
        minimum = max(
            deferred["published_end_ms"],
            info["start_ms"] + (info.get("input_elapsed_ms") or 0),
        )
        if not videos or videos[-1].end_ms < minimum - 1000:
            raise ValueError("原件重放缺少已接收的尾段")
    else:
        try:
            result, videos, manifest = _prepare_manifest(
                folder, ticket, session, info["start_ms"], index, continuous=True
            )
            verified, csv_digest = verify_closed_videos(folder, info["start_ms"])
            if verified != videos or csv_digest != deferred["video_csv_sha256"]:
                raise ValueError("异步封存独立核验后媒体证据不一致")
            manifest["input_capture"] = proof.metadata()
        except (ValueError, ArithmeticError, OSError, subprocess.SubprocessError) as exc:
            logger.warning(
                "封存核验异常 run=%s stage=DEFERRED type=%s", ticket.run_id, type(exc).__name__
            )
            result, videos, manifest = recover()
    if not videos or (not original and videos[-1].end_ms != deferred["end_ms"]):
        raise ValueError("异步封存实际终点与预约边界不符")
    expected = hashlib.sha256(json.dumps(manifest, separators=(",", ":")).encode()).hexdigest()
    path = folder / "manifest.json"
    if path.exists():
        if sealed_digest(path) != expected:
            raise ValueError("异步封存最终清单冲突")
        digest = expected
    else:
        digest = publish_manifest(path, manifest)
    return result, videos, manifest, digest


async def finalize_deferred(database: Database, root: Path, run_id: UUID) -> None:
    from .supervisor import Capture

    async with database.session() as db:
        snapshot = await db.get(RecordingRun, run_id)
        if (
            not snapshot
            or snapshot.state != "STOPPED"
            or not snapshot.ended_at
            or not snapshot.process_info.get("deferred_archive")
            or await recording_is_retired(db, run_id)
        ):
            return
        if not valid_reservation(snapshot.process_info, snapshot.process_info["deferred_archive"]):
            raise ValueError("旧运行封存预约已失效")
        live = await db.get(LiveSession, snapshot.session_id)
        if not live:
            raise LeaseConflict("缺少异步封存场次")
        ticket = Ticket(live.creator_id, live.id, run_id, snapshot.run_no, snapshot.fence, True)
        if snapshot.process_info["deferred_archive"].get("kind") == INPUT_KIND and await db.scalar(
            select(RecordingRun.id)
            .where(
                RecordingRun.session_id == live.id,
                RecordingRun.run_no > snapshot.run_no,
                RecordingRun.process_info["continued_from"].astext == str(run_id),
                RecordingRun.ended_at.is_(None),
            )
            .limit(1)
        ):
            # 活跃后继仍持有内存中的旧起点。此时反复重放既不能调整缺口，还会挤占采集。
            return
    folder = root / run_id.hex
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("异步封存目录不可用")
    # 原采集锁已经释放，旧运行有独立的工作锁；重放子进程继承此锁。
    lock = os.open(folder / ".archive.lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        result: Capture
        videos: tuple[Video, ...]
        with media_directory(folder):
            job = asyncio.create_task(asyncio.to_thread(_prepare, folder, snapshot, ticket, lock))
            try:
                result, videos, manifest, digest = await asyncio.shield(job)
            finally:
                await asyncio.gather(job, return_exceptions=True)
        async with database.session() as db, db.begin():
            live = await db.get(LiveSession, ticket.session_id, with_for_update=True)
            if await recording_is_retired(db, run_id):
                raise LeaseConflict("核验期间已删除录制，不能登记封存结果")
            current = await db.get(RecordingRun, run_id, with_for_update=True)
            if (
                not live
                or live.creator_id != ticket.creator_id
                or not current
                or current.state != snapshot.state
                or current.fence != snapshot.fence
                or current.session_id != snapshot.session_id
                or current.run_no != snapshot.run_no
                or current.ended_at != snapshot.ended_at
                or current.process_info != snapshot.process_info
            ):
                raise LeaseConflict("异步封存期间运行证据发生变化")
            correction = await reconcile_boundary(db, current, videos[-1].end_ms)
            if await db.scalar(
                select(MediaSegment.id)
                .where(MediaSegment.run_id == run_id, MediaSegment.track == "video")
                .limit(1)
            ):
                raise LeaseConflict("异步封存录像已登记")
            now = await db.scalar(select(func.clock_timestamp()))
            assert now is not None
            gaps = [asdict(gap) for gap in result.gaps]
            await register_capture(db, ticket, videos, gaps, now)
            info = dict(current.process_info)
            reservation = info.pop("deferred_archive")
            if reservation.get("kind") == INPUT_KIND:
                info["input_reservation"] = reservation
            if await db.scalar(
                select(RecordingRun.id)
                .where(
                    RecordingRun.session_id == ticket.session_id,
                    RecordingRun.run_no > ticket.run_no,
                )
                .limit(1)
            ):
                info["stable_at_handoff"] = stable_run(current)
            info.pop("sealed_videos", None)
            info.update(
                {
                    "manifest": "manifest.json",
                    **spool_inventory(manifest),
                    "manifest_sha256": digest,
                    "audio_batches": (len(result.spools) + 4) // 5,
                    "last_end_ms": videos[-1].end_ms,
                    "gaps": gaps,
                    "media_validation_state": "PARTIAL"
                    if manifest.get("spool_validation")
                    else None,
                    **(
                        {
                            "media_gap_validation": manifest["media_gap_validation"],
                            "media_gaps": manifest.get("media_gaps", []),
                            "audio_joins": manifest.get("audio_joins", []),
                        }
                        if "media_gap_validation" in manifest
                        else {}
                    ),
                }
            )
            if "raw_recovery" in manifest:
                info["raw_recovery"] = manifest["raw_recovery"]
            current.process_info = info
            revision = await db.get(
                ResourceRevision, ("live_session", str(live.id)), with_for_update=True
            )
            if revision:
                revision.revision += 1
                revision.updated_at = now
            # 旧运行的封存事件不能把新运行已经进入的 RECORDING 投影覆盖为 STOPPED。
            await db.flush()
            latest_state = await db.scalar(
                select(RecordingRun.state)
                .where(RecordingRun.session_id == live.id)
                .order_by(RecordingRun.run_no.desc())
                .limit(1)
            )
            recorded_ms = await db.scalar(
                select(func.sum(MediaSegment.end_ms - MediaSegment.start_ms))
                .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
                .where(RecordingRun.session_id == live.id, MediaSegment.track == "video")
            )
            event = await DomainEventWriter().append(
                db,
                topic=EventTopic.LIVE_RECORDING_UPDATED,
                object_id=live.id,
                payload={
                    "session_id": live.id,
                    "recording_state": latest_state or current.state,
                    "session_state": live.state,
                    "recorded_ms": recorded_ms or 0,
                },
            )
            if live.state == "CLOSED":
                current.process_info = {
                    **info,
                    "deferred_after_end": {
                        "event_id": event.event_id,
                        "added_ms": sum(v.end_ms - v.start_ms for v in videos),
                    },
                }
            db.add(
                AuditLog(
                    actor="collector",
                    operation="recording.deferred_archive",
                    object_id=live.id,
                    changes={
                        "run": str(run_id),
                        "reservation": reservation,
                        "end_ms": videos[-1].end_ms,
                        **({"correction": correction} if correction else {}),
                        **(
                            {"after_end": current.process_info["deferred_after_end"]}
                            if live.state == "CLOSED"
                            else {}
                        ),
                    },
                )
            )
    finally:
        os.close(lock)


async def reconcile_deferred(
    database: Database,
    root: Path,
    *,
    after: UUID | None = None,
    retries: dict[UUID, tuple[int, float]] | None = None,
) -> UUID | None:
    async with database.session() as db:
        ids = list(
            await db.scalars(
                select(RecordingRun.id)
                .where(
                    RecordingRun.state == "STOPPED",
                    RecordingRun.ended_at.is_not(None),
                    RecordingRun.process_info["deferred_archive"].astext.is_not(None),
                    ~recording_files_retired(),
                    *([RecordingRun.id > after] if after is not None else []),
                )
                .order_by(RecordingRun.id)
                .limit(8)
            )
        )
    for run_id in ids:
        if retries and retries.get(run_id, (0, 0))[1] > time.monotonic():
            continue
        try:
            await finalize_deferred(database, root, run_id)
        except (
            OSError,
            SQLAlchemyError,
            LeaseConflict,
            StoragePressure,
            ValueError,
            ArithmeticError,
            subprocess.SubprocessError,
        ) as exc:
            if retries is not None:
                count = retries.get(run_id, (0, 0))[0]
                delay = min(300, 15 * 2 ** min(count, 5))
                retries[run_id] = (count + 1, time.monotonic() + delay)
            logger.warning("旧运行待独立封存 run=%s type=%s", run_id, type(exc).__name__)
        else:
            if retries is not None:
                retries.pop(run_id, None)
    return ids[-1] if len(ids) == 8 else None


async def watch_deferred(database: Database, root: Path) -> None:
    from .flv_retry import retry_closed_flv
    from .timeout_tail import scan_timeout

    attempted: set[UUID] = set()
    flv_retries: dict[UUID, tuple[int, float]] = {}

    timeout_cursor = None
    next_scan = 0.0
    cursor = None
    retries: dict[UUID, tuple[int, float]] = {}
    while True:
        try:
            cursor = await reconcile_deferred(database, root, after=cursor, retries=retries)
            if time.monotonic() >= next_scan:
                next_scan = time.monotonic() + 15
                timeout_cursor = await scan_timeout(database, root, timeout_cursor)
                await retry_closed_flv(database, root, attempted, flv_retries)
        except (SQLAlchemyError, OSError, TimeoutError) as exc:
            logger.warning("旧运行封存扫描暂不可用 type=%s", type(exc).__name__)
        await asyncio.sleep(5)
