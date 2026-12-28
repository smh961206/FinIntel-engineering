"""ADR-082 关场后显式核验并补登记同场录像。不会启动取流或覆盖原片。"""

import asyncio
import csv
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from datetime import timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.live_sessions import notify_session
from finintel.db.models import (
    AuditLog,
    Creator,
    LiveSession,
    MediaBlob,
    PlatformAccount,
    RecordingGap,
    RecordingLease,
    RecordingRun,
)
from finintel.db.session import Database
from finintel.history import visible

from .access import media_directory
from .archive_check import check_clip
from .lease import LeaseConflict, Ticket, Video, _register_video
from .packet_edges import edges
from .playback import LIMIT, _status, _videos
from .reconcile import verify_prefix
from .retirement import recording_files_retired
from .rolling import sealed_digest, spool_bounds
from .supervisor import _sealed, claim_recorded_runs
from .tail import verify_tail


@dataclass(frozen=True)
class Evidence:
    name: str
    start: str
    end: str
    sha256: str


@dataclass(frozen=True)
class Plan:
    run: RecordingRun
    videos: tuple[Video, ...]
    count: int
    gaps: list[dict[str, Any]]
    csv_digest: str


def prepare(root: Path, run: RecordingRun, copies: list[Evidence]) -> Plan:
    """对照原始滚动清单、独立副本清单和双轨包。只接受 CSV 完整的连续前缀。"""
    info = run.process_info
    if (
        run.state != "INTERRUPTED"
        or not run.ended_at
        or info.get("synthetic") is not False
        or info.get("continuous") is not True
        or info.get("manual_stop")
        or not info.get("tail_unverified")
        or info.get("pending_final_sha256")
        or verify_prefix(root, run) != "INTERRUPTED"
    ):
        raise ValueError("运行不符合异常补登记条件")
    old = verify_tail(root, run)
    if not old.videos or old.videos[-1].end_ms != info.get("recovered_video_end_ms"):
        raise ValueError("缺少已登记的可信前缀")
    folder = root / run.id.hex
    csv_path = folder / "video.csv"
    digest = sealed_digest(csv_path)
    if csv_path.stat().st_size > 4 * 1024**2 or not csv_path.read_bytes().endswith(b"\n"):
        raise ValueError("原始 CSV 未关闭")
    rows = list(csv.reader(csv_path.read_text().splitlines()))
    if len(rows) != len(copies) or len(rows) < len(old.videos):
        raise ValueError("副本与原片数量不同")
    origin = info["start_ms"]
    videos = list(old.videos)
    gaps = []
    for i, (row, saved) in enumerate(zip(rows, copies, strict=True)):
        name = f"video-{i:06d}.mkv"
        path = folder / name
        if (
            row != [name, saved.start, saved.end]
            or name != saved.name
            or sealed_digest(path) != saved.sha256
            or path.stat().st_size > LIMIT
        ):
            raise ValueError("副本摘要、片序或时间不符")
        start = origin + round(Decimal(saved.start) * 1000)
        end = origin + round(Decimal(saved.end) * 1000)
        if i < len(old.videos):
            v = videos[i]
            if v.digest != saved.sha256 or v.end_ms != end or abs(v.start_ms - start) > 5:
                raise ValueError("已登记片段发生变化")
            continue
        prior = videos[-1]
        left, right = spool_bounds(
            saved.start,
            saved.end,
            origin,
            prior.end_ms,
            allow_gap=True,
            adjacent=(folder / prior.name, path),
        )
        # 补登记保留旧进程所记录的所有正向间隔，包括 1 毫秒的间隔。
        left = max(start, left)
        track = edges(path)["video"]
        if (
            abs(track.first + origin - start) > 1
            or abs(track.last + track.duration + origin - end) > 5
        ):
            raise ValueError("录像包与 CSV 不匹配")
        if left > prior.end_ms:
            gaps.append(
                dict(start_ms=prior.end_ms, end_ms=left, reason="MEDIA_GAP", precision="PTS")
            )
        videos.append(Video(name, saved.sha256, path.stat().st_size, left, right))
    if len(videos) > len(old.videos):
        # 仅接纳同时落在已关闭 TS 范围内的原片，永远不采用未列入 CSV 的尾文件。
        if (folder / "spool.csv").is_symlink():
            raise ValueError("音视频清单路径异常")
        parts = _sealed(folder, "spool", "ts", origin, allow_gap=True)
        if videos[-1].end_ms > parts[-1].end_ms or info.get("video_backfill"):
            raise ValueError("录像超出可核验范围或已补登记")
        for item in videos[len(old.videos) :]:
            check_clip(
                root,
                MediaBlob(
                    relative_path=f"{run.id.hex}/{item.name}",
                    sha256=item.digest,
                    size_bytes=item.size,
                ),
                item.start_ms - origin,
            )
    return Plan(run, tuple(videos), len(old.videos), gaps, digest)


