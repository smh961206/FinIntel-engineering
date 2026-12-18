"""合成流异常退出对账。仅确认数据库已登记摘要的前缀和最终清单。"""

import asyncio
import hashlib
import json
import logging
from pathlib import Path
from uuid import UUID

from sqlalchemy import func, select

from finintel.db.models import LiveSession, RecordingLease, RecordingRun
from finintel.db.session import Database

from .lease import LeaseConflict, Ticket, register_capture
from .rolling import sealed_digest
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
    if type(batches) is not int or batches <= 0 or run.state != "RECORDING":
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
    previous = info["start_ms"]
    for i, (piece, digest) in enumerate(zip(records, data["spool_sha256"], strict=True)):
        name, start, end, size = piece
        if (
            name != f"spool-{i:06d}.ts"
            or type(start) is not int
            or type(end) is not int
            or start < 0
            or start != previous
            or end <= start
        ):
            raise ValueError("封存片偏移不符")
        if sealed_digest(folder / name) != digest or (folder / name).stat().st_size != size:
            raise ValueError("封存片摘要或长度不符")
        previous = end
    if previous != info["last_end_ms"]:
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
        except (LeaseConflict, OSError, ValueError, TypeError, KeyError) as exc:
            logger.warning("录制待对账 run=%s error=%s", run.id, type(exc).__name__)
    return page[-1][0].id if len(page) == limit else None
