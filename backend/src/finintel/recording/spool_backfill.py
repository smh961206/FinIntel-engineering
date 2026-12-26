"""停止跟踪后的明确复核：只附加完整、已关闭且逐包核验的 TS。"""

import argparse
import asyncio
import shutil
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.collection.live_sessions import notify_session
from finintel.db.models import (
    AuditLog,
    Creator,
    LiveSession,
    RecordingGap,
    RecordingLease,
    RecordingRun,
)
from finintel.db.session import Database
from finintel.history import visible

from .lease import TS_VIDEO, LeaseConflict, Ticket, Video, _register_video
from .playback import _status, _videos
from .reconcile import verify_prefix
from .retirement import session_has_retired_recording
from .rolling import sealed_digest
from .spool_recovery import _remux, closed_spool_inputs, verified_short_spool
from .supervisor import claim_recorded_runs
from .tail import verify_tail


@dataclass(frozen=True)
class SpoolPlan:
    run: RecordingRun
    old: tuple[Video, ...]
    added: Video | None
    source_sha256: str

    @property
    def end_ms(self) -> int:
        return self.added.end_ms if self.added else self.old[-1].end_ms


def prepare(root: Path, run: RecordingRun, *, apply: bool) -> SpoolPlan:
    info = run.process_info
    origin = info.get("start_ms")
    if (
        run.state != "INTERRUPTED"
        or not run.ended_at
        or info.get("synthetic") is not False
        or info.get("continuous") is not True
        or info.get("manual_stop")
        or info.get("recoverable_failure") != "SpoolTimelineError"
        or info.get("pending_final_sha256")
        or info.get("video_backfill")
        or type(origin) is not int
        or origin < 0
    ):
        raise ValueError("不适用已停止跟踪的异常 TS 恢复")
    folder = root / run.id.hex
    verify_prefix(root, run)
    old = verify_tail(root, run).videos
    if old and (not info.get("ts_recovery") or old[0].name != TS_VIDEO):
        raise ValueError("已有录像并非已验证 TS 首段")
    pieces, digest = verified_short_spool(folder, origin)
    if old and old[-1].end_ms == pieces[-1].end_ms:
        return SpoolPlan(run, old, None, digest)
    if info.get("video_tail_recovery") or len(old) > 1:
        raise ValueError("既有恢复范围不得再次扩张")
    suffix = tuple(p for p in pieces if not old or p.start_ms >= old[-1].end_ms)
    if not suffix or (old and suffix[0].start_ms != old[-1].end_ms):
        raise ValueError("派生尾段没有衔接既有首段")
    target = f"recovered-tail-{len(old):06d}.mkv" if old else TS_VIDEO
    if apply:
        added = _remux(folder, suffix, origin, target_name=target)
    else:
        # 与正式媒体使用相同文件系统容量门禁，隔离目录退出时自动清理。
        with TemporaryDirectory(dir=root) as tmp:
            copy = Path(tmp)
            copied = []
            for piece in suffix:
                path = copy / piece.path.name
                # 复核只依赖文件内容；宿主共享卷可能禁止扩展属性读取。
                shutil.copyfile(piece.path, path)
                copied.append(type(piece)(path, piece.start_ms, piece.end_ms))
            added = _remux(copy, tuple(copied), origin, target_name=target)
    if closed_spool_inputs(folder)[1] != digest:
        raise ValueError("复核期间原始 TS 发生变化")
    return SpoolPlan(run, old, added, digest)


