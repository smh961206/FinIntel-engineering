"""关场封装的持久凭据与崩溃补偿。任何状态均不允许据此回收原件。"""

import asyncio
import hashlib
import logging
import os
import shutil
import stat
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any
from uuid import UUID

from sqlalchemy import Text, cast, func, select
from sqlalchemy.dialects.postgresql import insert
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
)
from finintel.db.session import Database
from finintel.history import visible

from . import replica_policy
from .access import export_video, media_directory
from .cleanup_preview import _verification_blocks, dependency_blocks
from .independent import NAME, Seal, _blank, _unpack, encode, rebuild
from .input_journal import INPUT_NAME, InputEvidence
from .lease import Video
from .reclaim_status import ENVELOPE_PREFIX, PLAN_PREFIX, recording_protected
from .replicas import read_archive_manifest
from .retirement import LIVE_DELETE_PREFIX

START = "recording.envelope.enabled_since.v1"
LONG_START = "recording.envelope.long_enabled_since.v1"
# 仅区分旧版曾允许的历史范围。新关场依据分卷、封装元数据与磁盘余量判断。
_LEGACY_BYTES = 1024**3
_PENDING = "." + NAME + ".pending"
logger = logging.getLogger(__name__)


def _publish(folder: Path, blob: bytes) -> None:
    """只发布已登记摘要的文件。进程退出后可续写同一前缀，绝不替换已发布文件。"""
    import fcntl

    with media_directory(folder) as directory:
        if shutil.disk_usage(folder).free < 5 * 1024**3 + len(blob):
            raise OSError("封装保存空间不足")
        flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_NONBLOCK
        fd = os.open(_PENDING, flags, 0o600, dir_fd=directory)
        with os.fdopen(fd, "r+b") as stream:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            meta = os.fstat(fd)
            if not stat.S_ISREG(meta.st_mode) or meta.st_size > len(blob):
                raise ValueError("封装暂存文件异常")
            if meta.st_nlink == 2 and os.path.samestat(
                meta, os.stat(NAME, dir_fd=directory, follow_symlinks=False)
            ):
                if stream.read() != blob:
                    raise ValueError("待提交封装内容变化")
            elif meta.st_nlink == 1 and blob.startswith(stream.read()):
                stream.write(blob[meta.st_size :])
                stream.flush()
                os.fsync(fd)
                try:
                    os.link(
                        _PENDING,
                        NAME,
                        src_dir_fd=directory,
                        dst_dir_fd=directory,
                        follow_symlinks=False,
                    )
                except FileExistsError:
                    # 上次可能在目录同步之后、数据库确认之前退出。
                    from .replicas import _fingerprint

                    if _fingerprint(folder, NAME)[0] != hashlib.sha256(blob).hexdigest():
                        raise ValueError("已有封装与凭据冲突") from None
            else:
                raise ValueError("封装暂存文件身份不符")
            os.fsync(directory)
            if not os.path.samestat(
                meta, os.stat(_PENDING, dir_fd=directory, follow_symlinks=False)
            ):
                raise ValueError("封装暂存文件被替换")
            os.unlink(_PENDING, dir_fd=directory)
            os.fsync(directory)


def _bound_seal(run: RecordingRun, record: dict[str, Any]) -> Seal:
    seal = Seal(**record["seal"])
    if (seal.session, seal.run, seal.fence, seal.manifest) != (
        str(run.session_id),
        str(run.id),
        run.fence,
        run.process_info["manifest_sha256"],
    ):
        raise ValueError("持久凭据归属不符")
    if (
        type(record.get("bytes")) is not int
        or record["bytes"] <= 0
        or not isinstance(seal.digest, str)
        or len(seal.digest) != 64
        or any(c not in "0123456789abcdef" for c in seal.digest)
    ):
        raise ValueError("封装摘要或大小无效")
    return seal


