"""直播记录删除后的录像文件清理。"""

from __future__ import annotations

import asyncio
import errno
import logging
import os
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from uuid import UUID

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.db.models import (
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    RecordingRun,
    Setting,
)
from finintel.db.session import Database

logger = logging.getLogger(__name__)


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


async def _recording_rows(
    db: AsyncSession,
    live: LiveSession,
    *,
    lock: bool = False,
) -> list[tuple[MediaArtifact, MediaBlob]]:
    run_ids = list(
        await db.scalars(
            select(RecordingRun.id)
            .where(RecordingRun.session_id == live.id)
            .order_by(RecordingRun.id)
        )
    )
    if not run_ids:
        return []
    segment_artifacts = select(MediaSegment.artifact_id).where(MediaSegment.run_id.in_(run_ids))
    prefixes = _run_prefixes(run_ids)
    statement = (
        select(MediaArtifact, MediaBlob)
        .join(MediaBlob, MediaBlob.id == MediaArtifact.blob_id)
        .where(
            MediaArtifact.content_id == live.content_id,
            or_(
                MediaArtifact.id.in_(segment_artifacts),
                *(MediaBlob.relative_path.like(prefix) for prefix in prefixes),
            ),
        )
        .order_by(MediaArtifact.id)
    )
    if lock:
        statement = statement.with_for_update()
    return [(artifact, blob) for artifact, blob in (await db.execute(statement)).all()]


async def recording_media_delete_blocker(db: AsyncSession, live: LiveSession) -> str | None:
    """检查会阻止删除本场录像的锁定、hold 和隔离状态。"""
    rows = await _recording_rows(db, live)
    active = [(artifact, blob) for artifact, blob in rows if artifact.released_at is None]
    if any(artifact.pinned for artifact, _ in active):
        return "本场有已锁定的录像，请先解除媒体锁定后再删除。"
    active_ids = [artifact.id for artifact, _ in active]
    if active_ids and await db.scalar(
        select(MediaHold.id)
        .where(MediaHold.artifact_id.in_(active_ids), MediaHold.released_at.is_(None))
        .limit(1)
    ):
        return "本场录像仍被播放、转写或导出使用，请稍后再删除。"
    if any(blob.state == "quarantined" for _, blob in active):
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
            RecordingRun.process_info["deferred_archive"].astext.is_not(None),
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
    if any(blob.state == "quarantined" for _, blob in active):
        raise LiveMediaCleanupBlocked("本场录像处于隔离保护状态，无法直接删除。")

    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
    for artifact, _ in active:
        artifact.released_at = now
    await db.flush()

    selected_blobs = {blob.id: blob for _, blob in rows}
    for blob in selected_blobs.values():
        if blob.state not in ("ready", "deleting"):
            continue
        remaining = await db.scalar(
            select(MediaArtifact.id)
            .where(MediaArtifact.blob_id == blob.id, MediaArtifact.released_at.is_(None))
            .limit(1)
        )
        if remaining is None:
            blob.state = "deleting"
    await db.flush()

    prefixes = _run_prefixes(run_ids)
    deleting = list(
        await db.scalars(
            select(MediaBlob)
            .where(
                MediaBlob.state == "deleting",
                *(MediaBlob.relative_path.like(prefix) for prefix in prefixes),
            )
            .order_by(MediaBlob.id)
        )
    )
    retained = list(
        await db.scalars(
            select(MediaBlob.relative_path)
            .where(
                MediaBlob.state == "ready",
                *(MediaBlob.relative_path.like(prefix) for prefix in prefixes),
            )
            .order_by(MediaBlob.relative_path)
        )
    )
    return LiveMediaCleanupPlan(
        session_id=live.id,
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
    async with database.session() as db:
        if await db.get(LiveSession, session_id) is None:
            return None
        run_ids = [UUID(directory) for directory in run_directories]
        if not run_ids:
            return None
        prefixes = _run_prefixes(run_ids)
        segment_artifacts = select(MediaSegment.artifact_id).where(MediaSegment.run_id.in_(run_ids))
        deleting = list(
            await db.scalars(
                select(MediaBlob)
                .where(
                    MediaBlob.state == "deleting",
                    or_(
                        *(MediaBlob.relative_path.like(prefix) for prefix in prefixes),
                        MediaBlob.id.in_(
                            select(MediaArtifact.blob_id).where(
                                MediaArtifact.id.in_(segment_artifacts)
                            )
                        ),
                    ),
                )
                .order_by(MediaBlob.id)
            )
        )
        retained = list(
            await db.scalars(
                select(MediaBlob.relative_path)
                .where(
                    MediaBlob.state == "ready",
                    *(MediaBlob.relative_path.like(prefix) for prefix in prefixes),
                )
                .order_by(MediaBlob.relative_path)
            )
        )
        return LiveMediaCleanupPlan(
            session_id=session_id,
            run_directories=tuple(run_id.hex for run_id in run_ids),
            deleting_blobs=tuple(blob.id for blob in deleting),
            deleting_paths=tuple(blob.relative_path for blob in deleting),
            retained_paths=tuple(retained),
        )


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
        path.unlink()
        return True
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
    changed = False
    for relative in plan.deleting_paths:
        path = _safe_path(root, relative)
        if path.is_file() or path.is_symlink():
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


async def resume_live_media_cleanup(database: Database, media_root: Path) -> int:
    """完成已标记 deleting 的直播录像清理；供调度器重试。"""
    async with database.session() as db:
        markers = list(
            (
                await db.execute(
                    select(Setting.key, Setting.value).where(
                        Setting.key.like("history.deleted.live.%")
                    )
                )
            ).all()
        )
    completed = 0
    for key, value in markers:
        if value.get("delete_recording_files") is not True:
            continue
        try:
            session_id = UUID(key.rsplit(".", 1)[1])
        except (ValueError, IndexError):
            continue
        stored = value.get("recording_run_directories")
        if not isinstance(stored, list) or not all(isinstance(item, str) for item in stored):
            continue
        try:
            run_directories = tuple(UUID(item).hex for item in stored)
        except ValueError:
            continue
        plan = await _pending_plan(database, session_id, run_directories)
        if plan is None:
            continue
        try:
            worked = await asyncio.to_thread(_remove_plan_files, media_root, plan)
            if worked:
                completed += await _finish_plan(database, plan)
        except OSError as error:
            logger.warning(
                "直播录像文件清理待重试 session=%s error=%s", session_id, type(error).__name__
            )
    return completed


__all__ = [
    "LiveMediaCleanupBlocked",
    "LiveMediaCleanupPlan",
    "prepare_live_media_cleanup",
    "recording_media_delete_blocker",
    "resume_live_media_cleanup",
]
