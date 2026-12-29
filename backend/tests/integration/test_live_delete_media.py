"""删除直播记录时清理本场录播文件的临时 PG17 回归。"""

import asyncio
import hashlib
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import create_live
from psycopg import AsyncConnection
from sqlalchemy import event, select

from finintel import live_media_cleanup
from finintel.db.models import (
    AuditLog,
    Content,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    RecordingLease,
    RecordingRun,
    Setting,
    Task,
    TaskAttempt,
)
from finintel.db.notifications import MEDIA_CLEANUP_CHANNEL, notify_media_cleanup
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media_cleanup import resume_live_media_cleanup
from finintel.live_read import build_live_router
from finintel.recording.dispatch import dispatchable
from finintel.runtime.api import build_task_router
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskRuntime
from finintel.timeline.closeout import pending_audio
from finintel.transcription.reading_layout_jobs import audio_drained

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]

ROOT = Path(__file__).resolve().parents[3]


async def _allow() -> None:
    pass


def _app(database: Database) -> FastAPI:
    config = load_runtime_config(ROOT)
    runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
    app = FastAPI()
    app.include_router(build_task_router(runtime, require_session=_allow, require_csrf=_allow))
    app.include_router(build_live_router(database, _allow))
    return app


async def _seed_recording(
    database: Database,
    media_root: Path,
    *,
    pinned: bool = False,
    shared: bool = False,
) -> tuple[UUID, UUID, UUID, UUID, Path]:
    creator, content, session = await create_live(database)
    run_id = uuid4()
    now = datetime.now(UTC)
    raw = f"video-{run_id.hex}".encode()
    relative = f"{run_id.hex}/video-000000.mkv"
    digest = hashlib.sha256(raw).hexdigest()
    async with database.session() as db, db.begin():
        live = await db.get(LiveSession, session)
        assert live
        live.state = "CLOSED"
        live.ended_at = now
        db.add(
            RecordingRun(
                id=run_id,
                session_id=session,
                run_no=1,
                fence=1,
                state="STOPPED",
                started_at=now,
                ended_at=now,
            )
        )
        blob = MediaBlob(
            sha256=digest,
            relative_path=relative,
            size_bytes=len(raw),
            mime_type="video/x-matroska",
            state="ready",
            sealed_at=now,
        )
        db.add(blob)
        await db.flush()
        artifact = MediaArtifact(
            content_id=content,
            blob_id=blob.id,
            kind="video",
            part_no=1,
            duration_ms=1000,
            retention_class="seven_days",
            pinned=pinned,
        )
        db.add(artifact)
        await db.flush()
        db.add(
            MediaSegment(
                run_id=run_id,
                artifact_id=artifact.id,
                track="video",
                sequence_no=0,
                start_ms=0,
                end_ms=1000,
                precision="PTS",
            )
        )
        if shared:
            _, other_content, _ = await create_live(database)
            db.add(
                MediaArtifact(
                    content_id=other_content,
                    blob_id=blob.id,
                    kind="video",
                    part_no=1,
                    duration_ms=1000,
                    retention_class="seven_days",
                )
            )
    folder = media_root / run_id.hex
    folder.mkdir(parents=True)
    (folder / "video-000000.mkv").write_bytes(raw)
    (folder / "spool-000000.ts").write_bytes(b"raw-spool")
    (folder / "rolling-000001.json").write_text("{}", encoding="utf-8")
    return creator, content, session, run_id, folder


async def _delete(app: FastAPI, session: UUID, *, abandon: bool = False) -> httpx.Response:
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://fixture"
    ) as client:
        return await client.delete(
            f"/live-sessions/{session}",
            params={"abandon_failed_asr": "true"} if abandon else None,
            headers={"If-Match": '"live-revision-0"'},
        )