def _validate(
    folder: Path, run: RecordingRun, record: dict[str, Any]
) -> tuple[Seal, dict[str, Any]]:
    if folder.name != run.id.hex:
        raise ValueError("封装与运行目录不符")
    seal = _bound_seal(run, record)
    with media_directory(folder) as directory:
        meta = os.stat(NAME, dir_fd=directory, follow_symlinks=False)
        if not stat.S_ISREG(meta.st_mode) or meta.st_nlink != 1 or meta.st_size != record["bytes"]:
            raise ValueError("持久封装文件身份不符")
        index, _ = _unpack(folder, seal)
        for i, video in enumerate(index["videos"]):
            if video["name"] != f"video-{i:06d}.mkv":
                raise ValueError("录像片序不符")
            meta = os.stat(video["name"], dir_fd=directory, follow_symlinks=False)
            if (
                not stat.S_ISREG(meta.st_mode)
                or meta.st_nlink != 1
                or meta.st_size != video["size"]
            ):
                raise ValueError("正式录像文件身份不符")
    return seal, index


def _eligible(run: RecordingRun, *, synthetic: bool = False) -> bool:
    info = run.process_info
    return bool(
        run.ended_at
        and run.state == "STOPPED"
        and info.get("continuous") is True
        and info.get("input_protocol") == "FLV"
        and info.get("synthetic") is synthetic
        and not any(info.get(k) for k in ("deferred_archive", "video_tail_recovery", "manual_stop"))
        and not _verification_blocks(run)
    )


async def retention_review(
    db: AsyncSession, live: LiveSession, runs: list[RecordingRun], *, has_gaps: bool
) -> dict[str, Any]:
    """关场巡检只读数据库。封装落盘和可以独立还原是两项不同的证明。"""
    reasons = []
    if live.state != "CLOSED" or not live.ended_at or live.platform_state != "OFFLINE":
        reasons.append("尚未确认关场")
    if not runs:
        reasons.append("没有录制运行")
    if has_gaps:
        reasons.append("存在录制缺口或片界间隔")
    keys = [ENVELOPE_PREFIX + str(r.id) for r in runs]
    long_since = None
    plan_key = PLAN_PREFIX + str(live.id)
    plan = None
    records = {}
    for key, value, created_at in await db.execute(
        select(Setting.key, Setting.value, Setting.created_at).where(
            Setting.key.in_([*keys, LONG_START, plan_key])
        )
    ):
        if key == LONG_START:
            long_since = created_at
        elif key == plan_key:
            plan = value
        else:
            records[key] = value
    states = []
    for run in runs:
        info = run.process_info
        record = records.get(ENVELOPE_PREFIX + str(run.id))
        state = "未登记"
        if record is not None:
            state = "凭据异常"
            if isinstance(record, dict) and record.get("state") in ("PENDING", "BLOCKED"):
                state = record["state"]
            elif isinstance(record, dict) and record.get("state") == "READY":
                try:
                    _bound_seal(run, record)
                    state = "READY"
                except (ValueError, KeyError, TypeError):
                    pass
        states.append({"运行": run.run_no, "封装登记": state})
        if plan is None:
            reasons.extend(_verification_blocks(run))
            if not _eligible(run):
                reasons.append(f"第 {run.run_no} 次运行不满足连续 FLV 正常封存条件")
        try:
            proof = InputEvidence.from_metadata(info.get("input_capture"))
        except (ValueError, TypeError, KeyError):
            reasons.append(f"第 {run.run_no} 次运行缺少完整输入凭据")
        else:
            if proof.name != INPUT_NAME or proof.media_format != "flv":
                reasons.append(f"第 {run.run_no} 次运行缺少完整 FLV 分卷")
            elif (
                record is None
                and proof.size > _LEGACY_BYTES
                and live.ended_at
                and long_since
                and live.ended_at < long_since
            ):
                reasons.append(f"第 {run.run_no} 次运行在长场封装启用前已关场，不自动回填")
        if state != "READY":
            reasons.append(f"第 {run.run_no} 次运行封装凭据未就绪")
    reasons.extend(await dependency_blocks(db, live))
    release = replica_policy.APPROVED
    enabled = False
    if release is not None:
        try:
            release.require(live.ended_at, write=True)
            enabled = True
        except PermissionError:
            pass
    result: dict[str, Any] = {
        "真实回收": "已获许可，仍需逐件核对" if enabled else "关闭",
        "核验范围": "仅数据库登记",
        "各轮": states,
        "保留原因": reasons,
        "独立重建": "本次巡检未执行" if plan is not None else "未执行",
    }
    if plan is not None:
        # 展示数据库进度，不能代替执行端的独立凭据和实物复验。
        if (
            isinstance(plan, dict)
            and plan.get("phase") in ("ts", "input")
            and plan.get("status") in ("PLANNED", "STAGED", "TS_DONE", "DONE")
            and type(plan.get("released_bytes")) is int
            and plan["released_bytes"] >= 0
        ):
            result["核销登记"] = {
                "阶段": plan["phase"],
                "状态": plan["status"],
                "累计逻辑字节": plan["released_bytes"],
            }
        else:
            reasons.append("已有回收记录，登记待核对")
    return result