async def _snapshot(
    db: AsyncSession, sid: UUID, *, lock: bool = False
) -> tuple[LiveSession, list[RecordingRun]]:
    query = select(LiveSession).where(LiveSession.id == sid, visible("live", LiveSession.id))
    live = await db.scalar(query.with_for_update() if lock else query)
    if not live or live.state != "INTERRUPTED" or not live.ended_at:
        raise LeaseConflict("仅允许已停止跟踪的可见场次")
    # 重算缺口必须使用完整的相邻运行，不能跨过已删除的录制拼接。
    if await session_has_retired_recording(db, sid):
        raise LeaseConflict("本场含已删除的录制，不能按整场恢复原始分片")
    now = await db.scalar(select(func.clock_timestamp()))
    lease = await db.scalar(
        select(RecordingLease).where(RecordingLease.account_id == live.account_id)
    )
    if not now or now - live.ended_at >= timedelta(days=7) or (lease and lease.expires_at > now):
        raise LeaseConflict("存在有效租约或超出保留期")
    if await db.scalar(
        select(LiveSession.id)
        .where(
            LiveSession.account_id == live.account_id,
            LiveSession.state.in_(("ACTIVE", "SUSPECT_END", "FINALIZING")),
        )
        .limit(1)
    ):
        raise LeaseConflict("平台账号另有活动直播")
    runs = list(
        await db.scalars(
            select(RecordingRun).where(RecordingRun.session_id == sid).order_by(RecordingRun.run_no)
        )
    )
    if not runs or any(not r.ended_at or r.ended_at > live.ended_at for r in runs):
        raise LeaseConflict("运行仍在活动或时间无效")
    return live, runs