async def _failed_asr_hold(database: Database, content: UUID) -> tuple[UUID, UUID]:
    now = datetime.now(UTC)
    async with database.session_factory.begin() as db:
        artifact = await db.scalar(
            select(MediaArtifact).where(
                MediaArtifact.content_id == content, MediaArtifact.released_at.is_(None)
            )
        )
        assert artifact
        task = Task(
            kind="live_segment.asr",
            content_id=content,
            state="FAILED",
            idempotency_key=f"failed-asr-{uuid4()}",
            input_manifest={},
            result_manifest={
                "failure": {
                    "code": "ASR_INPUT_INVALID",
                    "reason": "音频、任务输入或识别配置不可用",
                    "retryable": False,
                    "side_effect_state": "not_sent",
                }
            },
        )
        db.add(task)
        await db.flush()
        db.add(
            TaskAttempt(
                task_id=task.id,
                attempt_no=1,
                worker_id="fixture",
                fence=1,
                state="FAILED",
                started_at=now,
                ended_at=now,
                error={"code": "ASR_INPUT_INVALID"},
            )
        )
        hold = MediaHold(task_id=task.id, artifact_id=artifact.id, reason="asr")
        db.add(hold)
        await db.flush()
        return task.id, hold.id


def test_delete_live_queues_and_removes_recording_files(tmp_path: Path) -> None:
    asyncio.run(_delete_and_remove(tmp_path))


@pytest.mark.skipif(not os.getenv("M004_APP_SYNC_DSN"), reason="需要临时 PG17 监听连接")
def test_media_cleanup_commit_signal_and_warm_query_budget(tmp_path: Path) -> None:
    async def exercise() -> None:
        database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
        try:
            _, _, session, run_id, folder = await _seed_recording(database, tmp_path)
            # 分片来自共享库目录，不能只按文件前缀猜是否完成。
            async with database.session_factory.begin() as db:
                blob = await db.scalar(
                    select(MediaBlob).where(MediaBlob.relative_path.like(f"{run_id.hex}/%"))
                )
                assert blob
                blob.relative_path = f"{uuid4().hex}/shared.mkv"
            async with await AsyncConnection.connect(
                os.environ["M004_APP_SYNC_DSN"], autocommit=True
            ) as listener:
                await listener.execute(f"LISTEN {MEDIA_CLEANUP_CHANNEL}")
                async with database.session() as db:
                    await notify_media_cleanup(db)
                    await db.rollback()
                await listener.execute(f"NOTIFY {MEDIA_CLEANUP_CHANNEL}, 'after_rollback'")
                assert (await _delete(_app(database), session)).status_code == 204
                messages = [msg.payload async for msg in listener.notifies(timeout=2, stop_after=2)]
                assert messages == ["after_rollback", ""]
            checked: live_media_cleanup.CleanupChecks = {}
            # 模拟文件已移除、数据库尚未提交时进程中断。
            for file in folder.iterdir():
                file.unlink()
            folder.rmdir()
            assert await resume_live_media_cleanup(database, tmp_path, checked=checked) == 1
            statements: list[str] = []

            def count_sql(conn: object, cursor: object, sql: str, *args: object) -> None:
                statements.append(sql)

            event.listen(database.engine.sync_engine, "before_cursor_execute", count_sql)
            try:
                for _ in range(3):
                    assert await resume_live_media_cleanup(database, tmp_path, checked=checked) == 0
            finally:
                event.remove(database.engine.sync_engine, "before_cursor_execute", count_sql)
            assert len(statements) == 3
            assert all("settings" in sql and "media_blobs" not in sql for sql in statements)
        finally:
            await database.dispose()

    asyncio.run(exercise())