async def _snapshot(
    db: AsyncSession, rid: UUID, *, lock: bool = False, synthetic: bool = False
) -> tuple[RecordingRun, dict[str, Any] | None]:
    if await recording_protected(db):
        raise InterruptedError("录制受保护")
    query = (
        select(RecordingRun)
        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
        .where(
            RecordingRun.id == rid,
            LiveSession.state == "CLOSED",
            LiveSession.platform_state == "OFFLINE",
            LiveSession.ended_at.is_not(None),
            visible("live", LiveSession.id),
        )
    )
    if lock:
        query = query.with_for_update(nowait=True)
    run = await db.scalar(query)
    if not run or not _eligible(run, synthetic=synthetic):
        raise ValueError("运行尚未完整关场")
    sid = run.session_id
    if await db.scalar(
        select(Setting.id)
        .where(Setting.key.in_([LIVE_DELETE_PREFIX + str(sid), PLAN_PREFIX + str(sid)]))
        .limit(1)
    ) or await db.scalar(
        select(RecordingGap.id)
        .where(RecordingGap.session_id == sid, RecordingGap.reason == "MEDIA_DISCONTINUITY")
        .limit(1)
    ):
        raise ValueError("存在回收、删除计划或真实双轨断点")
    return run, await db.scalar(
        select(Setting.value).where(Setting.key == ENVELOPE_PREFIX + str(rid))
    )


async def _registered(db: AsyncSession, rid: UUID, videos: tuple[Video, ...]) -> None:
    rows = (
        await db.execute(
            select(
                MediaSegment.start_ms,
                MediaSegment.end_ms,
                MediaBlob.sha256,
                MediaBlob.size_bytes,
                MediaBlob.relative_path,
            )
            .select_from(MediaSegment)
            .join(MediaArtifact, MediaSegment.artifact_id == MediaArtifact.id)
            .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
            .join(RecordingRun, MediaSegment.run_id == RecordingRun.id)
            .join(LiveSession, LiveSession.id == RecordingRun.session_id)
            .where(
                MediaSegment.run_id == rid,
                MediaSegment.track == "video",
                MediaArtifact.released_at.is_(None),
                MediaArtifact.content_id == LiveSession.content_id,
                MediaBlob.state == "ready",
                MediaBlob.deleted_at.is_(None),
                MediaBlob.mime_type == "video/x-matroska",
            )
            .order_by(MediaSegment.sequence_no)
        )
    ).all()
    if list(rows) != [
        (v.start_ms, v.end_ms, v.digest, v.size, f"{rid.hex}/{v.name}") for v in videos
    ]:
        raise ValueError("录像登记与封存清单不符")