async def recover_stopped_spool(
    database: Database, root: Path, sid: UUID, *, apply: bool = False
) -> list[SpoolPlan]:
    async with database.session_factory.begin() as db:
        live, runs = await _snapshot(db, sid)
    creator = live.creator_id
    with claim_recorded_runs(root, live, runs):
        plans = [await asyncio.to_thread(prepare, root, r, apply=apply) for r in runs]
        if not apply or not any(p.added for p in plans):
            return plans
        for plan in plans:
            if (
                plan.added
                and (await asyncio.to_thread(closed_spool_inputs, root / plan.run.id.hex))[1]
                != plan.source_sha256
            ):
                raise LeaseConflict("恢复提交前原始证据变化")
            if (
                plan.added
                and await asyncio.to_thread(sealed_digest, root / plan.run.id.hex / plan.added.name)
                != plan.added.digest
            ):
                raise LeaseConflict("恢复提交前派生证据变化")
        async with database.session_factory.begin() as db:
            await db.get(Creator, creator, with_for_update=True)
            current, fresh = await _snapshot(db, sid, lock=True)
            if current.creator_id != creator or [
                (r.id, r.state, r.ended_at, r.process_info) for r in fresh
            ] != [(r.id, r.state, r.ended_at, r.process_info) for r in runs]:
                raise LeaseConflict("复核期间场次运行变化")
            now = await db.scalar(select(func.clock_timestamp()))
            assert now is not None
            registered = (await db.execute(_videos(sid).with_for_update())).all()
            gaps = list(
                await db.scalars(
                    select(RecordingGap).where(RecordingGap.session_id == sid).with_for_update()
                )
            )
            changes = []
            for i, (plan, run) in enumerate(zip(plans, fresh, strict=True)):
                info = dict(run.process_info)
                gap_change = None
                existing = sorted(
                    (x for x in registered if x[0].run_id == run.id), key=lambda x: x[0].sequence_no
                )
                if len(existing) != len(plan.old):
                    raise LeaseConflict("已登记片数变化")
                for index, ((seg, art, blob, owner, content), video) in enumerate(
                    zip(existing, plan.old, strict=True)
                ):
                    if (
                        _status(seg, art, blob, owner, content, now) != 200
                        or seg.sequence_no != index
                        or (
                            seg.start_ms,
                            seg.end_ms,
                            blob.sha256,
                            blob.size_bytes,
                        )
                        != (
                            video.start_ms,
                            video.end_ms,
                            video.digest,
                            video.size,
                        )
                    ):
                        raise LeaseConflict("已登记片段与原始证据不符")
                if i:
                    previous = plans[i - 1]
                    old_end = previous.old[-1].end_ms if previous.old else None
                    start = info.get("start_ms")
                    if (
                        info.get("continued_from") != str(previous.run.id)
                        or info.get("previous_end_ms") != old_end
                        or type(start) is not int
                        or previous.end_ms >= start
                        or info.get("gap_reason") != "DISCONNECT"
                        or info.get("gap_precision") != "WALL_CLOCK_ESTIMATE"
                    ):
                        raise LeaseConflict("原续录关系或缺口范围不匹配")
                    hits = [
                        g
                        for g in gaps
                        if g.start_ms == old_end
                        and g.end_ms == start
                        and g.reason == "DISCONNECT"
                        and g.precision == "WALL_CLOCK_ESTIMATE"
                    ]
                    original = dict(
                        start_ms=old_end,
                        end_ms=start,
                        reason="DISCONNECT",
                        precision="WALL_CLOCK_ESTIMATE",
                    )
                    new_gap = {**original, "start_ms": previous.end_ms}
                    recorded_gaps = info.get("gaps", [])
                    if plan.old:
                        if len(hits) != 1 or recorded_gaps.count(original) != 1:
                            raise LeaseConflict("已登记断流证据不一致")
                        hits[0].start_ms = previous.end_ms
                        info["gaps"] = [new_gap if g == original else g for g in recorded_gaps]
                    else:
                        if hits or recorded_gaps:
                            raise LeaseConflict("未登记运行存在冲突缺口")
                        db.add(RecordingGap(session_id=sid, **new_gap))
                        info["gaps"] = [new_gap]
                    info["previous_end_ms"] = previous.end_ms
                    gap_change = {"previous": original, "recovered": new_gap}
                if plan.added:
                    video = plan.added
                    ticket = Ticket(creator, sid, run.id, run.run_no, run.fence, True)
                    await _register_video(
                        db,
                        ticket,
                        (*plan.old, video),
                        now,
                        registered=len(plan.old),
                        from_spool=not plan.old,
                    )
                    change: dict[str, Any] = {
                        "run": str(run.id),
                        "original_end_ms": plan.old[-1].end_ms if plan.old else None,
                        "end_ms": video.end_ms,
                        "added": 1,
                        "source_sha256": plan.source_sha256,
                    }
                    if plan.old:
                        info["video_tail_recovery"] = {
                            **change,
                            "after_live_end": False,
                            "videos": [asdict(video)],
                        }
                    else:
                        info["ts_recovery"] = {
                            "sha256": plan.source_sha256,
                            "video": asdict(video),
                            "historical": True,
                        }
                    info["recovered_video_end_ms"] = video.end_ms
                    info["recovered_videos"] = len(plan.old) + 1
                    if gap_change:
                        change["gap"] = gap_change
                    changes.append(change)
                run.process_info = info
            db.add(
                AuditLog(
                    actor="operator",
                    operation="recording.spool_backfill",
                    object_id=sid,
                    changes={"runs": changes},
                )
            )
            await db.flush()
            await notify_session(db, current, now, control=True)
        return plans


async def main(sid: UUID, *, apply: bool) -> None:
    from finintel.app_runtime import _database
    from finintel.config.loader import load_effective_settings
    from finintel.config.models import Role
    from finintel.secret_store.runtime import normalize_runtime_secrets

    settings = normalize_runtime_secrets(load_effective_settings(role=Role.COLLECTOR))
    database = _database(settings)
    try:
        plans = await recover_stopped_spool(
            database, settings.deployment.media_dir, sid, apply=apply
        )
        for plan in plans:
            if plan.added:
                print(plan.run.run_no, plan.added.start_ms, plan.added.end_ms, plan.added.digest)
        print("已补登" if apply else "可核验补登", sum(p.added is not None for p in plans), "片")
    finally:
        await database.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=UUID)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    try:
        asyncio.run(main(args.session, apply=args.apply))
    except (ValueError, LeaseConflict) as exc:
        print("TS 补登记失败", type(exc).__name__, str(exc))
        raise SystemExit(1) from None
    except Exception as exc:
        print("TS 补登记失败", type(exc).__name__)
        raise SystemExit(1) from None
