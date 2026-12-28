"""M1-05 隔离回收执行器。只允许合成运行，未接入生产调度或删除接口。"""

import asyncio
import hashlib
import itertools
import json
import os
import re
from dataclasses import asdict
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingRun,
    Setting,
    Task,
)
from finintel.db.pagination import page_snapshot
from finintel.db.session import Database
from finintel.live_media_cleanup import recording_media_delete_blocker

from .access import media_directory
from .archive_check import check_run
from .cleanup_preview import LiveCleanupPreview, inventory
from .diagnostics import _folder
from .envelope_store import _validate, restore
from .equivalence import Comparison, compare_replicas, verify_native_replicas
from .input_journal import InputEvidence, verify_input
from .reclaim_status import ENVELOPE_PREFIX, PLAN_PREFIX, protections, recording_protected
from .replicas import (
    MAX_BOUNDARY_MS,
    Kind,
    Replica,
    _archive,
    _fingerprint,
    _identity,
    prove_replicas,
)
from .retirement import LIVE_DELETE_PREFIX
from .supervisor import claim_recorded_runs


async def _snapshot(
    db: AsyncSession, sid: UUID, *, preview_only: bool = False
) -> tuple[LiveSession, list[RecordingRun], dict[UUID, list[MediaBlob]]]:
    def guarded[*Ts](query: Select[*Ts]) -> Select[*Ts]:
        return query.with_for_update(nowait=True) if not preview_only else query

    live = await db.get(
        LiveSession, sid, with_for_update={"nowait": True} if not preview_only else None
    )
    if not live or live.state != "CLOSED" or not live.ended_at or live.platform_state != "OFFLINE":
        raise ValueError("未确认关场")
    if await recording_protected(db):
        raise ValueError("有直播、录制或租约受保护")
    runs = list(
        await db.scalars(
            guarded(
                select(RecordingRun)
                .where(RecordingRun.session_id == sid)
                .order_by(RecordingRun.run_no)
            )
        )
    )
    if not runs or any(
        r.process_info.get("synthetic") is not True
        or r.state != "STOPPED"
        or r.process_info.get("manifest") != "manifest.json"
        or any(
            r.process_info.get(k)
            for k in (
                "pending_final_sha256",
                "tail_unverified",
                "audio_unverified_batches",
                "raw_recovery",
                "ts_recovery",
                "video_backfill",
                "stop_error_stage",
                "reclaimed_manifest_sha256",
            )
        )
        for r in runs
    ):
        raise ValueError("仅允许无恢复依赖的完整合成样本")
    if await db.scalar(select(Setting.id).where(Setting.key == LIVE_DELETE_PREFIX + str(sid))):
        raise ValueError("存在整场删除计划")
    tasks = (
        await db.execute(
            guarded(select(Task.kind, Task.state).where(Task.content_id == live.content_id))
        )
    ).all()
    if not tasks or any(state != "SUCCESS" for _, state in tasks):
        raise ValueError("仍有任务未成功")
    rows = (
        await db.execute(
            guarded(
                select(MediaSegment, MediaArtifact, MediaBlob)
                .join(MediaArtifact, MediaSegment.artifact_id == MediaArtifact.id)
                .join(MediaBlob, MediaArtifact.blob_id == MediaBlob.id)
                .where(MediaSegment.run_id.in_([r.id for r in runs]))
                .order_by(MediaSegment.run_id, MediaSegment.sequence_no)
            )
        )
    ).all()
    videos: dict[UUID, list[MediaBlob]] = {r.id: [] for r in runs}
    coverage: dict[UUID, list[tuple[int, int]]] = {r.id: [] for r in runs}
    for segment, artifact, blob in rows:
        if (
            artifact.content_id != live.content_id
            or artifact.released_at
            or artifact.pinned
            or blob.state != "ready"
            or blob.deleted_at
        ):
            raise ValueError("文件归属、状态或锁定不允许回收")
        if segment.track == "video":
            if (
                blob.relative_path
                != f"{segment.run_id.hex}/video-{len(videos[segment.run_id]):06d}.mkv"
                or blob.mime_type != "video/x-matroska"
            ):
                raise ValueError("录像跨场引用或登记顺序不一致")
            videos[segment.run_id].append(blob)
            coverage[segment.run_id].append((segment.start_ms, segment.end_ms))
    for r in runs:
        bounds = coverage[r.id]
        if (
            not bounds
            or bounds[0][0] != r.process_info["start_ms"]
            or bounds[-1][1] != r.process_info["last_end_ms"]
            or any(
                not 0 <= b[0] - a[1] <= (MAX_BOUNDARY_MS if preview_only else 0)
                for a, b in itertools.pairwise(bounds)
            )
        ):
            raise ValueError("登记时间覆盖不符")
    if blocker := await recording_media_delete_blocker(db, live):
        raise ValueError(blocker)
    checks = protections(sid)
    for label, blocked in zip(
        checks, (await db.execute(select(*checks.values()))).one(), strict=True
    ):
        if blocked is not False:
            raise ValueError(label)
    return live, runs, videos