async def _save(
    database: Database,
    run: RecordingRun,
    videos: tuple[Video, ...],
    old: dict[str, Any] | None,
    new: dict[str, Any],
) -> None:
    async with database.session_factory.begin() as db:
        current, record = await _snapshot(
            db, run.id, lock=True, synthetic=run.process_info["synthetic"]
        )
        if record != old or current.fence != run.fence or current.process_info != run.process_info:
            raise ValueError("登记期间录制证据变化")
        await _registered(db, run.id, videos)
        key = ENVELOPE_PREFIX + str(run.id)
        if old is None:
            db.add(Setting(key=key, value=new))
        else:
            row = (
                await db.execute(
                    select(Setting).where(Setting.key == key).with_for_update(nowait=True)
                )
            ).scalar_one()
            if row.value != old:
                raise ValueError("封装凭据已更新")
            row.value = new
            row.updated_at = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        db.add(
            AuditLog(
                actor="scheduler",
                object_id=run.id,
                operation="recording.envelope." + new["state"].lower(),
                changes=new,
            )
        )


async def _generate(
    database: Database, folder: Path, run: RecordingRun, manifest: dict[str, Any]
) -> tuple[Seal, bytes]:
    stop = Event()
    job = asyncio.create_task(asyncio.to_thread(encode, folder, run, manifest, stop))
    try:
        while not job.done():
            if not (await asyncio.wait({job}, timeout=1))[0]:
                async with database.session() as db:
                    if await recording_protected(db):
                        raise InterruptedError("录制优先")
        return job.result()
    finally:
        stop.set()
        await asyncio.gather(job, return_exceptions=True)


async def persist(database: Database, root: Path, rid: UUID, *, synthetic: bool = False) -> str:
    """只在空闲关场后保存。READY 表示封装已落盘，不能作为副本回收证明。"""
    async with database.session() as db:
        run, record = await _snapshot(db, rid, synthetic=synthetic)
    folder = root / rid.hex
    with media_directory(folder):
        manifest, videos, _ = await asyncio.to_thread(read_archive_manifest, folder, run)
        async with database.session() as db:
            await _registered(db, rid, videos)
        published, staged = await asyncio.to_thread(
            lambda: (os.path.lexists(folder / NAME), os.path.lexists(folder / _PENDING))
        )
        if record is None and (published or staged):
            raise ValueError("已有封装缺少独立凭据")
        if record and record["state"] == "PENDING" and published and not staged:
            # 目录已同步，进程在最终提交前退出。只按先前提交的外部凭据核验。
            await asyncio.to_thread(_validate, folder, run, record)
            await _save(database, run, videos, record, {**record, "state": "READY"})
            return "READY"
        if record and record["state"] in ("READY", "BLOCKED"):
            try:
                await asyncio.to_thread(_validate, folder, run, record)
                state = "READY"
            except (FileNotFoundError, ValueError, TypeError, KeyError):
                state = "BLOCKED"
            if state != record["state"]:
                await _save(database, run, videos, record, {**record, "state": state})
            return state
        seal, blob = await _generate(database, folder, run, manifest)
        pending = {"state": "PENDING", "bytes": len(blob), "seal": asdict(seal)}
        if record is None:
            await _save(database, run, videos, None, pending)
        elif record != pending:
            raise ValueError("未完成封装与重新计算的内容不符")
        async with database.session() as db:
            if await recording_protected(db):
                raise InterruptedError("录制优先")
        await asyncio.to_thread(_publish, folder, blob)
        await asyncio.to_thread(_validate, folder, run, pending)
        await _save(database, run, videos, pending, {**pending, "state": "READY"})
        return "READY"


