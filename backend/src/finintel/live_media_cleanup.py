"""直播记录删除后的录像文件清理。"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
import time
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import datetime
from itertools import batched
from pathlib import Path, PurePosixPath
from uuid import UUID

from sqlalchemy import Select, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    RecordingLease,
    RecordingRun,
    Setting,
    Task,
    TranscriptSegment,
)
from finintel.db.session import Database
from finintel.heartbeat import count_activity
from finintel.recording.access import lock_fd, media_directory
from finintel.recording.retirement import (
    DIRECTORIES,
    LIVE_DELETE_PREFIX,
    recording_files_retired,
    valid_delete_plan,
)

logger = logging.getLogger(__name__)

# 仅在本次调度进程中复用成功核验的清单。重启、接回再删或到期都要重新核验。
RECHECK_SECONDS = 900
type CleanupChecks = dict[tuple[UUID, datetime, tuple[str, ...]], float]


class LiveMediaCleanupBlocked(RuntimeError):
    """录音仍受保护，不能进入物理删除阶段。"""


@dataclass(frozen=True, slots=True)
class LiveMediaCleanupPlan:
    session_id: UUID
    run_directories: tuple[str, ...]
    deleting_blobs: tuple[UUID, ...]
    deleting_paths: tuple[str, ...]
    retained_paths: tuple[str, ...]


def _run_prefixes(run_ids: list[UUID]) -> list[str]:
    return [f"{run_id.hex}/%" for run_id in run_ids]


async def _recording_query(
    db: AsyncSession, live: LiveSession
) -> Select[MediaArtifact, MediaBlob] | None:
    run_ids = list(
        await db.scalars(
            select(RecordingRun.id)
            .where(RecordingRun.session_id == live.id)
            .order_by(RecordingRun.id)
        )
    )
    if not run_ids:
        return None
    segment_artifacts = select(MediaSegment.artifact_id).where(MediaSegment.run_id.in_(run_ids))
    prefixes = _run_prefixes(run_ids)
    return (
        select(MediaArtifact, MediaBlob)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(
            MediaArtifact.content_id == live.content_id,
            or_(
                MediaArtifact.id.in_(segment_artifacts),
                *(MediaBlob.relative_path.like(prefix) for prefix in prefixes),
            ),
        )
    )


async def _recording_rows(
    db: AsyncSession,
    live: LiveSession,
    *,
    lock: bool = False,
) -> list[tuple[MediaArtifact, MediaBlob]]:
    statement = await _recording_query(db, live)
    if statement is None:
        return []
    statement = statement.order_by(MediaArtifact.id)
    if lock:
        statement = statement.with_for_update()
    return [(artifact, blob) for artifact, blob in (await db.execute(statement)).all()]


async def missing_asr_protection(db: AsyncSession, live: LiveSession, ids: list[UUID]) -> bool:
    """旧任务可能漏建 hold。仅接受同一音频和时间范围已落稿或用户明确放弃。"""
    if not ids:
        return False
    pending = {str(key) for key in ids}
    failures = (
        await db.execute(
            select(Task.id, Task.input_manifest).where(
                Task.content_id == live.content_id,
                Task.kind == "live_segment.asr",
                Task.state == "FAILED",
            )
        )
    ).all()
    if not failures:
        return False
    decisions = await db.scalars(
        select(AuditLog.changes).where(
            AuditLog.object_id == live.id,
            AuditLog.actor == "local",
            AuditLog.operation == "live.failed_asr_abandoned",
        )
    )
    waived = {
        i
        for d in decisions
        if d.get("reason") == "delete_confirmed" and isinstance(d.get("task_ids"), list)
        for i in d["task_ids"]
        if isinstance(i, str)
    }
    for task_id, manifest in failures:
        if str(task_id) in waived:
            continue
        spec = manifest.get("semantic_inputs")
        if not isinstance(spec, dict) or spec.get("artifact_id") not in pending:
            continue
        audio = spec.get("audio")
        if not isinstance(audio, dict) or not all(
            type(v) is int
            for v in (spec.get("sequence_no"), audio.get("start_ms"), audio.get("end_ms"))
        ):
            return True
        if not await db.scalar(
            select(TranscriptSegment.id).where(
                TranscriptSegment.content_id == live.content_id,
                TranscriptSegment.artifact_id == UUID(spec["artifact_id"]),
                TranscriptSegment.part_no == 1,
                TranscriptSegment.sequence_no == spec["sequence_no"],
                TranscriptSegment.start_ms == audio["start_ms"],
                TranscriptSegment.end_ms == audio["end_ms"],
            )
        ):
            return True
    return False


async def recording_media_delete_blocker(db: AsyncSession, live: LiveSession) -> str | None:
    """检查会阻止删除本场录像的锁定、hold 和隔离状态。"""
    statement = await _recording_query(db, live)
    if statement is None:
        return None
    # 本场可能有数千条引用。只读保护不加载文件元数据，也不将全部 UUID 回传 SQL。
    active = (
        statement.with_only_columns(MediaArtifact.id, MediaArtifact.pinned, MediaBlob.state)
        .where(MediaArtifact.released_at.is_(None))
        .cte()
    )
    hold = (
        select(MediaHold.id)
        .join(active, active.c.id == MediaHold.artifact_id)
        .where(MediaHold.released_at.is_(None))
        .exists()
    )
    pinned, held, isolated, active_ids = (
        await db.execute(
            select(
                func.bool_or(active.c.pinned),
                hold,
                func.bool_or(active.c.state == "quarantined"),
                func.array_agg(active.c.id),
            )
        )
    ).one()
    if pinned:
        return "本场有已锁定的录像，请先解除媒体锁定后再删除。"
    if held:
        return "本场录像仍被播放、转写或导出使用，请稍后再删除。"
    if await missing_asr_protection(db, live, active_ids or []):
        return "本场还有转写失败的原始音频，请先核对转写和媒体保护记录。"
    if isolated:
        return "本场录像处于隔离保护状态，无法直接删除。"
    return None


async def prepare_live_media_cleanup(
    db: AsyncSession, live: LiveSession
) -> LiveMediaCleanupPlan | None:
    """在当前事务中释放录像引用，并为无其他引用的 Blob 标记 deleting。"""
    if await db.scalar(
        select(RecordingRun.id)
        .where(
            RecordingRun.session_id == live.id,
            or_(
                RecordingRun.ended_at.is_(None),
                RecordingRun.process_info["deferred_archive"].astext.is_not(None),
            ),
        )
        .limit(1)
    ):
        raise LiveMediaCleanupBlocked("本场录像仍在独立封存，请等待完成后再删除。")
    run_ids = list(
        await db.scalars(
            select(RecordingRun.id)
            .where(RecordingRun.session_id == live.id)
            .order_by(RecordingRun.id)
        )
    )
    if not run_ids:
        return None
    rows = await _recording_rows(db, live, lock=True)
    active = [(artifact, blob) for artifact, blob in rows if artifact.released_at is None]
    if any(artifact.pinned for artifact, _ in active):
        raise LiveMediaCleanupBlocked("本场有已锁定的录像，请先解除媒体锁定后再删除。")
    active_ids = [artifact.id for artifact, _ in active]
    if active_ids and await db.scalar(
        select(MediaHold.id)
        .where(MediaHold.artifact_id.in_(active_ids), MediaHold.released_at.is_(None))
        .limit(1)
    ):
        raise LiveMediaCleanupBlocked("本场录像仍被播放、转写或导出使用，请稍后再删除。")
    if await missing_asr_protection(db, live, active_ids):
        raise LiveMediaCleanupBlocked("本场还有转写失败的原始音频，请先核对转写和媒体保护记录。")
    if any(blob.state == "quarantined" for _, blob in active):
        raise LiveMediaCleanupBlocked("本场录像处于隔离保护状态，无法直接删除。")

    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    for artifact, _ in active:
        artifact.released_at = now
    await db.flush()

    selected_blobs = {b.id: b for _, b in rows if b.state in ("ready", "deleting")}
    # 已按原顺序锁定文件。批量复核所有内容的共享引用，避免每段单发一次查询。
    for ids in batched(selected_blobs, 1000):
        remaining = set(
            await db.scalars(
                select(MediaArtifact.blob_id).where(
                    MediaArtifact.blob_id.in_(ids), MediaArtifact.released_at.is_(None)
                )
            )
        )
        for blob_id in ids:
            if blob_id not in remaining:
                selected_blobs[blob_id].state = "deleting"
    await db.flush()

    return await _file_plan(db, live.id, run_ids)


async def _file_plan(
    db: AsyncSession, session_id: UUID, run_ids: list[UUID]
) -> LiveMediaCleanupPlan:
    """计划生成和中断重试用相同的目录并集。仍有引用或处于隔离的文件必须保留。"""
    in_directory = or_(*(MediaBlob.relative_path.like(prefix) for prefix in _run_prefixes(run_ids)))
    segment_blobs = (
        select(MediaArtifact.blob_id)
        .join(MediaSegment, MediaSegment.artifact_id == MediaArtifact.id)
        .where(MediaSegment.run_id.in_(run_ids))
    )
    referenced = (
        select(MediaArtifact.id)
        .where(MediaArtifact.blob_id == MediaBlob.id, MediaArtifact.released_at.is_(None))
        .exists()
    )
    rows = await db.execute(
        select(MediaBlob, referenced)
        .where(or_(in_directory, MediaBlob.id.in_(segment_blobs)))
        .order_by(MediaBlob.id)
    )
    deleting, retained = [], []
    for blob, used in rows:
        if used or blob.state in ("ready", "quarantined", "missing"):
            retained.append(blob.relative_path)
        elif blob.state == "deleting":
            deleting.append(blob)
    return LiveMediaCleanupPlan(
        session_id=session_id,
        run_directories=tuple(run_id.hex for run_id in run_ids),
        deleting_blobs=tuple(blob.id for blob in deleting),
        deleting_paths=tuple(blob.relative_path for blob in deleting),
        retained_paths=tuple(retained),
    )


async def _pending_plan(
    database: Database,
    session_id: UUID,
    run_directories: tuple[str, ...],
) -> LiveMediaCleanupPlan | None:
    if not run_directories:
        return None
    run_ids = [UUID(directory) for directory in run_directories]
    async with database.session() as db:
        # 清理前复核本场每个目录的归属和当前状态。错误清单整份拒绝，不做部分清理。
        count = await db.scalar(
            select(func.count())
            .select_from(RecordingRun)
            .where(
                RecordingRun.id.in_(run_ids),
                RecordingRun.session_id == session_id,
                recording_files_retired(),
                RecordingRun.state.not_in(("STARTING", "RECORDING", "RECONNECT_WAIT", "STOPPING")),
                RecordingRun.process_info["deferred_archive"].astext.is_(None),
                ~select(RecordingLease.id)
                .where(
                    RecordingLease.session_id == session_id,
                    RecordingLease.fence == RecordingRun.fence,
                    RecordingLease.expires_at > func.clock_timestamp(),
                )
                .exists(),
            )
        )
        if count != len(run_ids):
            return None
        return await _file_plan(db, session_id, run_ids)


def _safe_path(root: Path, relative: str) -> Path:
    pure = PurePosixPath(relative)
    if pure.is_absolute() or not pure.parts or any(part in ("", ".", "..") for part in pure.parts):
        raise OSError("媒体相对路径无效")
    current = root
    for part in pure.parts:
        current = current / part
        if current.is_symlink():
            raise OSError("媒体路径包含符号链接")
    return current


def _prune(path: Path, retained: set[Path]) -> bool:
    if path.is_symlink():
        raise OSError("录制目录包含符号链接")
    if path.is_dir():
        changed = False
        for child in path.iterdir():
            changed = _prune(child, retained) or changed
        try:
            path.rmdir()
            changed = True
        except OSError as error:
            if error.errno in (errno.ENOTEMPTY, errno.EEXIST):
                return changed
            if not path.exists():
                changed = True
                return changed
            raise error
        return changed
    if path not in retained:
        path.unlink(missing_ok=True)
        return True
    return False


def _remove_plan_files(media_root: Path, plan: LiveMediaCleanupPlan) -> bool:
    root = media_root.resolve(strict=False)
    with ExitStack() as locks:
        # 先取得本场全部目录的独占锁，任一冲突都不开始删除。
        for name in sorted(set(plan.run_directories)):
            path = _safe_path(root, name)
            if os.path.lexists(path):
                locks.enter_context(media_directory(path, exclusive=True))
        return _remove_locked(root, plan)


def _remove_locked(root: Path, plan: LiveMediaCleanupPlan) -> bool:
    changed = False
    for relative in plan.deleting_paths:
        path = _safe_path(root, relative)
        if path.is_file():
            # 音频按内容共享，按文件锁定，不能阻塞同分片目录下其他博主的音频。
            fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(fd, "rb"):
                lock_fd(fd, exclusive=True)
                if not os.path.samestat(os.fstat(fd), path.stat(follow_symlinks=False)):
                    raise OSError("待清理媒体身份变化")
                path.unlink()
                changed = True
    retained = {_safe_path(root, relative) for relative in plan.retained_paths}
    for directory in plan.run_directories:
        path = _safe_path(root, directory)
        if not os.path.lexists(path):
            continue
        if path.is_symlink() or not path.is_dir():
            raise OSError("录制目录类型异常")
        changed = _prune(path, retained) or changed
    return changed or bool(plan.deleting_blobs)


async def _finish_plan(database: Database, plan: LiveMediaCleanupPlan) -> int:
    async with database.session() as db, db.begin():
        if not plan.deleting_blobs:
            return 0
        blobs = list(
            await db.scalars(
                select(MediaBlob)
                .where(MediaBlob.id.in_(plan.deleting_blobs), MediaBlob.state == "deleting")
                .with_for_update()
            )
        )
        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        for blob in blobs:
            blob.state = "deleted"
            blob.deleted_at = now
        if blobs:
            db.add(
                AuditLog(
                    actor="local",
                    operation="delete_live_media_files",
                    object_id=plan.session_id,
                    changes={
                        "blob_count": len(blobs),
                        "run_directory_count": len(plan.run_directories),
                    },
                )
            )
        return len(blobs)


async def _pending_directories(database: Database) -> set[str]:
    """与 _file_plan 一致，同时覆盖文件实际目录和引用这个文件的跨目录分片。"""
    query = (
        select(func.split_part(MediaBlob.relative_path, "/", 1), MediaSegment.run_id)
        .select_from(MediaBlob)
        .outerjoin(MediaArtifact, MediaArtifact.blob_id == MediaBlob.id)
        .outerjoin(MediaSegment, MediaSegment.artifact_id == MediaArtifact.id)
        .where(MediaBlob.state == "deleting")
        .distinct()
    )
    directories: set[str] = set()
    async with database.session() as db:
        for prefix, run_id in await db.execute(query):
            directories.add(prefix)
            if run_id is not None:
                directories.add(run_id.hex)
    return directories


def _directories_missing(root: Path, directories: tuple[str, ...]) -> bool:
    for directory in directories:
        try:
            (root / directory).lstat()
        except FileNotFoundError:
            continue
        return False  # 包括断开的符号链接，交给原来的严格检查。
    return True


async def resume_live_media_cleanup(
    database: Database, media_root: Path, *, checked: CleanupChecks | None = None
) -> int:
    """完成已标记 deleting 的直播录像清理；供调度器重试。"""
    async with database.session() as db:
        markers = list(
            (
                await db.execute(
                    select(Setting.key, Setting.updated_at, Setting.value).where(
                        Setting.key.like(LIVE_DELETE_PREFIX + "%"), valid_delete_plan()
                    )
                )
            ).all()
        )
    completed = 0
    now = time.monotonic()
    current: CleanupChecks = {}
    pending: set[str] | None = None
    for key, updated_at, value in markers:
        try:
            session_id = UUID(key.removeprefix(LIVE_DELETE_PREFIX))
        except ValueError:
            continue
        if key != LIVE_DELETE_PREFIX + str(session_id):
            continue
        run_directories = tuple(value[DIRECTORIES])
        if not run_directories:
            continue
        version = (session_id, updated_at, run_directories)
        if checked is not None and checked.get(version, 0) > now:
            current[version] = checked[version]
            count_activity("cleanup.cached")
            continue
        if pending is None:
            pending = await _pending_directories(database)
        try:
            if not pending.isdisjoint(run_directories) or not await asyncio.to_thread(
                _directories_missing, media_root, run_directories
            ):
                count_activity("cleanup.plans")
                plan = await _pending_plan(database, session_id, run_directories)
                if plan is None:
                    continue
                if await asyncio.to_thread(_remove_plan_files, media_root, plan):
                    completed += await _finish_plan(database, plan)
            if checked is not None:
                current[version] = time.monotonic() + RECHECK_SECONDS
        except OSError as error:
            count_activity("cleanup.file_errors")
            logger.warning(
                "直播录像文件清理待重试 session=%s error=%s", session_id, type(error).__name__
            )
    if checked is not None:
        checked.clear()
        checked.update(current)
    return completed


__all__ = [
    "CleanupChecks",
    "LiveMediaCleanupBlocked",
    "LiveMediaCleanupPlan",
    "prepare_live_media_cleanup",
    "recording_media_delete_blocker",
    "resume_live_media_cleanup",
]