def _compare(
    root: Path, run: RecordingRun, blobs: list[MediaBlob], include_input: bool
) -> Comparison:
    folder = root / run.id.hex
    with _folder(folder):
        _, videos = _archive(folder, run)
        for v, b in zip(videos, blobs, strict=True):
            if v.digest != b.sha256 or v.size != b.size_bytes:
                raise ValueError("登记摘要不符")
        check_run(root, run, list(zip(videos, blobs, strict=True)))
        return compare_replicas(folder, run, include_input=include_input)


def _prove(
    root: Path, run: RecordingRun, blobs: list[MediaBlob], include_input: bool
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    folder = root / run.id.hex
    with _folder(folder):
        comparison = _compare(root, run, blobs, include_input)
        if not comparison.ts_equal or (include_input and not comparison.input_equal):
            raise ValueError("音视频包或时间轴不一致，保留副本")
        return [
            {"run": str(run.id), **asdict(file)}
            for file in prove_replicas(folder, run, include_input=include_input)
        ], asdict(comparison)


def _signature(
    live: LiveSession, runs: list[RecordingRun], videos: dict[UUID, list[MediaBlob]]
) -> dict[str, Any]:
    return {
        "session": str(live.id),
        "account": str(live.account_id),
        "content": str(live.content_id),
        "runs": [
            {
                "id": str(run.id),
                "fence": run.fence,
                "snapshot": hashlib.sha256(
                    json.dumps(run.process_info, sort_keys=True).encode()
                ).hexdigest(),
                "videos": [[str(blob.id), blob.sha256, blob.size_bytes] for blob in videos[run.id]],
            }
            for run in runs
        ],
    }


def _audit(db: AsyncSession, sid: UUID, action: str, details: dict[str, Any]) -> None:
    db.add(
        AuditLog(
            actor="offline", operation="recording.reclaim." + action, object_id=sid, changes=details
        )
    )


async def preview_isolated(database: Database, root: Path, sid: UUID) -> LiveCleanupPreview:
    """仅临时库合成样本。与真实预览共用 DTO，额外验证音视频和逐字节重建。"""
    async with database.session() as db:
        await page_snapshot(db)
        live, runs, blobs = await _snapshot(db, sid, preview_only=True)
        signature = _signature(live, runs, blobs)
    preview, notes = await inventory(database, root, sid)
    if preview.blocks or not preview.groups:
        preview.blocks.extend(notes)
        return preview
    preview.blocks.extend(notes)
    for run in runs:
        groups = [g for g in preview.groups if g.run_no == run.run_no and g.kind != "MKV"]
        include = any(g.kind != "TS" for g in groups)
        comparison = await asyncio.to_thread(_compare, root, run, blobs[run.id], include)
        ts_exact = False
        for group in groups:
            is_ts = group.kind == "TS"
            equal = comparison.ts_equal if is_ts else comparison.input_equal
            group.equivalence = "MATCH" if equal else "MISMATCH"
            if is_ts or ts_exact:
                try:
                    await asyncio.to_thread(
                        prove_replicas, root / run.id.hex, run, include_input=not is_ts
                    )
                    group.reconstruction = "EXACT"
                    if is_ts:
                        ts_exact = True
                except ValueError:
                    group.reconstruction = "FAILED"
        if any(g.equivalence != "MATCH" or g.reconstruction != "EXACT" for g in groups):
            preview.blocks.append(f"第 {run.run_no} 次运行未通过音视频等价或逐字节重建核验")
    async with database.session() as db:
        await page_snapshot(db)
        if signature != _signature(*await _snapshot(db, sid, preview_only=True)):
            raise ValueError("预览期间录制证据变化")
        if await db.scalar(select(Setting.id).where(Setting.key == PLAN_PREFIX + str(sid))):
            raise ValueError("预览期间已生成回收计划")
    if not preview.blocks:
        preview.releasable_bytes = sum(g.size_bytes for g in preview.groups if g.kind != "MKV")
    return preview


async def prepare(database: Database, root: Path, sid: UUID, *, include_input: bool = False) -> int:
    """冻结归属、依赖和原件身份。重建、完整解码和读回校验不占数据库事务。"""
    async with database.session() as db, db.begin():
        live, runs, blobs = await _snapshot(db, sid)
        signature = _signature(live, runs, blobs)
    if any(r.process_info.get("continuous") for r in runs):
        raise ValueError("连续录制须分阶段独立核验")
    records = []
    comparisons = {}
    with _folder(root), claim_recorded_runs(root, live, runs):
        for run in runs:
            files, evidence = await asyncio.to_thread(
                _prove, root, run, blobs[run.id], include_input
            )
            records.extend(files)
            comparisons[str(run.id)] = evidence
        records.sort(key=lambda r: r["kind"] != "ts")
        total = sum(int(r["size"]) for r in records)
        async with database.session() as db, db.begin():
            if signature != _signature(*await _snapshot(db, sid)):
                raise ValueError("核验期间场次变化")
            db.add(
                Setting(
                    key=PLAN_PREFIX + str(sid),
                    value={
                        "signature": signature,
                        "packet_proofs_v1": comparisons,
                        "files": records,
                        "status": "PLANNED",
                        "next": 0,
                        "released_bytes": 0,
                    },
                )
            )
            _audit(db, sid, "plan", {"bytes": total, "files": len(records)})
    return total


async def _credential(db: AsyncSession, rid: UUID) -> dict[str, Any]:
    record = await db.scalar(
        select(Setting.value)
        .where(Setting.key == ENVELOPE_PREFIX + str(rid))
        .with_for_update(nowait=True)
    )
    if not record or record.get("state") != "READY":
        raise ValueError("缺少已核验封装凭据")
    return record


def _native_files(
    root: Path, run: RecordingRun, blobs: list[MediaBlob], record: dict[str, Any], phase: Kind
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    folder = root / run.id.hex
    with media_directory(folder), TemporaryDirectory() as temp:
        manifest, videos = _archive(folder, run, require_contiguous=True)
        proof = InputEvidence.from_metadata(run.process_info["input_capture"])
        verify_input(
            folder, run=str(run.id), session=str(run.session_id), fence=run.fence, evidence=proof
        )
        for video, blob in zip(videos, blobs, strict=True):
            if (blob.sha256, blob.size_bytes) != (video.digest, video.size):
                raise ValueError("录像登记不符")
        check_run(root, run, list(zip(videos, blobs, strict=True)))
        pieces = manifest["segments"][len(videos) :]
        comparison: dict[str, Any] = {}
        if phase == "ts":
            result = verify_native_replicas(folder, run)
            if (
                not result.ts_equal
                or not result.input_equal
                or result.replay.exact_ts != len(pieces)
            ):
                raise ValueError("原生逐轨或重建验证失败")
            comparison = asdict(result)
            items = [(name, left, right) for name, left, right, _ in pieces]
        else:
            if any(
                os.path.lexists(folder / name) or os.path.lexists(folder / (".reclaim-" + name))
                for name, *_ in pieces
            ):
                raise ValueError("TS 尚未核销完成")
            items = [(p.name, videos[0].start_ms, videos[-1].end_ms) for p in proof.paths(folder)]
        # 两个阶段都要从 MKV 和持久封装重新还原，不能沿用前一次的临时文件。
        restored = Path(temp).resolve()
        restore(folder, run, record, restored)
        files = []
        for name, left, right in items:
            digest, dev, inode, modified, size = _fingerprint(folder, name)
            if digest != _fingerprint(restored, name)[0]:
                raise ValueError("独立重建与原件不符")
            file = Replica(name, phase, digest, size, left, right, dev, inode, modified)
            files.append({"run": str(run.id), **asdict(file)})
        if not files:
            raise ValueError("无可核对的副本")
        return files, comparison


async def prepare_native(database: Database, root: Path, sid: UUID, *, phase: Kind) -> int:
    """隔离演练仅限一场一次合成运行。TS 完成后须单独申请第二阶段。"""
    key = PLAN_PREFIX + str(sid)
    async with database.session_factory.begin() as db:
        live, runs, blobs = await _snapshot(db, sid)
        if (
            len(runs) != 1
            or runs[0].process_info.get("continuous") is not True
            or phase not in ("ts", "input")
        ):
            raise ValueError("仅支持单次连续合成运行")
        run = runs[0]
        signature = _signature(live, runs, blobs)
        record = await _credential(db, run.id)
        prior = await db.scalar(select(Setting.value).where(Setting.key == key))
        if phase == "ts":
            if prior is not None or "reclaimed_envelope" in run.process_info:
                raise ValueError("不可重复创建 TS 计划")
        elif (
            not prior
            or prior.get("status") != "TS_DONE"
            or prior.get("signature") != signature
            or prior.get("envelope") != record
            or run.process_info.get("reclaimed_envelope") != record
        ):
            raise ValueError("须先核销 TS 并复验封装")
    with claim_recorded_runs(root, live, runs):
        files, comparison = await asyncio.to_thread(
            _native_files, root, run, blobs[run.id], record, phase
        )
        total = sum(int(f["size"]) for f in files)
        async with database.session_factory.begin() as db:
            saved = await db.scalar(
                select(Setting).where(Setting.key == key).with_for_update(nowait=True)
            )
            if (
                (saved.value if saved else None) != prior
                or _signature(*await _snapshot(db, sid)) != signature
                or await _credential(db, run.id) != record
            ):
                raise ValueError("复核期间证据变化")
            plan = {
                "signature": signature,
                "envelope": record,
                "phase": phase,
                "status": "PLANNED",
                "next": 0,
                "packet_proofs_v1": prior["packet_proofs_v1"]
                if prior
                else {str(run.id): comparison},
                "released_bytes": prior["released_bytes"] if prior else 0,
                "files": files,
            }
            if saved:
                saved.value = plan
            else:
                db.add(Setting(key=key, value=plan))
            _audit(db, sid, "plan", {"bytes": total, "phase": phase, "files": len(files)})
    return total


def _file(entry: dict[str, Any], runs: list[RecordingRun]) -> tuple[RecordingRun, Replica]:
    run = next(r for r in runs if str(r.id) == entry["run"])
    file = Replica(**{k: v for k, v in entry.items() if k != "run"})
    allowed = {
        "ts": r"spool-[0-9]{6}\.ts",
        "input": r"capture-input(?:\.(?:flv|mp4|ts)|-[0-9]{6}\.part)",
    }
    if not re.fullmatch(allowed[file.kind], file.name):
        raise ValueError("非副本名称")
    return run, file


def _move(folder: Path, file: Replica, remove: bool) -> None:
    # 先在原目录内隔离，再按已提交的阶段清除。中断后只能补偿已冻结的同一文件。
    stage = ".reclaim-" + file.name
    with media_directory(folder, exclusive=True) as directory:
        identity = (file.device, file.inode, file.modified, file.size)
        names = os.listdir(directory)
        if file.name in names:
            if remove or stage in names or _identity(directory, file.name) != identity:
                raise ValueError("原文件身份发生变化")
            os.rename(file.name, stage, src_dir_fd=directory, dst_dir_fd=directory)
        elif stage not in names and not remove:
            raise ValueError("计划中的原文件丢失")
        if not remove or stage in names:
            if _identity(directory, stage) != identity:
                raise ValueError("隔离文件身份发生变化")
            if remove:
                os.unlink(stage, dir_fd=directory)
        os.fsync(directory)


async def advance(database: Database, root: Path, sid: UUID) -> bool:
    """每轮至多移动或清除一个文件。重复调用已完成的计划不再计费或计量。"""
    key = PLAN_PREFIX + str(sid)
    async with database.session() as db, db.begin():
        saved = await db.scalar(select(Setting).where(Setting.key == key))
        if not saved:
            raise ValueError("没有已核验的清理计划")
        plan = saved.value
        if plan["status"] in ("DONE", "TS_DONE"):
            return True
        if plan["status"] not in ("PLANNED", "STAGED"):
            raise ValueError("未知回收阶段，保留原件")
        live, runs, _ = await _snapshot(db, sid)
    entry = plan["files"][plan["next"]]
    run, file = _file(entry, runs)
    proof = plan.get("packet_proofs_v1", {}).get(str(run.id), {})
    if proof.get("ts_equal") is not True or (
        file.kind == "input" and proof.get("input_equal") is not True
    ):
        raise ValueError("缺少音视频等价证明，保留副本")
    folder = root / run.id.hex
    native = run.process_info.get("continuous") is True
    if native and (
        plan.get("phase") != file.kind
        or not plan.get("envelope")
        or (file.kind == "input" and run.process_info.get("reclaimed_envelope") != plan["envelope"])
    ):
        raise ValueError("缺少分阶段独立证明")
    remove = plan["status"] == "STAGED"
    stage = folder / (".reclaim-" + file.name)
    with _folder(root), claim_recorded_runs(root, live, runs):
        # 重启或替换后再次验证所有正式录像和清单，文件检查完成后再锁行。
        with media_directory(folder):
            await asyncio.to_thread(_archive, folder, run)
            if native:
                await asyncio.to_thread(_validate, folder, run, plan["envelope"])
        if not remove or stage.exists():
            name = stage.name if stage.exists() else file.name
            fingerprint = await asyncio.to_thread(_fingerprint, folder, name)
            if fingerprint != (file.digest, file.device, file.inode, file.modified, file.size):
                raise ValueError("副本身份或摘要发生变化")
        async with database.session() as db, db.begin():
            locked = await db.scalar(
                select(Setting).where(Setting.key == key).with_for_update(nowait=True)
            )
            current_snapshot = await _snapshot(db, sid)
            if (
                not locked
                or locked.value != plan
                or _signature(*current_snapshot) != plan["signature"]
            ):
                raise ValueError("清理计划或录制证据已经变化")
            if await db.scalar(
                select(MediaBlob.id).where(MediaBlob.relative_path == f"{run.id.hex}/{file.name}")
            ):
                raise ValueError("副本仍被媒体库引用")
            if native and await _credential(db, run.id) != plan["envelope"]:
                raise ValueError("封装凭据变化")
            _move(folder, file, remove)
            current = int(plan["next"]) + int(remove)
            done = current == len(plan["files"])
            ts_done = done and native and file.kind == "ts"
            if ts_done:
                current_run = current_snapshot[1][0]
                current_run.process_info = {
                    **current_run.process_info,
                    "reclaimed_envelope": plan["envelope"],
                }
            elif done:
                # 只有整场计划核销完成，才允许按原清单在临时目录复核。
                for recorded in current_snapshot[1]:
                    info = recorded.process_info
                    recorded.process_info = {
                        **info,
                        "reclaimed_manifest_sha256": info["manifest_sha256"],
                        "reclaimed_input": any(
                            e["kind"] == "input" and e["run"] == str(recorded.id)
                            for e in plan["files"]
                        ),
                    }
            status = "PLANNED" if remove else "STAGED"
            if done:
                status = "TS_DONE" if ts_done else "DONE"
            locked.value = {
                **plan,
                "signature": _signature(*current_snapshot),
                "status": status,
                "next": current,
                "released_bytes": plan["released_bytes"] + (file.size if remove else 0),
            }
            _audit(db, sid, "released" if remove else "staged", entry)
            return done