async def _delete_and_remove(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, content, session, run_id, folder = await _seed_recording(database, tmp_path)
        unrelated = tmp_path / "unrelated"
        unrelated.mkdir()
        (unrelated / "keep.bin").write_bytes(b"keep")
        response = await _delete(_app(database), session)
        assert response.status_code == 204
        async with database.session() as db:
            marker = await db.scalar(
                select(Setting).where(Setting.key == f"history.deleted.live.{session}")
            )
            assert marker
            assert marker.value["delete_recording_files"] is True
            assert marker.value["recording_run_directories"] == [run_id.hex]
            artifact = await db.scalar(
                select(MediaArtifact).where(MediaArtifact.content_id == content)
            )
            blob = await db.scalar(
                select(MediaBlob).where(MediaBlob.relative_path.like(f"{run_id.hex}/%"))
            )
            assert artifact
            assert artifact.released_at is not None
            assert blob
            assert blob.state == "deleting"
            assert await db.get(LiveSession, session)
            assert await db.get(Content, content)
        assert folder.is_dir()
        assert await resume_live_media_cleanup(database, tmp_path) == 1
        assert not folder.exists()
        assert (unrelated / "keep.bin").read_bytes() == b"keep"
        async with database.session() as db:
            stored = await db.get(MediaBlob, blob.id)
            assert stored
            assert stored.state == "deleted"
            audit = await db.scalar(
                select(AuditLog).where(
                    AuditLog.operation == "delete_live_media_files", AuditLog.object_id == session
                )
            )
            assert audit
        assert await resume_live_media_cleanup(database, tmp_path) == 0
        assert creator
    finally:
        await database.dispose()


def test_delete_requires_explicit_abandon_for_failed_asr_hold(tmp_path: Path) -> None:
    asyncio.run(_abandon_failed_asr(tmp_path))


async def _abandon_failed_asr(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session, run_id, folder = await _seed_recording(database, tmp_path)
        task_id, hold_id = await _failed_asr_hold(database, content)
        blocked = await _delete(_app(database), session)
        assert blocked.status_code == 409
        assert "确认放弃未转写内容" in blocked.json()["detail"]
        assert "重试转写" not in blocked.json()["detail"]
        async with database.session() as db:
            hold = await db.get(MediaHold, hold_id)
            assert hold
            assert hold.released_at is None
            assert (
                await db.scalar(
                    select(Setting.id).where(Setting.key == f"history.deleted.live.{session}")
                )
                is None
            )

        response = await _delete(_app(database), session, abandon=True)
        assert response.status_code == 204
        assert await resume_live_media_cleanup(database, tmp_path) == 1
        assert not folder.exists()
        async with database.session() as db:
            hold = await db.get(MediaHold, hold_id)
            task = await db.get(Task, task_id)
            assert hold
            assert hold.released_at is not None
            assert task
            assert task.state == "FAILED"
            abandoned = await db.scalar(
                select(AuditLog).where(
                    AuditLog.operation == "live.failed_asr_abandoned",
                    AuditLog.object_id == session,
                )
            )
            deleted = await db.scalar(
                select(AuditLog).where(
                    AuditLog.operation == "delete_live_record", AuditLog.object_id == session
                )
            )
            assert abandoned
            assert abandoned.changes["task_ids"] == [str(task_id)]
            assert deleted
            assert deleted.changes["failed_asr_abandoned"] == 1
        assert run_id
    finally:
        await database.dispose()


def test_abandon_delete_rolls_back_when_another_hold_remains(tmp_path: Path) -> None:
    asyncio.run(_abandon_rollback(tmp_path))


async def _abandon_rollback(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session, _, folder = await _seed_recording(database, tmp_path)
        _, hold_id = await _failed_asr_hold(database, content)
        async with database.session_factory.begin() as db:
            artifact = await db.scalar(
                select(MediaArtifact).where(MediaArtifact.content_id == content)
            )
            assert artifact
            backup = MediaHold(artifact_id=artifact.id, reason="backup")
            db.add(backup)
            await db.flush()
            backup_id = backup.id

        response = await _delete(_app(database), session, abandon=True)
        assert response.status_code == 409
        assert folder.is_dir()
        async with database.session() as db:
            failed_hold = await db.get(MediaHold, hold_id)
            backup_hold = await db.get(MediaHold, backup_id)
            assert failed_hold
            assert failed_hold.released_at is None
            assert backup_hold
            assert backup_hold.released_at is None
            assert (
                await db.scalar(
                    select(AuditLog.id).where(
                        AuditLog.operation == "live.failed_asr_abandoned",
                        AuditLog.object_id == session,
                    )
                )
                is None
            )
            assert (
                await db.scalar(
                    select(Setting.id).where(Setting.key == f"history.deleted.live.{session}")
                )
                is None
            )
    finally:
        await database.dispose()


def test_delete_keeps_shared_blob_and_removes_only_unreferenced_raw_files(tmp_path: Path) -> None:
    asyncio.run(_shared(tmp_path))


async def _shared(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, session, run_id, folder = await _seed_recording(database, tmp_path, shared=True)
        assert (await _delete(_app(database), session)).status_code == 204
        await resume_live_media_cleanup(database, tmp_path)
        assert (folder / "video-000000.mkv").is_file()
        assert not (folder / "spool-000000.ts").exists()
        async with database.session() as db:
            blob = await db.scalar(
                select(MediaBlob).where(MediaBlob.relative_path.like(f"{run_id.hex}/%"))
            )
            assert blob
            assert blob.state == "ready"
            active = list(
                await db.scalars(
                    select(MediaArtifact).where(
                        MediaArtifact.blob_id == blob.id, MediaArtifact.released_at.is_(None)
                    )
                )
            )
            assert len(active) == 1
    finally:
        await database.dispose()


def test_pinned_recording_blocks_delete(tmp_path: Path) -> None:
    asyncio.run(_pinned(tmp_path))


async def _pinned(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, session, run_id, folder = await _seed_recording(database, tmp_path, pinned=True)
        response = await _delete(_app(database), session)
        assert response.status_code == 409
        assert "已锁定" in response.json()["detail"]
        assert (folder / "video-000000.mkv").is_file()
        async with database.session() as db:
            blob = await db.scalar(
                select(MediaBlob).where(MediaBlob.relative_path.like(f"{run_id.hex}/%"))
            )
            assert blob
            assert blob.state == "ready"
            assert (
                await db.scalar(
                    select(Setting.id).where(Setting.key == f"history.deleted.live.{session}")
                )
                is None
            )
    finally:
        await database.dispose()


def test_failed_file_removal_is_retried_by_scheduler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    asyncio.run(_retry(tmp_path, monkeypatch))


async def _retry(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    original = live_media_cleanup._remove_plan_files
    calls = 0
    target_session: UUID | None = None

    def fail_once(root: Path, plan: live_media_cleanup.LiveMediaCleanupPlan) -> bool:
        nonlocal calls
        if plan.session_id != target_session:
            return original(root, plan)
        calls += 1
        if calls == 1:
            raise OSError("busy")
        return original(root, plan)

    monkeypatch.setattr(live_media_cleanup, "_remove_plan_files", fail_once)
    try:
        _, _, session, run_id, folder = await _seed_recording(database, tmp_path)
        target_session = session
        assert (await _delete(_app(database), session)).status_code == 204
        checked: live_media_cleanup.CleanupChecks = {}
        assert await resume_live_media_cleanup(database, tmp_path, checked=checked) == 0
        assert all(key[0] != session for key in checked)
        assert folder.is_dir()
        async with database.session() as db:
            blob = await db.scalar(
                select(MediaBlob).where(MediaBlob.relative_path.like(f"{run_id.hex}/%"))
            )
            assert blob
            assert blob.state == "deleting"
        assert await resume_live_media_cleanup(database, tmp_path, checked=checked) == 1
        assert any(key[0] == session for key in checked)
        assert await resume_live_media_cleanup(database, tmp_path, checked=checked) == 0
        assert calls == 2
        assert not folder.exists()
        async with database.session() as db:
            stored = await db.get(MediaBlob, blob.id)
            assert stored
            assert stored.state == "deleted"
    finally:
        await database.dispose()


def test_legacy_hide_only_marker_does_not_delete_media(tmp_path: Path) -> None:
    asyncio.run(_legacy(tmp_path))


async def _legacy(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, session, run_id, folder = await _seed_recording(database, tmp_path)
        async with database.session() as db, db.begin():
            db.add(
                Setting(
                    key=f"history.deleted.live.{session}",
                    value={"revision": 0},
                )
            )
        assert await resume_live_media_cleanup(database, tmp_path) == 0
        assert (folder / "video-000000.mkv").is_file()
        async with database.session() as db:
            blob = await db.scalar(
                select(MediaBlob).where(MediaBlob.relative_path.like(f"{run_id.hex}/%"))
            )
            assert blob
            assert blob.state == "ready"
    finally:
        await database.dispose()


def test_old_delete_marker_does_not_remove_a_later_reconnected_run(tmp_path: Path) -> None:
    asyncio.run(_later_run(tmp_path))


async def _later_run(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, session, old_run, old_folder = await _seed_recording(database, tmp_path)
        now = datetime.now(UTC)
        async with database.session() as db, db.begin():
            live = await db.get(LiveSession, session)
            assert live
            live.state = "INTERRUPTED"
            live.ended_at = now
            previous = await db.get(RecordingRun, old_run)
            assert previous
            previous.process_info = {
                "continuous": True,
                "audio_batches": 1,
                "manifest_sha256": "a" * 64,
            }
        assert (await _delete(_app(database), session)).status_code == 204
        eligible = select(RecordingRun.id).where(dispatchable((session,)))
        async with database.session() as db:
            live = await db.get(LiveSession, session)
            assert live
            # 删除计划已经提交，即使物理目录还在，也不能再次派发或把空集当成已排空。
            assert await db.scalar(eligible) is None
            assert await db.scalar(pending_audio(session)) is None
            assert not await audio_drained(db, live, {old_run: "a" * 64})
        new_run = uuid4()
        new_folder = tmp_path / new_run.hex
        new_folder.mkdir()
        (new_folder / "video-000000.mkv").write_bytes(b"new-recording")
        async with database.session() as db, db.begin():
            live = await db.get(LiveSession, session)
            assert live
            live.state = "ACTIVE"
            live.ended_at = None
            db.add(
                RecordingRun(
                    id=new_run,
                    session_id=session,
                    run_no=2,
                    fence=2,
                    state="STOPPED",
                    started_at=now,
                    ended_at=now,
                    process_info={
                        "continuous": True,
                        "audio_batches": 1,
                        "manifest_sha256": "b" * 64,
                        "audio_dispatch_complete": True,
                        "audio_dispatch_sha256": "a" * 64,
                    },
                )
            )
        assert await resume_live_media_cleanup(database, tmp_path) == 1
        assert not old_folder.exists()
        assert (new_folder / "video-000000.mkv").read_bytes() == b"new-recording"
        async with database.session() as db:
            stored = await db.scalar(
                select(MediaBlob).where(MediaBlob.relative_path.like(f"{old_run.hex}/%"))
            )
            assert stored
            assert stored.state == "deleted"
            live = await db.get(LiveSession, session)
            current = await db.get(RecordingRun, new_run)
            assert live
            assert current
            assert list(await db.scalars(eligible)) == [new_run]
            live.state, live.platform_state, live.ended_at = "CLOSED", "OFFLINE", datetime.now(UTC)
            await db.flush()
            assert await db.scalar(pending_audio(session)) == new_run
            assert not await audio_drained(db, live, {new_run: "b" * 64})
            current.process_info = {**current.process_info, "audio_dispatch_sha256": "b" * 64}
            await db.flush()
            assert await db.scalar(pending_audio(session)) is None
            assert not await audio_drained(db, live, {})
            assert not await audio_drained(db, live, {new_run: "a" * 64})
            assert await audio_drained(db, live, {new_run: "b" * 64})
    finally:
        await database.dispose()


def test_only_explicit_run_deletion_excludes_audio(tmp_path: Path) -> None:
    asyncio.run(_audio_deletion_boundaries(tmp_path))


async def _audio_deletion_boundaries(tmp_path: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, session, run_id, _ = await _seed_recording(database, tmp_path)
        eligible = select(RecordingRun.id).where(dispatchable((session,)))
        digest = "c" * 64
        plan = {"delete_recording_files": True, "recording_run_directories": [run_id.hex]}
        async with database.session() as db:
            live = await db.get(LiveSession, session)
            run = await db.get(RecordingRun, run_id)
            assert live
            assert run
            metadata = {"continuous": True, "audio_batches": 1, "manifest_sha256": digest}
            # 其他场的同名目录、纯隐藏、伪布尔和非数组都不是此次运行的删除凭据。
            db.add(Setting(key=f"history.deleted.live.{uuid4()}", value=plan))
            marker = Setting(key=f"history.deleted.live.{session}", value={})
            db.add(marker)
            for value in (
                {"revision": 0},
                {"delete_recording_files": True},
                {**plan, "delete_recording_files": "true"},
                {**plan, "delete_recording_files": 1},
                {**plan, "delete_recording_files": False},
                {**plan, "recording_run_directories": [uuid4().hex]},
                {**plan, "recording_run_directories": [run_id.hex, "bad"]},
                {**plan, "recording_run_directories": [run_id.hex, 123]},
                {**plan, "recording_run_directories": []},
                {**plan, "recording_run_directories": run_id.hex},
                {**plan, "recording_run_directories": {run_id.hex: True}},
            ):
                marker.value = value
                run.process_info = metadata
                await db.flush()
                assert await db.scalar(eligible) == run_id, value
                assert await db.scalar(pending_audio(session)) == run_id, value
                assert not await audio_drained(db, live, {run_id: digest}), value
                run.process_info = {
                    **metadata,
                    "audio_dispatch_complete": True,
                    "audio_dispatch_sha256": digest,
                }
                await db.flush()
                assert await audio_drained(db, live, {run_id: digest}), value

            marker.value = {**plan, "recording_run_directories": [uuid4().hex, run_id.hex]}
            await db.flush()
            assert await db.scalar(eligible) is None
            assert not await audio_drained(db, live, {run_id: digest})

            # 伪造与在录运行同名的旧计划也不能压制有效租约下的新音频。
            marker.value = plan
            now = datetime.now(UTC)
            live.state, live.ended_at = "ACTIVE", None
            run.state, run.ended_at = "RECORDING", None
            db.add(
                RecordingLease(
                    session_id=session,
                    account_id=live.account_id,
                    creator_id=live.creator_id,
                    owner_id=str(run_id),
                    fence=run.fence,
                    heartbeat_at=now,
                    expires_at=now + timedelta(minutes=1),
                )
            )
            await db.flush()
            assert await db.scalar(eligible) == run_id
            assert not await audio_drained(db, live, {run_id: digest})
    finally:
        await database.dispose()


def test_shared_recording_survives_reconnect_and_second_delete(tmp_path: Path) -> None:
    asyncio.run(_shared_reconnect(tmp_path))


async def _shared_reconnect(root: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, sid, old_id, folder = await _seed_recording(database, root, shared=True)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, sid)
            assert live
            live.state = "INTERRUPTED"
        assert (await _delete(_app(database), sid)).status_code == 204
        checked: live_media_cleanup.CleanupChecks = {}
        await resume_live_media_cleanup(database, root, checked=checked)
        shared = folder / "video-000000.mkv"
        original = shared.read_bytes()
        later = uuid4()
        (root / later.hex).mkdir()
        (root / later.hex / "video.mkv").write_bytes(b"new")
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, sid)
            assert live
            now = datetime.now(UTC)
            live.state, live.ended_at = "CLOSED", now
            db.add(
                RecordingRun(
                    id=later,
                    session_id=sid,
                    run_no=2,
                    fence=2,
                    state="STOPPED",
                    started_at=now,
                    ended_at=now,
                )
            )
        assert (await _delete(_app(database), sid)).status_code == 204
        async with database.session() as db:
            marker = await db.scalar(
                select(Setting).where(Setting.key == f"history.deleted.live.{sid}")
            )
            assert marker
            assert set(marker.value["recording_run_directories"]) == {
                old_id.hex,
                later.hex,
            }
        for _ in range(2):
            await resume_live_media_cleanup(database, root, checked=checked)
            assert shared.read_bytes() == original
            assert not (root / later.hex).exists()
    finally:
        await database.dispose()


def test_cleanup_rejects_wrong_session_active_or_malformed_plan(tmp_path: Path) -> None:
    asyncio.run(_wrong_plan(tmp_path))


async def _wrong_plan(root: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, sid, rid, folder = await _seed_recording(database, root)
        _, _, _, other, other_folder = await _seed_recording(database, root)
        key = f"history.deleted.live.{sid}"
        for dirs in (
            [rid.hex, other.hex],
            [str(rid)],
            [rid.hex, "bad"],
            [rid.hex, rid.hex],
            [rid.hex],
        ):
            async with database.session_factory.begin() as db:
                plan = await db.scalar(select(Setting).where(Setting.key == key))
                if plan is None:
                    plan = Setting(key=key)
                    db.add(plan)
                plan.value = {"delete_recording_files": True, "recording_run_directories": dirs}
                if dirs == [rid.hex]:
                    run = await db.get(RecordingRun, rid)
                    assert run
                    run.state, run.ended_at = "RECORDING", None
            await resume_live_media_cleanup(database, root)
            for path in (folder, other_folder):
                assert (path / "spool-000000.ts").read_bytes() == b"raw-spool"
    finally:
        await database.dispose()


def test_sql_and_worker_share_closeout_rules(tmp_path: Path) -> None:
    asyncio.run(_shared_rules(tmp_path))


async def _shared_rules(root: Path) -> None:
    from sqlalchemy import text

    from finintel.recording.audio_status import audio_dispatch_confirmed
    from finintel.recording.retirement import lock_retained_run
    from finintel.timeline.closeout import pending_text

    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, cid, sid, rid, _ = await _seed_recording(database, root)
        async with database.session() as db:
            run = await lock_retained_run(db, rid)
            live = await db.get(LiveSession, sid)
            assert run
            assert live
            async with database.session() as writer:
                await writer.execute(text("SET LOCAL lock_timeout='500ms'"))
                assert (
                    await writer.scalar(
                        select(LiveSession.id)
                        .where(LiveSession.id == sid)
                        .with_for_update(read=True, key_share=True)
                    )
                    == sid
                )
            info = {
                "audio_batches": 1,
                "manifest_sha256": "1",
                "audio_dispatch_sha256": "1",
                "audio_dispatch_complete": True,
            }
            for patch in (
                {"audio_dispatch_complete": "true"},
                {"audio_dispatch_complete": 1},
                {"audio_dispatch_complete": "bad"},
                {"manifest_sha256": 1},
                {"audio_dispatch_sha256": 1},
                {"manifest_sha256": "", "audio_dispatch_sha256": ""},
                {},
            ):
                run.process_info = {**info, **patch}
                await db.flush()
                confirmed = audio_dispatch_confirmed(run.process_info)
                assert (await db.scalar(pending_audio(sid)) is None) == confirmed
                assert await audio_drained(db, live, {rid: "1"}) == confirmed
            waiting = Task(
                kind="live_segment.asr",
                content_id=cid,
                state="WAITING_BUDGET",
                idempotency_key=str(uuid4()),
                input_manifest={},
                result_manifest={},
                control_reason="creator_summary_reserve",
            )
            db.add(waiting)
            for reason, side_effect, ready in (
                ("creator_summary_reserve", "", True),
                ("creator_summary_reserve", "submitted", False),
                ("creator_summary_reserve", "unknown", False),
                ("system_day_limit", "", False),
            ):
                waiting.control_reason = reason
                waiting.result_manifest = {"side_effect_state": side_effect}
                await db.flush()
                assert (await db.scalar(pending_text(cid)) is None) == ready
                assert await audio_drained(db, live, {rid: "1"}) == ready
    finally:
        await database.dispose()
