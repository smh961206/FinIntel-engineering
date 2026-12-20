"""在场次锁内核对原件预约和后继运行，仅允许调整同一条墙钟估算间隔。"""

from typing import Any

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import MediaSegment, RecordingGap, RecordingRun

from .lease import LeaseConflict


def _gap(left: int, right: int) -> dict[str, Any]:
    return {
        "start_ms": left,
        "end_ms": right,
        "reason": "DISCONNECT",
        "precision": "WALL_CLOCK_ESTIMATE",
    }


def corrected_successor(
    prior: RecordingRun, later: RecordingRun, end: int, hits: list[RecordingGap]
) -> dict[str, Any]:
    """不改动采集中运行的会话快照。封存后只修正上一运行的结束边界。"""
    old = prior.process_info["deferred_archive"]["end_ms"]
    meta = later.process_info
    start = meta.get("start_ms")
    if (
        prior.session_id != later.session_id
        or later.run_no <= prior.run_no
        or later.fence <= prior.fence
        or not later.ended_at
        or later.state not in ("STOPPED", "INTERRUPTED")
        or type(start) is not int
        or start < max(old, end)
        or meta.get("continued_from") != str(prior.id)
        or meta.get("previous_end_ms") != old
        or meta.get("gap_reason") != "DISCONNECT"
        or meta.get("gap_precision") != "WALL_CLOCK_ESTIMATE"
    ):
        raise LeaseConflict("原件预约与后继运行不匹配")
    adjusted = {**meta, "previous_end_ms": end, "previous_input_reserved_ms": old}
    if meta.get("deferred_archive"):
        # 这个后继尚未发布最终片段，其核验快照会重新校对 previous_end_ms。
        if hits or meta.get("gaps"):
            raise LeaseConflict("待封存后继已有冲突缺口")
        return adjusted
    gaps = meta.get("gaps")
    original = _gap(old, start)
    if (
        not isinstance(gaps, list)
        or gaps.count(original) != int(old < start)
        or len(hits) != int(old < start)
        or (
            hits
            and (
                hits[0].session_id != prior.session_id
                or any(getattr(hits[0], key) != val for key, val in original.items())
            )
        )
    ):
        raise LeaseConflict("后继的估算缺口与预约边界不匹配")
    adjusted["gaps"] = ([_gap(end, start)] if end < start else []) + [
        gap for gap in gaps if gap != original
    ]
    return adjusted


async def reconcile_boundary(
    db: AsyncSession, current: RecordingRun, end: int
) -> dict[str, Any] | None:
    """调用方已锁住场次与旧运行。后继活跃、其他媒体或缺口冲突均保留预约。"""
    old = current.process_info["deferred_archive"]["end_ms"]
    sid = current.session_id
    # 含当前运行的未登记前缀和将修正的整个间隔。不能覆盖其他运行的录像。
    if await db.scalar(
        select(MediaSegment.id)
        .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
        .where(
            RecordingRun.session_id == sid,
            MediaSegment.track == "video",
            MediaSegment.end_ms > current.process_info["start_ms"],
            MediaSegment.start_ms < max(old, end),
        )
        .limit(1)
    ):
        raise LeaseConflict("旧运行封存与已登记媒体重叠")
    following = await db.scalars(
        select(RecordingRun)
        .where(RecordingRun.session_id == sid, RecordingRun.run_no > current.run_no)
        .order_by(RecordingRun.run_no)
    )
    fence = current.fence
    for later in following:
        meta = later.process_info
        if later.fence <= fence or meta.get("continued_from") != str(current.id):
            raise LeaseConflict("旧运行与后继代次不符")
        fence = later.fence
        if later.state == "FAILED":
            if (
                not later.ended_at
                or meta.get("stop_reason") != "PRECHECK"
                or meta.get("previous_end_ms") != old
                or any(
                    key in meta
                    for key in ("media_started", "input_capture", "pid", "manifest", "last_end_ms")
                )
            ):
                raise LeaseConflict("后继失败运行并非空预检")
            continue
        start = meta.get("start_ms")
        if type(start) is not int or start < end or meta.get("previous_end_ms") != old:
            raise LeaseConflict("异步封存与后继运行重叠或预约不符")
        if old == end:
            return None
        if not later.ended_at:
            raise LeaseConflict("后继仍在采集中，暂缓修正预约")
        locked = await db.get(RecordingRun, later.id, populate_existing=True, with_for_update=True)
        if not locked:
            raise LeaseConflict("后继已删除")
        hits = list(
            await db.scalars(
                select(RecordingGap)
                .where(
                    RecordingGap.session_id == sid,
                    RecordingGap.start_ms < start,
                    or_(RecordingGap.end_ms.is_(None), RecordingGap.end_ms > min(old, end)),
                )
                .with_for_update()
            )
        )
        locked.process_info = corrected_successor(current, locked, end, hits)
        if not locked.process_info.get("deferred_archive"):
            if hits:
                if end == start:
                    await db.delete(hits[0])
                else:
                    hits[0].start_ms = end
            elif end < start:
                db.add(RecordingGap(session_id=sid, **_gap(end, start)))
        return {"successor": str(later.id), "reserved_ms": old, "actual_ms": end}
    return None
