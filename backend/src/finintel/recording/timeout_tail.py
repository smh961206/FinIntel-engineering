"""仅为已关场、原件已关闭且最终核验超时的末次运行重新预约独立封存。"""

import asyncio
import logging
import subprocess
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select

from finintel.db.models import AuditLog, LiveSession, MediaSegment, RecordingLease, RecordingRun
from finintel.db.session import Database

from .deferred_archive import deferred_boundary
from .input_journal import InputEvidence, verify_input
from .lease import LeaseConflict
from .retirement import recording_files_retired, recording_is_retired
from .supervisor import claim_existing, original_lock_scope

logger = logging.getLogger(__name__)


def timed_out(run: RecordingRun) -> bool:
    info = run.process_info
    return (
        run.state == "INTERRUPTED"
        and run.ended_at is not None
        and info.get("continuous") is True
        and info.get("synthetic") is False
        and info.get("stop_error_stage") == "FINALIZE"
        and info.get("stop_error_type") == "TimeoutExpired"
        and bool(info.get("input_capture"))
        and not any(
            info.get(k)
            for k in (
                "manual_stop",
                "pending_final_sha256",
                "deferred_archive",
                "recovered_video_end_ms",
                "raw_recovery",
            )
        )
    )


def checked_boundary(folder: Path, run: RecordingRun) -> dict[str, object]:
    if folder.is_symlink() or not folder.is_dir():
        raise ValueError("封存目录不可用")
    proof = InputEvidence.from_metadata(run.process_info["input_capture"])
    verify_input(
        folder, run=str(run.id), session=str(run.session_id), fence=run.fence, evidence=proof
    )
    start = run.process_info["start_ms"]
    value = deferred_boundary(folder, start, proof)
    end = value["end_ms"]
    elapsed = run.process_info.get("input_elapsed_ms")
    prior = run.process_info.get("last_end_ms", start)
    if (
        type(end) is not int
        or type(elapsed) is not int
        or elapsed <= 0
        or abs(end - start - elapsed) > 1000
        or type(prior) is not int
        or end < prior
    ):
        raise ValueError("关闭原件与尾片边界不符")
    return value


async def reserve_timeout(database: Database, root: Path, session_id: UUID, run_id: UUID) -> None:
    async with database.session() as db:
        live = await db.get(LiveSession, session_id)
        snapshot = await db.get(RecordingRun, run_id)
        if (
            not live
            or live.state not in ("CLOSED", "FINALIZING", "INTERRUPTED")
            or not snapshot
            or snapshot.session_id != live.id
            or not timed_out(snapshot)
        ):
            raise LeaseConflict("非关场核验超时")
        if await recording_is_retired(db, run_id):
            raise LeaseConflict("已删除的录制不能重新预约封存")
        scope = original_lock_scope(live, snapshot)
    with claim_existing(root, scope, account_scope=live.account_id) as (_, lock_id):
        if lock_id != snapshot.process_info["lock_id"]:
            raise LeaseConflict("录制锁发生变化")
        value = await asyncio.to_thread(checked_boundary, root / run_id.hex, snapshot)
        async with database.session_factory.begin() as db:
            current = await db.get(LiveSession, session_id, with_for_update=True)
            # 文件核验期间允许删除。取得与删除操作相同的场次锁后重新读取标记。
            if await recording_is_retired(db, run_id):
                raise LeaseConflict("核验期间已删除录制，不能重新预约封存")
            lease = await db.scalar(
                select(RecordingLease)
                .where(RecordingLease.account_id == live.account_id)
                .with_for_update()
            )
            run = await db.get(RecordingRun, run_id, with_for_update=True)
            now = await db.scalar(select(func.clock_timestamp()))
            if (
                not current
                or current.account_id != live.account_id
                or current.state not in ("CLOSED", "FINALIZING", "INTERRUPTED")
                or not current.ended_at
                or not lease
                or not now
                or lease.owner_id != str(run_id)
                or lease.session_id != session_id
                or lease.fence != snapshot.fence
                or not run
                or run.session_id != session_id
                or run.fence != snapshot.fence
                or run.process_info != snapshot.process_info
                or run.ended_at != snapshot.ended_at
                or not timed_out(run)
                or await db.scalar(
                    select(RecordingRun.id)
                    .where(RecordingRun.session_id == session_id, RecordingRun.run_no > run.run_no)
                    .limit(1)
                )
                or await db.scalar(
                    select(MediaSegment.id)
                    .where(MediaSegment.run_id == run_id, MediaSegment.track == "video")
                    .limit(1)
                )
            ):
                raise LeaseConflict("运行、后继或封存证据发生变化")
            run.state = "STOPPED"
            run.process_info = {
                **run.process_info,
                "deferred_archive": value,
                "media_validation_state": "PENDING",
                "timeout_reserved_at": now.isoformat(),
            }
            db.add(
                AuditLog(
                    actor="collector",
                    operation="recording.timeout_reserve",
                    object_id=session_id,
                    changes={"run": str(run_id), "end_ms": value["end_ms"]},
                )
            )


async def scan_timeout(database: Database, root: Path, after: UUID | None) -> UUID | None:
    """检查已结束且原件可核验的封存超时运行，避开仍在录的后继。"""
    reserved = None
    async with database.session() as db:
        run = RecordingRun
        info = run.process_info
        rows = (
            await db.execute(
                select(run.session_id, run.id)
                .join(LiveSession, LiveSession.id == run.session_id)
                .join(RecordingLease, RecordingLease.account_id == LiveSession.account_id)
                .where(
                    LiveSession.state.in_(("CLOSED", "FINALIZING", "INTERRUPTED")),
                    RecordingLease.session_id == run.session_id,
                    RecordingLease.fence == run.fence,
                    run.state == "INTERRUPTED",
                    run.ended_at.is_not(None),
                    ~recording_files_retired(),
                    info["stop_error_stage"].astext == "FINALIZE",
                    info["stop_error_type"].astext == "TimeoutExpired",
                    *([run.id > after] if after else []),
                )
                .order_by(run.id)
                .limit(4)
            )
        ).all()
    for session_id, run_id in rows:
        reserved = run_id
        try:
            await reserve_timeout(database, root, session_id, run_id)
        except (
            LeaseConflict,
            ValueError,
            ArithmeticError,
            OSError,
            subprocess.SubprocessError,
        ) as exc:
            logger.warning("超时尾片暂不能预约 run=%s type=%s", run_id, type(exc).__name__)
    return reserved