def restore(folder: Path, run: RecordingRun, record: dict[str, Any], destination: Path) -> None:
    """按数据库独立凭据在空目录验证可恢复性，绝不读取原始分卷或 TS。"""
    if record["state"] != "READY":
        raise ValueError("封装尚未就绪")
    _blank(destination)
    if destination.is_relative_to(folder.resolve()):
        raise ValueError("禁止在原录制目录恢复")
    with media_directory(folder), TemporaryDirectory(dir=destination.parent) as tmp:
        seal, index = _validate(folder, run, record)
        proof = InputEvidence.from_metadata(index["input_capture"])
        videos = tuple(Video(**v) for v in index["videos"])
        if shutil.disk_usage(tmp).free < 5 * 1024**3 + sum(v.size for v in videos) + 5 * proof.size:
            raise ValueError("独立重建空间不足")
        bundle, output = Path(tmp) / "bundle", Path(tmp) / "output"
        bundle.mkdir()
        output.mkdir()
        for i, video in enumerate(videos):
            with (
                export_video(folder.parent, run.id, i, video.digest) as src,
                (bundle / video.name).open("xb") as dst,
            ):
                shutil.copyfileobj(src, dst, 1024**2)
        with media_directory(folder) as directory:
            fd = os.open(NAME, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
            with os.fdopen(fd, "rb") as stream:
                (bundle / NAME).write_bytes(stream.read(record["bytes"] + 1))
        rebuild(bundle, seal, output)
        # 仅交付已经完成整批核对的分卷及 TS，不覆盖已有文件。
        for path in (*proof.paths(output), *output.glob("spool-*.ts")):
            os.link(path, destination / path.name)


async def sweep(
    database: Database, root: Path, after: UUID | None = None, *, started_at: datetime | None = None
) -> UUID | None:
    """每次只处理一个运行。首次启用之前的历史不自动回填。"""
    async with database.session_factory.begin() as db:
        if await recording_protected(db):
            return after
        starts = dict(
            (
                await db.execute(
                    select(Setting.key, Setting.created_at).where(
                        Setting.key.in_([START, LONG_START])
                    )
                )
            ).all()
        )
        if START not in starts or LONG_START not in starts:
            for key in (START, LONG_START):
                if key not in starts:
                    await db.execute(
                        insert(Setting)
                        .values(
                            key=key,
                            value={"version": 1},
                            created_at=started_at or func.clock_timestamp(),
                        )
                        .on_conflict_do_nothing(index_elements=[Setting.key])
                    )
            return None
        info = RecordingRun.process_info
        query = (
            select(RecordingRun.id)
            .join(LiveSession, LiveSession.id == RecordingRun.session_id)
            .where(
                LiveSession.state == "CLOSED",
                LiveSession.ended_at >= starts[START],
                (LiveSession.ended_at >= starts[LONG_START])
                | (info["input_capture"]["size"] <= func.to_jsonb(_LEGACY_BYTES)),
                LiveSession.platform_state == "OFFLINE",
                visible("live", LiveSession.id),
                RecordingRun.state == "STOPPED",
                RecordingRun.ended_at.is_not(None),
                info["input_protocol"].astext == "FLV",
                info["continuous"].astext == "true",
                info["synthetic"].astext == "false",
                info["manifest"].astext == "manifest.json",
                ~select(Setting.id)
                .where(Setting.key == PLAN_PREFIX + cast(LiveSession.id, Text))
                .correlate(LiveSession)
                .exists(),
            )
        )
        if after:
            query = query.where(RecordingRun.id > after)
        rid = await db.scalar(query.order_by(RecordingRun.id).limit(1))
    if rid:
        try:
            await persist(database, root, rid)
        except InterruptedError:
            return after
        except (ValueError, KeyError, OSError, TypeError) as exc:
            logger.warning("封装保留原件 run=%s error=%s", rid, type(exc).__name__)
    return rid


async def watch_envelopes(database: Database, root: Path) -> None:
    started_at = datetime.now(UTC)
    cursor = None
    while True:
        try:
            cursor = await sweep(database, root, cursor, started_at=started_at)
        except Exception as exc:
            logger.warning("关场封装检查暂停 error=%s", type(exc).__name__)
        await asyncio.sleep(30 if cursor else 120)
