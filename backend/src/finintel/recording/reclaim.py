"""M1-05 分阶段复核。默认只接受合成样本，真实路径须独立发布许可。"""

import asyncio
import hashlib
import itertools
import json
import logging
import os
import re
import stat
import subprocess
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import UUID, uuid4

from fastapi import HTTPException
from sqlalchemy import Select, Text, cast, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    RecordingGap,
    RecordingRun,
    Setting,
    Task,
)
from finintel.db.pagination import page_snapshot
from finintel.db.session import Database
from finintel.live_media_cleanup import recording_media_delete_blocker

from .access import media_directory, sealed_bytes
from .archive_check import check_reconnections, check_run
from .cleanup_preview import LiveCleanupPreview, _verification_blocks, inventory
from .diagnostics import _folder
from .envelope_store import _eligible, _registered, _validate, persist, restore
from .equivalence import Comparison, compare_replicas, verify_native_replicas
from .flv_retry import RecordingBusy, idle_probe
from .independent import NAME
from .input_journal import INPUT_MANIFEST, INPUT_NAME, InputEvidence, verify_input
from .lease import LeaseConflict, Video
from .playback import _status, playback_index
from .reclaim_status import ENVELOPE_PREFIX, PLAN_PREFIX, protections, recording_protected
from .replica_policy import Release, require_batches, require_publication
from .replica_probe import probe
from .replicas import (
    MAX_BOUNDARY_MS,
    Kind,
    Replica,
    _archive,
    _fingerprint,
    _identity,
    prove_replicas,
    read_archive_manifest,
)
from .retirement import LIVE_DELETE_PREFIX
from .supervisor import claim_recorded_runs

logger = logging.getLogger(__name__)


async def _snapshot(
    db: AsyncSession,
    sid: UUID,
    *,
    preview_only: bool = False,
    release: Release | None = None,
    verify_only: bool = False,
) -> tuple[LiveSession, list[RecordingRun], dict[UUID, list[MediaBlob]]]:
    def guarded[*Ts](query: Select[*Ts]) -> Select[*Ts]:
        return query.with_for_update(nowait=True) if not preview_only and not verify_only else query

    live = await db.get(
        LiveSession,
        sid,
        with_for_update={"nowait": True} if not preview_only and not verify_only else None,
    )
    if not live or live.state != "CLOSED" or not live.ended_at or live.platform_state != "OFFLINE":
        raise ValueError("未确认关场")
    if await recording_protected(db):
        raise ValueError("有直播、录制或租约受保护")
    if release is not None:
        release.require(live.ended_at, write=not verify_only)
        if preview_only:
            raise ValueError("真实运行禁止放宽片界核验")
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
        r.process_info.get("synthetic") is not (release is None) or r.state != "STOPPED"
        for r in runs
    ):
        raise ValueError("仅允许无恢复依赖的完整合成样本或已获许可的正常关场")
    if release is not None:
        for run in runs:
            info = run.process_info
            if (
                not _eligible(run)
                or info.get("lock_account_id") != str(live.account_id)
                or not isinstance(info.get("audio_review_v1"), dict)
            ):
                raise ValueError("账号锁、连续录制或尾音证据不符")
    if any(_verification_blocks(r) or r.process_info.get("manual_stop") for r in runs):
        raise ValueError("封存证据不完整或存在主动停录")
    if not preview_only and (
        runs[0].process_info.get("start_ms") != 0
        or any(
            r.run_no != i or not r.ended_at or r.ended_at > live.ended_at
            for i, r in enumerate(runs, 1)
        )
        or any(
            a.process_info.get("last_end_ms") != b.process_info.get("start_ms")
            for a, b in itertools.pairwise(runs)
        )
        or await db.scalar(select(RecordingGap.id).where(RecordingGap.session_id == sid).limit(1))
    ):
        raise ValueError("录制跨运行覆盖不连续或存在缺口")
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
    audio: dict[UUID, list[MediaSegment]] = {r.id: [] for r in runs}
    now = (await db.execute(select(func.clock_timestamp()))).scalar_one() if release else None
    by_id = {run.id: run for run in runs}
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
                now
                and _status(segment, artifact, blob, by_id[segment.run_id], live.content_id, now)
                != 200
            ):
                raise ValueError("正式录像无法通过回放准入")
            if (
                blob.relative_path
                != f"{segment.run_id.hex}/video-{len(videos[segment.run_id]):06d}.mkv"
                or blob.mime_type != "video/x-matroska"
            ):
                raise ValueError("录像跨场引用或登记顺序不一致")
            videos[segment.run_id].append(blob)
            coverage[segment.run_id].append((segment.start_ms, segment.end_ms))
        elif segment.track == "audio":
            audio[segment.run_id].append(segment)
    for r in runs:
        if release is not None:
            require_batches(r, audio[r.id])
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
    if release is not None:
        await require_publication(db, live, runs)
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
    live: LiveSession,
    runs: list[RecordingRun],
    videos: dict[UUID, list[MediaBlob]],
    *,
    release: Release | None = None,
) -> dict[str, Any]:
    return {
        **({"approval": release.approval, "since": release.since.isoformat()} if release else {}),
        "session": str(live.id),
        "account": str(live.account_id),
        "content": str(live.content_id),
        "runs": [
            {
                "id": str(run.id),
                "fence": run.fence,
                "run_no": run.run_no,
                **(
                    {"started_at": run.started_at.isoformat()}
                    if not run.process_info.get("synthetic")
                    else {}
                ),
                "ended_at": run.ended_at.isoformat() if run.ended_at else None,
                "snapshot": hashlib.sha256(
                    json.dumps(run.process_info, sort_keys=True).encode()
                ).hexdigest(),
                "videos": [[str(blob.id), blob.sha256, blob.size_bytes] for blob in videos[run.id]],
            }
            for run in runs
        ],
    }