async def _snapshot(
    db: AsyncSession, sid: UUID, selected: set[UUID], *, lock: bool
) -> tuple[LiveSession, list[RecordingRun]]:
    query = (
        select(LiveSession)
        .join(PlatformAccount, LiveSession.account_id == PlatformAccount.id)
        .where(
            LiveSession.id == sid,
            visible("live", LiveSession.id),
            PlatformAccount.platform == "bilibili",
        )
    )
    live = await db.scalar(query.with_for_update(of=LiveSession) if lock else query)
    if not live or live.state != "CLOSED" or live.platform_state != "OFFLINE" or not live.ended_at:
        raise LeaseConflict("只允许核验已下播的可见场次")
    # 仅补登记点名的运行，其余代次仍用于检查先后顺序与断流缺口。
    if await db.scalar(
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == sid,
            RecordingRun.id.in_(selected),
            recording_files_retired(),
        )
        .limit(1)
    ):
        raise LeaseConflict("已删除的录制不能补登记")
    now = await db.scalar(select(func.clock_timestamp()))
    lease = await db.scalar(
        select(RecordingLease).where(RecordingLease.account_id == live.account_id).with_for_update()
    )
    if (
        not now
        or not lease
        or lease.expires_at > now
        or lease.session_id != sid
        or now - live.ended_at >= timedelta(days=7)
    ):
        raise LeaseConflict("租约或保留期不允许补登记")
    q = select(RecordingRun).where(RecordingRun.session_id == sid).order_by(RecordingRun.run_no)
    runs = list(await db.scalars(q.with_for_update() if lock else q))
    if (
        not runs
        or lease.fence != runs[-1].fence
        or lease.owner_id != str(runs[-1].id)
        or any(
            not r.ended_at
            or r.ended_at > live.ended_at
            or r.ended_at < now - timedelta(days=7)
            or r.process_info.get("synthetic") is not False
            for r in runs
        )
    ):
        raise LeaseConflict("录制代次、时间或状态不符")
    return live, runs


