"""已正式关场录像的显式缺口核验。仅补登记审计证据，保留原件和原清单。"""

import argparse
import asyncio
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.app_runtime import RuntimeContext
from finintel.config.models import Role
from finintel.db.models import (
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingGap,
    RecordingRun,
    ResourceRevision,
)
from finintel.db.session import Database

from .access import media_directory
from .flv_retry import RecordingBusy, idle_probe, require_idle
from .lease import Video
from .media_discontinuity import MEDIA_DISCONTINUITY, scan_media_gaps
from .reclaim_status import recording_protected
from .retirement import session_has_retired_recording
from .rolling import sealed_digest
from .tail import _final


@dataclass(frozen=True)
class Plan:
    run: RecordingRun
    videos: tuple[Video, ...]
    gaps: list[dict[str, Any]]
    audio_joins: list[list[int]]


async def _closed(db: AsyncSession, sid: UUID, *, lock: bool = False) -> None:
    live = await db.get(LiveSession, sid, with_for_update=lock)
    if not live or live.state != "CLOSED" or not live.ended_at or live.platform_state != "OFFLINE":
        raise ValueError("仅核验已正式关闭的直播")
    if await session_has_retired_recording(db, sid):
        raise ValueError("本场含已删除的录制，无法核验整场缺口")
    if await recording_protected(db):
        raise RecordingBusy("录制受保护，暂缓缺口核验")


async def _videos(db: AsyncSession, run_id: UUID) -> tuple[Video, ...]:
    rows = await db.execute(
        select(MediaSegment, MediaBlob)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(MediaSegment.run_id == run_id, MediaSegment.track == "video")
        .order_by(MediaSegment.sequence_no)
    )
    videos = []
    for segment, blob in rows:
        prefix = run_id.hex + "/"
        if blob.state != "ready" or not blob.relative_path.startswith(prefix):
            raise ValueError("录像原件不可核验")
        name = blob.relative_path.removeprefix(prefix)
        if Path(name).name != name:
            raise ValueError("录像路径无效")
        videos.append(Video(name, blob.sha256, blob.size_bytes, segment.start_ms, segment.end_ms))
    return tuple(videos)


def _prepare(
    root: Path, run: RecordingRun, videos: tuple[Video, ...], check_idle: Callable[[], None]
) -> Plan:
    check_idle()
    with media_directory(root / run.id.hex):
        return _prepare_locked(root, run, videos, check_idle)


def _prepare_locked(
    root: Path, run: RecordingRun, videos: tuple[Video, ...], check_idle: Callable[[], None]
) -> Plan:
    info = run.process_info
    folder = root / run.id.hex
    if run.state != "STOPPED" or not run.ended_at or info.get("manifest") != "manifest.json":
        raise ValueError("仅核验正式封存运行")
    identity = RecordingRun(
        id=run.id,
        session_id=run.session_id,
        fence=run.fence,
        process_info={
            "start_ms": info["start_ms"],
            "raw_recovery": info.get("raw_recovery"),
            "input_capture": info.get("input_capture"),
        },
    )
    verified, _, _ = _final(folder, identity, info["manifest_sha256"], check_idle=check_idle)
    if not videos or videos != verified:
        raise ValueError("已登记录像与最终清单不一致")
    for video in videos:
        check_idle()
        path = folder / video.name
        if path.stat().st_size != video.size or sealed_digest(path) != video.digest:
            raise ValueError("录像原件摘要不符")
    joins: list[list[int]] = []
    evidence = scan_media_gaps(
        folder, videos, info["start_ms"], audio_joins=joins, check_idle=check_idle
    )
    return Plan(run, videos, [asdict(gap) for gap in evidence], joins)