def _audit(
    db: AsyncSession,
    sid: UUID,
    action: str,
    details: dict[str, Any],
    *,
    release: Release | None = None,
    checkpoint: dict[str, Any] | None = None,
) -> None:
    event = uuid4()
    if release is not None:
        if checkpoint is None:
            raise ValueError("核销缺少待提交的检查点")
        checkpoint["audit_id"] = str(event)
        details = {
            **details,
            "approval": release.approval,
            "checkpoint_sha256": _evidence_digest(sid, checkpoint["phase"], checkpoint),
        }
    db.add(
        AuditLog(
            id=event,
            actor="scheduler" if release else "offline",
            operation="recording.reclaim." + action,
            object_id=sid,
            changes=details,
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


async def _credential(db: AsyncSession, rid: UUID, *, lock: bool = True) -> dict[str, Any]:
    query = select(Setting.value).where(Setting.key == ENVELOPE_PREFIX + str(rid))
    record = await db.scalar(query.with_for_update(nowait=True) if lock else query)
    if not record or record.get("state") != "READY":
        raise ValueError("缺少已核验封装凭据")
    return record


def _native_files(
    root: Path,
    run: RecordingRun,
    blobs: list[MediaBlob],
    record: dict[str, Any],
    phase: Kind,
    check_idle: Callable[[], None],
) -> tuple[list[dict[str, Any]], dict[str, Any], tuple[Video, ...]]:
    folder = root / run.id.hex
    with media_directory(folder), TemporaryDirectory() as temp:
        check_idle()
        manifest, videos = _archive(folder, run, require_contiguous=True)
        proof = InputEvidence.from_metadata(run.process_info["input_capture"])
        verify_input(
            folder, run=str(run.id), session=str(run.session_id), fence=run.fence, evidence=proof
        )
        for video, blob in zip(videos, blobs, strict=True):
            if (blob.sha256, blob.size_bytes) != (video.digest, video.size):
                raise ValueError("录像登记不符")
        check_run(
            root,
            run,
            list(zip(videos, blobs, strict=True)),
            check_idle=check_idle,
            restored_from=record if phase == "input" else None,
        )
        pieces = manifest["segments"][len(videos) :]
        comparison: dict[str, Any] = {}
        if phase == "ts":
            check_idle()
            result = verify_native_replicas(folder, run, check_idle=check_idle)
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
        check_idle()
        restored = Path(temp).resolve()
        restore(folder, run, record, restored)
        files = []
        for name, left, right in items:
            check_idle()
            digest, dev, inode, modified, size = _fingerprint(folder, name)
            if digest != _fingerprint(restored, name)[0]:
                raise ValueError("独立重建与原件不符")
            file = Replica(name, phase, digest, size, left, right, dev, inode, modified)
            files.append({"run": str(run.id), **asdict(file)})
        if not files:
            raise ValueError("无可核对的副本")
        return files, comparison, videos


async def _credentials(
    db: AsyncSession, runs: list[RecordingRun], *, lock: bool = True
) -> dict[str, Any]:
    return {str(r.id): await _credential(db, r.id, lock=lock) for r in runs}


def _evidence_key(sid: UUID, phase: Kind) -> str:
    return f"recording.reclaim.evidence.v1.{sid}.{phase}"


def _evidence_digest(sid: UUID, phase: Kind, evidence: dict[str, Any]) -> str:
    data = json.dumps([str(sid), phase, evidence], sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(data.encode()).hexdigest()


async def _expanded(
    db: AsyncSession, sid: UUID, checkpoint: dict[str, Any], *, lock: bool = False
) -> dict[str, Any]:
    """兼容旧内联计划。长场逐件只写进度，阶段证据独立冻结，执行前重新核对。"""
    if "evidence_sha256" not in checkpoint:
        return checkpoint
    phase = checkpoint["phase"]
    if (
        phase not in ("ts", "input")
        or checkpoint["status"] not in ("PLANNED", "STAGED", "TS_DONE", "DONE")
        or {"files", "envelopes", "packet_proofs_v1", "prior_ts"} & checkpoint.keys()
    ):
        raise ValueError("回收检查点不合法")
    query = select(Setting.value).where(Setting.key == _evidence_key(sid, phase))
    if lock:
        query = query.with_for_update(nowait=True)
    evidence = await db.scalar(query)
    if (
        not evidence
        or _evidence_digest(sid, phase, evidence) != checkpoint["evidence_sha256"]
        or set(evidence) - {"prior_ts"} != {"files", "signature", "envelopes", "packet_proofs_v1"}
        or ("signature" in checkpoint) != (checkpoint["status"] in ("TS_DONE", "DONE"))
    ):
        raise ValueError("冻结清单缺失或摘要不符")
    if phase == "input" and "approval" in evidence["signature"]:
        frozen = select(Setting.value).where(Setting.key == _evidence_key(sid, "ts"))
        first = await db.scalar(frozen.with_for_update(nowait=True) if lock else frozen)
        if (
            not first
            or _evidence_digest(sid, "ts", first) != evidence.get("prior_ts")
            or first["envelopes"] != evidence["envelopes"]
            or first["packet_proofs_v1"] != evidence["packet_proofs_v1"]
            or checkpoint["released_by_kind"].get("ts")
            != {"files": len(first["files"]), "bytes": sum(f["size"] for f in first["files"])}
        ):
            raise ValueError("第一阶段核销凭据不一致")
    # 进度与分类型计量同一事务提交，不接受负下标或跨文件跳步。
    cursor = checkpoint["next"]
    completed = checkpoint["status"] in ("TS_DONE", "DONE")
    if (
        type(cursor) is not int
        or not 0 <= cursor <= len(evidence["files"])
        or completed != (cursor == len(evidence["files"]))
        or checkpoint["released_by_kind"].get(phase, {}).get("files", 0) != cursor
        or not evidence["files"]
        or any(item.get("kind") != phase for item in evidence["files"])
        or checkpoint["released_by_kind"].get(phase, {}).get("bytes", 0)
        != sum(f["size"] for f in evidence["files"][:cursor])
        or checkpoint["released_bytes"]
        != sum(v["bytes"] for v in checkpoint["released_by_kind"].values())
        or (completed and checkpoint["status"] != ("TS_DONE" if phase == "ts" else "DONE"))
    ):
        raise ValueError("回收位置与核销计量不一致")
    if "approval" in evidence["signature"]:
        # 文件操作和数据库提交之间可能断电。只有已提交的隔离记录才能证明
        # “隔离名消失”属于同一件补记，单独改进度或挪用另一场记录均无效。
        event = await db.get(AuditLog, UUID(checkpoint["audit_id"]))
        action = "staged" if checkpoint["status"] == "STAGED" else "released" if cursor else "plan"
        if (
            not event
            or event.actor != "scheduler"
            or event.object_id != sid
            or event.operation != "recording.reclaim." + action
            or event.changes.get("approval") != evidence["signature"]["approval"]
            or event.changes.get("checkpoint_sha256") != _evidence_digest(sid, phase, checkpoint)
        ):
            raise ValueError("回收检查点与已提交审计不一致")
    # 只有阶段完成时，运行登记才新增核销标记并生成新的签名。
    return {**evidence, **checkpoint}


async def prepare_native(
    database: Database, root: Path, sid: UUID, *, phase: Kind, release: Release | None = None
) -> int:
    """核对所有运行。仅核验许可不能建计划，回收许可须在提交时再查。"""
    key = PLAN_PREFIX + str(sid)
    dry = release is not None and not release.reclaim
    async with database.session() as db:
        await page_snapshot(db)
        live, runs, blobs = await _snapshot(db, sid, release=release, verify_only=True)
        if release:
            release.require(live.ended_at, write=not dry)
        if phase not in ("ts", "input") or not all(
            _eligible(r, synthetic=release is None) for r in runs
        ):
            raise ValueError("仅支持已完整封存的连续 FLV 合成运行或已获许可的正常关场")
        signature = _signature(live, runs, blobs, release=release)
        records = await _credentials(db, runs, lock=False)
        checkpoint = await db.scalar(select(Setting.value).where(Setting.key == key))
        prior = await _expanded(db, sid, checkpoint) if checkpoint is not None else None
        if phase == "ts":
            if prior is not None or any("reclaimed_envelope" in r.process_info for r in runs):
                raise ValueError("不可重复创建 TS 计划")
        elif (
            dry
            or not prior
            or prior.get("status") != "TS_DONE"
            or prior.get("phase") != "ts"
            or prior.get("next") != len(prior["files"])
            or prior.get("signature") != signature
            or prior.get("envelopes") != records
            or any(r.process_info.get("reclaimed_envelope") != records[str(r.id)] for r in runs)
        ):
            raise ValueError("须先核销 TS 并复验封装")
    if release is not None:
        # 单片可读仍可能遇到跨运行来源不符、时间冲突或整场索引超限。
        try:
            index = await playback_index(database, sid)
        except HTTPException as exc:
            raise ValueError("整场回放索引不可用") from exc
        if (
            index.live
            or index.media_gaps
            or index.media_gap_pending
            or len(index.items) != sum(len(parts) for parts in blobs.values())
            or any(span.kind != "VIDEO" for span in index.items)
        ):
            raise ValueError("整场回放索引或覆盖不完整")
        check_reconnections(index, runs)
    files = []
    proofs = prior["packet_proofs_v1"] if prior else {}
    registered: dict[UUID, tuple[Video, ...]] = {}
    check_idle = idle_probe(database)
    for run in runs:
        rid = str(run.id)
        if release is None:
            entries, comparison, registered[run.id] = await asyncio.to_thread(
                _native_files, root, run, blobs[run.id], records[rid], phase, check_idle
            )
        else:
            result = await probe(
                database, root, release.workspace, run, blobs[run.id], records[rid], phase
            )
            entries, comparison = result["files"], result["comparison"]
            registered[run.id] = tuple(Video(**v) for v in result["videos"])
            if not entries or any(e["run"] != rid or e["kind"] != phase for e in entries):
                raise ValueError("分阶段核验结果不完整")
        files.extend(entries)
        if phase == "ts":
            proofs[rid] = comparison
        if proofs[rid].get("input_equal") is not True or proofs[rid].get("ts_equal") is not True:
            raise ValueError("原始输入缺少逐轨证明")
    total = sum(int(f["size"]) for f in files)
    async with database.session_factory.begin() as db:
        if dry:
            await page_snapshot(db)
        query = select(Setting).where(Setting.key == key)
        saved = await db.scalar(query if dry else query.with_for_update(nowait=True))
        if (
            (saved.value if saved else None) != checkpoint
            or (saved is not None and await _expanded(db, sid, saved.value, lock=True) != prior)
            or _signature(
                *await _snapshot(db, sid, release=release, verify_only=dry), release=release
            )
            != signature
            or await _credentials(db, runs, lock=not dry) != records
        ):
            raise ValueError("复核期间证据变化")
        for run in runs:
            await _registered(db, run.id, registered[run.id])
        if dry:
            return total
        evidence = {
            "signature": signature,
            "envelopes": records,
            "packet_proofs_v1": proofs,
            "files": files,
        }
        if release is not None and phase == "input":
            if not prior or not prior.get("evidence_sha256"):
                raise ValueError("未登记第一阶段证明")
            evidence["prior_ts"] = prior["evidence_sha256"]
        evidence_key = _evidence_key(sid, phase)
        if await db.scalar(select(Setting.id).where(Setting.key == evidence_key)):
            raise ValueError("已存在冻结清单，不覆盖")
        with claim_recorded_runs(root, live, runs):
            if release:
                release.require(live.ended_at, write=True)
            db.add(Setting(key=evidence_key, value=evidence))
            plan = {
                "phase": phase,
                "status": "PLANNED",
                "next": 0,
                "evidence_sha256": _evidence_digest(sid, phase, evidence),
                "released_bytes": prior["released_bytes"] if prior else 0,
                "released_by_kind": prior["released_by_kind"] if prior else {},
            }
            _audit(
                db,
                sid,
                "plan",
                {"bytes": total, "phase": phase, "files": len(files)},
                release=release,
                checkpoint=plan,
            )
            if saved:
                saved.value = plan
            else:
                db.add(Setting(key=key, value=plan))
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


type _Stamp = tuple[int, int, int, int, int]


def _stamps(directory: int, videos: tuple[Video, ...]) -> tuple[_Stamp, ...]:
    # 只复用同一批次内完整核对过的不可变文件。ctime 可捕获等长改写并还原 mtime。
    stamps = []
    for name in ("manifest.json", INPUT_MANIFEST, NAME, *(video.name for video in videos)):
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size <= 0:
            raise ValueError("正式录像或凭据文件身份异常")
        stamps.append((info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns))
    return tuple(stamps)


@dataclass(frozen=True)
class _Verified:
    signature: dict[str, Any]
    phase: Kind
    record: dict[str, Any]
    videos: tuple[Video, ...]
    stamps: tuple[_Stamp, ...]

    def recheck(self, directory: int) -> None:
        if _stamps(directory, self.videos) != self.stamps:
            raise ValueError("正式录像或凭据文件变化，保留剩余副本")


def _verify_archive(
    folder: Path, run: RecordingRun, plan: dict[str, Any], cached: _Verified | None
) -> _Verified:
    record = plan["envelopes"][str(run.id)]
    with media_directory(folder) as directory:
        if (
            cached
            and cached.phase == plan["phase"]
            and cached.signature == plan["signature"]
            and cached.record == record
        ):
            cached.recheck(directory)
            return cached
        manifest, videos, _ = read_archive_manifest(folder, run)
        verified = _Verified(
            plan["signature"], plan["phase"], record, videos, _stamps(directory, videos)
        )
        # 原件可能已部分移除。关场清单本身仍须与计划建立时的完整核验一致。
        proof = InputEvidence.from_metadata(run.process_info["input_capture"])
        if (
            proof.name != INPUT_NAME
            or manifest.get("input_capture") != proof.metadata()
            or hashlib.sha256(sealed_bytes(folder, INPUT_MANIFEST, 1024**2)).hexdigest()
            != proof.manifest_digest
        ):
            raise ValueError("原件关闭凭据变化")
        if _archive(folder, run, require_contiguous=True)[1] != videos:
            raise ValueError("复核期间录像清单变化")
        _validate(folder, run, record)
        verified.recheck(directory)
        return verified


def _target(folder: Path, file: Replica, remove: bool) -> tuple[str, int] | None:
    stage = ".reclaim-" + file.name
    with media_directory(folder) as directory:
        name = stage if os.path.lexists(folder / stage) else file.name
        if remove and name != stage:
            return None
        info = os.stat(name, dir_fd=directory, follow_symlinks=False)
        if _fingerprint(folder, name) != (
            file.digest,
            file.device,
            file.inode,
            file.modified,
            file.size,
        ):
            raise ValueError("副本身份或摘要发生变化")
        return name, info.st_ctime_ns


def _move(
    folder: Path,
    file: Replica,
    remove: bool,
    *,
    archives: dict[Path, _Verified] | None = None,
    checked: tuple[str, int] | None = None,
) -> None:
    # 先在原目录内隔离，再按已提交的阶段清除。中断后只能补偿已冻结的同一文件。
    stage = ".reclaim-" + file.name
    with media_directory(folder, exclusive=True) as directory, ExitStack() as locks:
        if archives:
            for other, verified in archives.items():
                handle = (
                    directory if other == folder else locks.enter_context(media_directory(other))
                )
                verified.recheck(handle)
        identity = (file.device, file.inode, file.modified, file.size)
        names = os.listdir(directory)
        if archives:
            # 只有此前已提交 STAGED 的同一件才允许补偿“已移除、未记账”。
            if checked is None:
                if not remove or stage in names or file.name in names:
                    raise ValueError("隔离文件在复查后重新出现")
            else:
                name, changed = checked
                if (
                    name not in names
                    or os.stat(name, dir_fd=directory, follow_symlinks=False).st_ctime_ns != changed
                ):
                    raise ValueError("副本核验后发生改写")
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


async def advance(
    database: Database,
    root: Path,
    sid: UUID,
    *,
    _batch: dict[Path, _Verified] | None = None,
    release: Release | None = None,
) -> bool:
    """每轮至多移动或清除一个文件。重复调用已完成的计划不再计费或计量。"""
    key = PLAN_PREFIX + str(sid)
    async with database.session() as db:
        await page_snapshot(db)
        saved = await db.scalar(select(Setting).where(Setting.key == key))
        if not saved:
            raise ValueError("没有已核验的清理计划")
        checkpoint = saved.value
        if checkpoint["status"] in ("DONE", "TS_DONE"):
            return True
        if checkpoint["status"] not in ("PLANNED", "STAGED"):
            raise ValueError("未知回收阶段，保留原件")
        plan = await _expanded(db, sid, checkpoint)
        live, runs, blobs = await _snapshot(db, sid, release=release, verify_only=True)
        if release:
            release.require(live.ended_at, write=True)
            if "evidence_sha256" not in checkpoint or plan["signature"] != _signature(
                live, runs, blobs, release=release
            ):
                raise ValueError("没有归属于本次许可的冻结计划")
    entry = plan["files"][plan["next"]]
    run, file = _file(entry, runs)
    proof = plan.get("packet_proofs_v1", {}).get(str(run.id), {})
    if proof.get("ts_equal") is not True or (
        file.kind == "input" and proof.get("input_equal") is not True
    ):
        raise ValueError("缺少音视频等价证明，保留副本")
    folder = root / run.id.hex
    native = run.process_info.get("continuous") is True
    record = plan.get("envelopes", {}).get(str(run.id))
    if native and (
        plan.get("phase") != file.kind
        or not record
        or (file.kind == "input" and run.process_info.get("reclaimed_envelope") != record)
    ):
        raise ValueError("缺少分阶段独立证明")
    remove = plan["status"] == "STAGED"
    with _folder(root):
        # 重启或替换后再次验证所有正式录像和清单，文件检查完成后再锁行。
        registered: dict[UUID, tuple[Video, ...]] = {}
        archives: dict[Path, _Verified] = {}
        if native:
            for item in runs:
                current_folder = root / item.id.hex
                cached = _batch.get(current_folder) if _batch is not None else None
                if release is not None and cached is None:
                    receipt = plan["envelopes"][str(item.id)]
                    result = await probe(
                        database, root, release.workspace, item, blobs[item.id], receipt, "archive"
                    )
                    verified = _Verified(
                        plan["signature"],
                        plan["phase"],
                        receipt,
                        tuple(Video(**v) for v in result["videos"]),
                        tuple(tuple(v) for v in result["stamps"]),
                    )
                else:
                    if (
                        release is not None
                        and cached
                        and (
                            cached.signature != plan["signature"]
                            or cached.phase != plan["phase"]
                            or cached.record != plan["envelopes"][str(item.id)]
                        )
                    ):
                        raise ValueError("批次缓存与计划不符")
                    verified = await asyncio.to_thread(
                        _verify_archive, current_folder, item, plan, cached
                    )
                archives[current_folder] = verified
                registered[item.id] = verified.videos
        else:
            with media_directory(folder):
                _, registered[run.id] = await asyncio.to_thread(_archive, folder, run)
        checked = await asyncio.to_thread(_target, folder, file, remove)
        async with database.session() as db, db.begin():
            locked = await db.scalar(
                select(Setting).where(Setting.key == key).with_for_update(nowait=True)
            )
            current_snapshot = await _snapshot(db, sid, release=release)
            if (
                not locked
                or locked.value != checkpoint
                or await _expanded(db, sid, locked.value, lock=True) != plan
                or _signature(*current_snapshot, release=release) != plan["signature"]
            ):
                raise ValueError("清理计划或录制证据已经变化")
            if await db.scalar(
                select(MediaBlob.id).where(MediaBlob.relative_path == f"{run.id.hex}/{file.name}")
            ):
                raise ValueError("副本仍被媒体库引用")
            if native and await _credentials(db, runs) != plan["envelopes"]:
                raise ValueError("封装凭据变化")
            for rid, videos in registered.items():
                await _registered(db, rid, videos)
            if await recording_protected(db):
                raise RecordingBusy("录制优先")
            with claim_recorded_runs(root, live, runs):
                if release:
                    release.require(live.ended_at, write=True)
                if native:
                    _move(folder, file, remove, archives=archives, checked=checked)
                else:
                    _move(folder, file, remove)
            current = int(plan["next"]) + int(remove)
            done = current == len(plan["files"])
            ts_done = done and native and file.kind == "ts"
            if ts_done:
                for current_run in current_snapshot[1]:
                    current_run.process_info = {
                        **current_run.process_info,
                        "reclaimed_envelope": plan["envelopes"][str(current_run.id)],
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
            released = dict(plan.get("released_by_kind", {}))
            if remove:
                counts = released.get(file.kind, {"bytes": 0, "files": 0})
                released[file.kind] = {
                    "bytes": counts["bytes"] + file.size,
                    "files": counts["files"] + 1,
                }
            updated = {
                **checkpoint,
                "released_by_kind": released,
                **({"signature": _signature(*current_snapshot, release=release)} if done else {}),
                "status": status,
                "next": current,
                "released_bytes": plan["released_bytes"] + (file.size if remove else 0),
            }
            _audit(
                db,
                sid,
                "released" if remove else "staged",
                entry,
                release=release,
                checkpoint=updated,
            )
            locked.value = updated
        if _batch is not None:
            for path, verified in archives.items():
                if done:
                    _batch.pop(path, None)
                else:
                    _batch[path] = verified
        return done


async def step_isolated(
    database: Database, root: Path, sid: UUID, *, _batch: dict[Path, _Verified] | None = None
) -> str:
    """一次只提交一个检查点。重启后从库中重新决定下一步，不依赖调用者指定阶段。"""
    async with database.session() as db:
        plan = await db.scalar(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))
        if plan and plan.get("status") == "DONE":
            return "DONE"
        _, runs, _ = await _snapshot(db, sid, preview_only=True)
        if not all(_eligible(r, synthetic=True) for r in runs):
            raise ValueError("非连续合成 FLV")
        if plan is None:
            keys = {ENVELOPE_PREFIX + str(r.id): r.id for r in runs}
            ready = set(
                await db.scalars(
                    select(Setting.key).where(
                        Setting.key.in_(keys), Setting.value["state"].astext == "READY"
                    )
                )
            )
            missing = next((rid for key, rid in keys.items() if key not in ready), None)
    if plan is None:
        if missing:
            return await persist(database, root, missing, synthetic=True)
        await prepare_native(database, root, sid, phase="ts")
        return "TS_PLANNED"
    if plan["status"] == "TS_DONE":
        await prepare_native(database, root, sid, phase="input")
        return "INPUT_PLANNED"
    if await advance(database, root, sid, _batch=_batch):
        return "TS_DONE" if plan["phase"] == "ts" else "DONE"
    return "ADVANCED"


async def sweep_isolated(
    database: Database,
    root: Path,
    after: UUID | None = None,
    *,
    _batch: dict[Path, _Verified] | None = None,
) -> tuple[UUID | None, str]:
    """临时库专用。按场轮转，上一场缺证、占用或重建不符时，允许检查下一场。"""
    async with database.session() as db:
        if await recording_protected(db):
            return after, "BUSY"
        info = RecordingRun.process_info
        candidate = (
            select(RecordingRun.id)
            .where(
                RecordingRun.session_id == LiveSession.id,
                info["synthetic"].astext == "true",
                info["continuous"].astext == "true",
                info["input_protocol"].astext == "FLV",
            )
            .exists()
        )
        done = (
            select(Setting.id)
            .where(
                Setting.key == PLAN_PREFIX + cast(LiveSession.id, Text),
                Setting.value["status"].astext == "DONE",
            )
            .exists()
        )
        query = select(LiveSession.id).where(
            LiveSession.state == "CLOSED",
            LiveSession.platform_state == "OFFLINE",
            LiveSession.ended_at.is_not(None),
            candidate,
            ~done,
        )
        if after:
            query = query.where(LiveSession.id > after)
        sid = await db.scalar(query.order_by(LiveSession.id).limit(1))
    if not sid:
        return None, "IDLE"
    try:
        return sid, await step_isolated(database, root, sid, _batch=_batch)
    except (RecordingBusy, InterruptedError):
        return after, "BUSY"
    except (
        ValueError,
        KeyError,
        TypeError,
        OSError,
        LeaseConflict,
        subprocess.SubprocessError,
    ) as exc:
        if _batch is not None:
            _batch.clear()
        logger.warning("回收保留副本 session=%s error=%s", sid, type(exc).__name__)
        return sid, "BLOCKED"


async def drain_isolated(database: Database, root: Path, *, steps: int) -> dict[UUID, str]:
    """隔离批次逐场轮转，自动续至两阶段完成。触发保护、整轮无进展或步数用完即退出。"""
    if steps < 1:
        raise ValueError("须指定本批检查步数")
    latest: dict[UUID, str] = {}
    batch: dict[Path, _Verified] = {}
    cursor = None
    progressed = False
    for _ in range(steps):
        cursor, state = await sweep_isolated(database, root, cursor, _batch=batch)
        if state == "BUSY":
            raise RecordingBusy("有新录制，暂停副本演练")
        if cursor is None:
            if not progressed:
                break
            progressed = False
            continue
        latest[cursor] = state
        progressed |= state not in ("BLOCKED", "DONE")
    return latest


async def completed_records(
    db: AsyncSession, live: LiveSession, runs: Sequence[RecordingRun]
) -> dict[UUID, tuple[dict[str, Any], list[MediaBlob]]]:
    """核对已批准的两阶段账本。重启后仍可读取，不依赖今后是否继续允许新回收。"""
    sid = live.id
    checkpoint = await db.scalar(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))
    if checkpoint is None:
        if any(
            "reclaimed_envelope" in r.process_info or "reclaimed_manifest_sha256" in r.process_info
            for r in runs
        ):
            raise ValueError("缺少独立核销清单")
        return {}
    if checkpoint.get("status") in ("PLANNED", "STAGED", "TS_DONE"):
        raise RecordingBusy("副本计划正在执行，暂缓复验")
    if (
        checkpoint.get("status") != "DONE"
        or checkpoint.get("phase") != "input"
        or not checkpoint.get("evidence_sha256")
        or not runs
    ):
        raise ValueError("核销清单不完整")
    plan = await _expanded(db, sid, checkpoint)
    records = await _credentials(db, list(runs), lock=False)
    blobs: dict[UUID, list[MediaBlob]] = {r.id: [] for r in runs}
    rows = await db.execute(
        select(MediaSegment.run_id, MediaBlob)
        .join(MediaArtifact, MediaArtifact.id == MediaSegment.artifact_id)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(
            MediaSegment.run_id.in_(blobs.keys()),
            MediaSegment.track == "video",
            MediaArtifact.content_id == live.content_id,
            MediaArtifact.released_at.is_(None),
            MediaBlob.state == "ready",
            MediaBlob.deleted_at.is_(None),
        )
        .order_by(MediaSegment.run_id, MediaSegment.sequence_no)
    )
    for rid, blob in rows:
        blobs[rid].append(blob)
    signature = plan["signature"]
    expected = _signature(live, list(runs), blobs)
    if (
        not signature.get("approval")
        or not signature.get("since")
        or not plan.get("prior_ts")
        or records != plan["envelopes"]
        or any(signature.get(k) != v for k, v in expected.items())
        or any(
            not blobs[r.id]
            or r.session_id != sid
            or r.process_info.get("synthetic") is not False
            or r.process_info.get("reclaimed_manifest_sha256")
            != r.process_info.get("manifest_sha256")
            or r.process_info.get("reclaimed_envelope") != records[str(r.id)]
            or r.process_info.get("reclaimed_input") is not True
            for r in runs
        )
    ):
        raise ValueError("核销后登记或凭据变化")
    return {r.id: (records[str(r.id)], blobs[r.id]) for r in runs}