async def _commit(
    database: Database, sid: UUID, creator: UUID, runs: list[RecordingRun], plans: list[Plan]
) -> int:
    async with database.session_factory.begin() as db:
        await db.get(Creator, creator, with_for_update=True)
        live, current = await _snapshot(db, sid, {plan.run.id for plan in plans}, lock=True)
        if (
            live.creator_id != creator
            or len(current) != len(runs)
            or any(
                (a.id, a.state, a.fence, a.run_no, a.ended_at, a.process_info)
                != (b.id, b.state, b.fence, b.run_no, b.ended_at, b.process_info)
                for a, b in zip(current, runs, strict=True)
            )
        ):
            raise LeaseConflict("核验期间录制信息变更")
        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        rows = (await db.execute(_videos(sid).with_for_update())).all()
        gaps = list(
            await db.scalars(
                select(RecordingGap).where(RecordingGap.session_id == sid).with_for_update()
            )
        )
        changes = []
        for plan in plans:
            pos = next(i for i, r in enumerate(current) if r.id == plan.run.id)
            r = current[pos]
            info = dict(r.process_info)
            registered = sorted(
                (x for x in rows if x[0].run_id == r.id), key=lambda x: x[0].sequence_no
            )
            if len(registered) != plan.count:
                raise LeaseConflict("已登记片数变化")
            for i, (seg, art, blob, owner, content) in enumerate(registered):
                v = plan.videos[i]
                if (
                    _status(seg, art, blob, owner, content, now) != 200
                    or seg.sequence_no != i
                    or (seg.start_ms, seg.end_ms, blob.sha256, blob.size_bytes, blob.relative_path)
                    != (v.start_ms, v.end_ms, v.digest, v.size, f"{r.id.hex}/{v.name}")
                ):
                    raise LeaseConflict("已登记录像与核验前缀冲突")
            new = plan.videos[plan.count :]
            if not new:
                continue
            old = plan.videos[plan.count - 1].end_ms
            end = new[-1].end_ms
            if any(x[0].start_ms < end and x[0].end_ms > old for x in rows):
                raise LeaseConflict("补登记重叠已有录像")
            hits = [g for g in gaps if g.start_ms < end and (g.end_ms is None or g.end_ms > old)]
            change: dict[str, Any] = dict(
                run=str(r.id),
                original_end_ms=old,
                end_ms=end,
                added=len(new),
                csv_sha256=plan.csv_digest,
            )
            # 无媒体的末次取流预检保留原失败证据，不把它当作已登记的断流右端。
            later = current[pos + 1 :]
            skipped: list[UUID] = []
            while later and later[0].state == "FAILED":
                failed, later = later[0], later[1:]
                skipped.append(failed.id)
                prior = failed.process_info
                if (
                    failed.fence <= r.fence
                    or prior.get("stop_reason") != "PRECHECK"
                    or prior.get("continued_from") != str(r.id)
                    or prior.get("previous_end_ms") != old
                    or prior.get("media_started")
                    or any(
                        key in prior for key in ("manifest", "pid", "audio_batches", "last_end_ms")
                    )
                    or any(x[0].run_id == failed.id for x in rows)
                ):
                    raise LeaseConflict("后续失败运行并非无媒体预检")
            if later:
                nxt = later[0]
                meta = dict(nxt.process_info)
                start = meta.get("start_ms")
                # 人工复核只匹配正好一次无媒体预检，保留 CAPTURE_PAUSE 的原始原因。
                cause = "DISCONNECT"
                if meta.get("retry_precheck_run") or meta.get("gap_reason") == "CAPTURE_PAUSE":
                    if (
                        len(skipped) != 1
                        or meta.get("retry_precheck_run") != str(skipped[0])
                        or meta.get("gap_reason") != "CAPTURE_PAUSE"
                        or meta.get("gap_precision") != "WALL_CLOCK_ESTIMATE"
                        or nxt.run_no != r.run_no + 2
                        or nxt.fence <= current[pos + 1].fence
                    ):
                        raise LeaseConflict("人工续录复核依据不符")
                    cause = "CAPTURE_PAUSE"
                if (
                    nxt.fence <= r.fence
                    or meta.get("continued_from") != str(r.id)
                    or meta.get("previous_end_ms") != old
                    or type(start) is not int
                    or end >= start
                    or len(hits) != 1
                    or hits[0].start_ms != old
                    or hits[0].end_ms != start
                    or hits[0].reason != cause
                    or hits[0].precision != "WALL_CLOCK_ESTIMATE"
                ):
                    raise LeaseConflict("后继代次或断流区间不匹配")
                original = dict(
                    start_ms=old, end_ms=start, reason=cause, precision="WALL_CLOCK_ESTIMATE"
                )
                if meta.get("gaps", []).count(original) != 1:
                    raise LeaseConflict("后继运行缺口记录不一致")
                hits[0].start_ms = end
                change.update(gap=str(hits[0].id), original_gap=original)
                nxt.process_info = {
                    **meta,
                    "previous_end_ms": end,
                    "gaps": [{**g, "start_ms": end} if g == original else g for g in meta["gaps"]],
                }
            elif hits:
                raise LeaseConflict("补登记与其他缺口冲突")
            ticket = Ticket(creator, sid, r.id, r.run_no, r.fence, True)
            await _register_video(db, ticket, plan.videos, now, registered=plan.count)
            for gap in plan.gaps:
                db.add(RecordingGap(session_id=sid, **gap))
            r.process_info = {
                **info,
                "recovered_video_end_ms": end,
                "gaps": [*info["gaps"], *plan.gaps],
                "video_backfill": {**change, "videos": [asdict(v) for v in new]},
            }
            changes.append(change)
        if changes:
            db.add(
                AuditLog(
                    actor="operator",
                    operation="recording.video_backfill",
                    object_id=sid,
                    changes={"runs": changes},
                )
            )
            await db.flush()
            await notify_session(db, live, now, control=True)
        return sum(int(c["added"]) for c in changes)


async def backfill(
    database: Database,
    root: Path,
    sid: UUID,
    copies: dict[UUID, list[Evidence]],
    *,
    apply: bool = False,
) -> int:
    async with database.session_factory.begin() as db:
        live, runs = await _snapshot(db, sid, set(copies), lock=False)
    selected = [r for r in runs if r.id in copies]
    if any(r.id not in copies and r.process_info.get("video_backfill") for r in runs):
        raise LeaseConflict("已有补登记，请核对原始范围")
    if not selected or len(selected) != len(copies):
        raise LeaseConflict("补登记运行不属于指定场次")
    with ExitStack() as locks:
        for run in selected:
            locks.enter_context(media_directory(root / run.id.hex))
        plans = [await asyncio.to_thread(prepare, root, r, copies[r.id]) for r in selected]
        if any(p.run.process_info.get("video_backfill") for p in plans) and any(
            len(p.videos) > p.count for p in plans
        ):
            raise LeaseConflict("已有补登记，禁止追加新范围")
        if not apply:
            return sum(len(p.videos) - p.count for p in plans)
        with claim_recorded_runs(root, live, [p.run for p in plans]):
            for p in plans:
                folder = root / p.run.id.hex
                if (
                    folder.is_symlink()
                    or await asyncio.to_thread(sealed_digest, folder / "video.csv") != p.csv_digest
                ):
                    raise LeaseConflict("复核期间清单或原锁变化")
                for v in p.videos:
                    if await asyncio.to_thread(sealed_digest, folder / v.name) != v.digest:
                        raise LeaseConflict("复核期间原片变化")
            return await _commit(database, sid, live.creator_id, runs, plans)
