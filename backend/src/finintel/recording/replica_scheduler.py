"""新关场的深度核验与两阶段续接。未获独立发布授权时不创建任务。"""

import asyncio
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.exc import DBAPIError

from finintel.db.models import LiveSession, RecordingRun, Setting
from finintel.db.pagination import page_snapshot
from finintel.db.session import Database

from . import replica_policy
from .closeout_patrol import Check, candidates, choose
from .flv_retry import RecordingBusy
from .lease import LeaseConflict
from .reclaim import _Verified, advance, completed_records, prepare_native
from .reclaim_status import PLAN_PREFIX, recording_protected
from .replica_policy import Release
from .replica_probe import probe

logger = logging.getLogger(__name__)


async def _finished(database: Database, root: Path, sid: UUID, release: Release) -> None:
    async with database.session() as db:
        await page_snapshot(db)
        live = await db.get_one(LiveSession, sid)
        release.require(live.ended_at, write=False)
        runs = list(
            await db.scalars(
                select(RecordingRun)
                .where(RecordingRun.session_id == sid)
                .order_by(RecordingRun.run_no)
            )
        )
        records = await completed_records(db, live, runs)
        if not records:
            raise ValueError("缺少核销记录")
    for run in runs:
        record, blobs = records[run.id]
        await probe(database, root, release.workspace, run, blobs, record, "completed")


async def _process(database: Database, root: Path, sid: UUID, release: Release, steps: int) -> str:
    async with database.session() as db:
        await page_snapshot(db)
        live = await db.get_one(LiveSession, sid)
        release.require(live.ended_at, write=release.reclaim)
        plan = await db.scalar(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))
    if plan is None:
        total = await prepare_native(database, root, sid, phase="ts", release=release)
        if not release.reclaim:
            logger.info("独立还原已核验 session=%s ts_bytes=%s 未生成计划", sid, total)
            return "VERIFIED"
        return "TS_PLANNED"
    if plan["status"] == "DONE":
        await _finished(database, root, sid, release)
        return "DONE"
    if not release.reclaim:
        return "BLOCKED"
    if plan["status"] == "TS_DONE":
        await prepare_native(database, root, sid, phase="input", release=release)
        return "INPUT_PLANNED"
    batch: dict[Path, _Verified] = {}
    for _ in range(steps):
        if await advance(database, root, sid, _batch=batch, release=release):
            if plan["phase"] == "ts":
                return "TS_DONE"
            await _finished(database, root, sid, release)
            return "DONE"
    return "ADVANCED"


async def cycle(
    database: Database, root: Path, checked: dict[UUID, Check], *, steps: int = 128
) -> tuple[UUID | None, str]:
    """轮换场次。大场分批让行，完成后重启仍能复验，失败不放宽准入。"""
    release = replica_policy.APPROVED
    if release is None:
        return None, "DISABLED"
    if not 1 <= steps <= 256:
        raise ValueError("回收批量越界")
    now = datetime.now(UTC)
    async with database.session() as db:
        await page_snapshot(db)
        if await recording_protected(db):
            return None, "BUSY"
        ids = await candidates(db, release.since, now)
    sid = choose(ids, checked, now)
    if sid is None:
        return None, "IDLE"
    try:
        state = await _process(database, root, sid, release, steps)
    except (RecordingBusy, InterruptedError):
        return sid, "BUSY"
    except DBAPIError as exc:
        # 逐件 NOWAIT 碰到业务行锁时让出本场。连接、权限等未知故障由外层统一暂停。
        if getattr(exc.orig, "sqlstate", None) != "55P03":
            raise
        state = "BLOCKED"
        logger.info("关场副本保留 session=%s 业务占用", sid)
    except (ValueError, LookupError, OSError, TypeError, AttributeError, LeaseConflict) as exc:
        logger.warning("关场副本保留 session=%s error=%s", sid, type(exc).__name__)
        state = "BLOCKED"
    # 完成后的只读复核不重复消耗媒体带宽。重启后以数据库和原始凭据为准。
    due = datetime.now(UTC)
    if state in ("DONE", "VERIFIED"):
        due = datetime.max.replace(tzinfo=UTC)
    elif state == "BLOCKED":
        due += timedelta(minutes=15)
    checked[sid] = Check(due, state)
    return sid, state


async def watch(database: Database, root: Path) -> None:
    checked: dict[UUID, Check] = {}
    while replica_policy.APPROVED is not None:
        try:
            sid, state = await cycle(database, root, checked)
            if sid and state not in ("ADVANCED", "BUSY"):
                logger.info("关场副本复核 session=%s state=%s", sid, state)
        except Exception as exc:
            logger.warning("副本核验暂停 error=%s", type(exc).__name__)
            state = "BUSY"
        await asyncio.sleep(30 if state in ("IDLE", "BUSY", "BLOCKED") else 1)