async def audit_media_gaps(
    database: Database, root: Path, sid: UUID, *, apply: bool = False
) -> list[dict[str, Any]]:
    async with database.session() as db:
        await _closed(db, sid)
        runs = (
            await db.scalars(
                select(RecordingRun)
                .where(RecordingRun.session_id == sid)
                .order_by(RecordingRun.run_no)
            )
        ).all()
        from .reclaim import completed_records

        live = await db.get_one(LiveSession, sid)
        restored = await completed_records(db, live, runs)
        snapshots = [(run, await _videos(db, run.id)) for run in runs]
    check_idle = idle_probe(database)
    if restored:
        from .archive_check import check_run

        if apply:
            raise ValueError("已完成副本核销，保留原始缺口证据，仅允许复验")
        for recorded, videos in snapshots:
            record, blobs = restored[recorded.id]
            await asyncio.to_thread(
                check_run,
                root,
                recorded,
                list(zip(videos, blobs, strict=True)),
                check_idle=check_idle,
                restored_from=record,
            )
        await require_idle(database)
        return [
            {
                "run": str(run.id),
                "gaps": run.process_info["media_gaps"],
                "audio_joins": run.process_info.get("audio_joins", []),
            }
            for run, _ in snapshots
        ]
    plans = [
        await asyncio.to_thread(_prepare, root, run, videos, check_idle)
        for run, videos in snapshots
        if videos
    ]
    await require_idle(database)
    if not plans or any(run.ended_at is None for run, _ in snapshots):
        raise ValueError("缺少完整关闭的录像运行")
    evidence = [
        {"run": str(plan.run.id), "gaps": plan.gaps, "audio_joins": plan.audio_joins}
        for plan in plans
    ]
    if not apply:
        return evidence

    async with database.session() as db, db.begin():
        await _closed(db, sid, lock=True)
        changed = []
        for plan in plans:
            run = await db.get(RecordingRun, plan.run.id, with_for_update=True)
            if (
                not run
                or run.process_info != plan.run.process_info
                or run.state != plan.run.state
                or await _videos(db, plan.run.id) != plan.videos
            ):
                raise ValueError("核验期间录像依据已变化")
            info = dict(run.process_info)
            if info.get("media_gap_validation") == "VERIFIED":
                if info.get("media_gaps") != plan.gaps:
                    raise ValueError("已核验缺口与当前包证据不一致")
                if info.get("audio_joins", []) == plan.audio_joins:
                    continue
                if "audio_joins" in info:
                    raise ValueError("已核验音频片界与当前包证据不一致")
                # 旧场仅补充新证据，不改此前的缺口、分片和封存清单。
                info["audio_joins"] = plan.audio_joins
                run.process_info = info
                changed.append(
                    {
                        "run": str(run.id),
                        "audio_joins": plan.audio_joins,
                        "manifest_sha256": info["manifest_sha256"],
                    }
                )
                continue
            for gap in plan.gaps:
                existing = await db.scalar(
                    select(RecordingGap.id).where(
                        RecordingGap.session_id == sid,
                        RecordingGap.reason == MEDIA_DISCONTINUITY,
                        RecordingGap.start_ms == gap["start_ms"],
                        RecordingGap.end_ms == gap["end_ms"],
                    )
                )
                if not existing:
                    db.add(RecordingGap(session_id=sid, **gap))
            info["media_gap_validation"] = "VERIFIED"
            info["media_gaps"] = plan.gaps
            info["audio_joins"] = plan.audio_joins
            info["gaps"] = [
                g for g in info.get("gaps", []) if g["reason"] != MEDIA_DISCONTINUITY
            ] + plan.gaps
            run.process_info = info
            changed.append(
                {
                    "run": str(run.id),
                    "gaps": plan.gaps,
                    "audio_joins": plan.audio_joins,
                    "manifest_sha256": info["manifest_sha256"],
                }
            )
        if changed:
            db.add(
                AuditLog(
                    actor="collector",
                    operation="recording.media_gap_audit",
                    object_id=sid,
                    changes={"runs": changed},
                )
            )
            revision = await db.get(
                ResourceRevision, ("live_session", str(sid)), with_for_update=True
            )
            if revision:
                revision.revision += 1
                now = await db.scalar(select(func.clock_timestamp()))
                assert now is not None
                revision.updated_at = now
    return evidence


async def main(sid: UUID, apply: bool) -> None:
    context = await RuntimeContext.build(Role.API)
    try:
        evidence = await audit_media_gaps(
            context.database, context.settings.deployment.media_dir, sid, apply=apply
        )
        print(json.dumps(evidence, ensure_ascii=False))
    finally:
        await context.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("session", type=UUID)
    parser.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    asyncio.run(main(args.session, args.apply))
