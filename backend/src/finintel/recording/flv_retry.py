"""关场后空闲补做独立 MKV 核验。只读选择候选，登记沿用原运行锁及代次复查。"""

import asyncio
import logging
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from finintel.db.models import LiveSession, MediaSegment, RecordingLease, RecordingRun
from finintel.db.session import Database
from finintel.history import visible

from .lease import LeaseConflict, RecordingLockBusy
from .reclaim_status import recording_protected
from .retirement import recording_files_retired

logger = logging.getLogger(__name__)


class RecoveryEvidenceChanged(LeaseConflict):
    """核验期间运行证据已有更新。废弃本次结果，重新读取候选。"""


class RecordingBusy(LeaseConflict):
    """有在途采集，等待下一次空闲。"""


async def require_idle(database: Database) -> None:
    async with database.session() as db:
        if await recording_protected(db):
            raise RecordingBusy("有受保护录制，暂停关场恢复")


def idle_probe(database: Database) -> Callable[[], None]:
    """在事件循环中创建，交给媒体线程按片复查。每次使用新事务。"""
    loop = asyncio.get_running_loop()

    def check() -> None:
        asyncio.run_coroutine_threadsafe(require_idle(database), loop).result()

    return check


def eligible(live: LiveSession, run: RecordingRun) -> bool:
    info = run.process_info
    return bool(
        live.id == run.session_id
        and live.state == "CLOSED"
        and live.ended_at
        and live.platform_state == "OFFLINE"
        and run.state == "INTERRUPTED"
        and run.ended_at
        and info.get("continuous") is True
        and info.get("synthetic") is False
        and info.get("auto_identity")
        and info.get("input_protocol") == "FLV"
        and info.get("stop_error_stage") == "FINALIZE"
        and info.get("stop_error_type") == "FlvContinuityError"
        and info.get("input_capture")
        and not any(
            info.get(k)
            for k in (
                "manual_stop",
                "deferred_archive",
                "pending_final_sha256",
                "recovered_video_end_ms",
                "independent_video_recovery",
                "raw_recovery",
                "video_tail_recovery",
                "ts_recovery",
                "video_backfill",
            )
        )
    )


async def retry_closed_flv(
    database: Database,
    root: Path,
    attempted: set[UUID],
    retries: dict[UUID, tuple[int, float]] | None = None,
) -> None:
    """每轮最多一场。仅取最近 24 小时关场，确定性失败不循环解码。"""
    from .reconcile import recover_real_prefix

    info = RecordingRun.process_info
    async with database.session() as db:
        rows = (
            await db.execute(
                select(LiveSession, RecordingRun)
                .join(RecordingRun, RecordingRun.session_id == LiveSession.id)
                .join(RecordingLease, RecordingLease.account_id == LiveSession.account_id)
                .where(
                    LiveSession.state == "CLOSED",
                    LiveSession.ended_at >= datetime.now(UTC) - timedelta(days=1),
                    RecordingRun.state == "INTERRUPTED",
                    info["stop_error_stage"].astext == "FINALIZE",
                    info["stop_error_type"].astext == "FlvContinuityError",
                    info["recovered_video_end_ms"].astext.is_(None),
                    RecordingLease.session_id == LiveSession.id,
                    RecordingLease.fence == RecordingRun.fence,
                    ~recording_files_retired(),
                    visible("live", LiveSession.id),
                    ~select(MediaSegment.id)
                    .where(MediaSegment.run_id == RecordingRun.id, MediaSegment.track == "video")
                    .exists(),
                )
                .order_by(LiveSession.ended_at.desc())
                .limit(16)
            )
        ).all()
    active = {r.id for _, r in rows}
    attempted.intersection_update(active)
    if retries is not None:
        for old in retries.keys() - active:
            del retries[old]
    for live, run in rows:
        if run.id in attempted or not eligible(live, run):
            continue
        count, due = retries.get(run.id, (0, 0.0)) if retries is not None else (0, 0.0)
        if time.monotonic() < due:
            continue
        try:
            await recover_real_prefix(database, root, live.id, run.id, idle_retry=True)
        except RecordingLockBusy:
            # 录制子进程还未放锁。尚未解码，不消耗恢复机会，也不挡住其他账号。
            continue
        except RecordingBusy:
            return
        except (
            LeaseConflict,
            ValueError,
            ArithmeticError,
            KeyError,
            TypeError,
            OSError,
            subprocess.SubprocessError,
        ) as exc:
            if (
                retries is not None
                and count < 2
                and isinstance(
                    exc,
                    (
                        RecoveryEvidenceChanged,
                        TimeoutError,
                        subprocess.TimeoutExpired,
                        BlockingIOError,
                    ),
                )
            ):
                delay = (60, 300)[count]
                retries[run.id] = count + 1, time.monotonic() + delay
                logger.warning(
                    "关场核验延后 run=%s type=%s delay=%s", run.id, type(exc).__name__, delay
                )
                return
            logger.warning("关场独立录像待复核 run=%s type=%s", run.id, type(exc).__name__)
        if retries is not None:
            retries.pop(run.id, None)
        attempted.add(run.id)
        return
