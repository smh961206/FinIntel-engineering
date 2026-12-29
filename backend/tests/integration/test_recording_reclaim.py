"""仅临时 PG17 和本次生成的媒体。验证先 TS、后原始分卷及隔离失败。"""

import asyncio
import hashlib
import multiprocessing
import os
import subprocess
import threading
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select

from finintel.db.models import (
    AuditLog,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaHold,
    MediaSegment,
    RecordingRun,
    Setting,
    Task,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media_cleanup import recording_media_delete_blocker
from finintel.live_read import detail_query
from finintel.recording import reclaim
from finintel.recording.access import export_video
from finintel.recording.archive_check import check_run
from finintel.recording.cleanup_preview import cleanup_preview
from finintel.recording.input_journal import InputEvidence, input_name, verify_input
from finintel.recording.lease import Video
from finintel.recording.reclaim import advance, prepare, preview_isolated
from finintel.recording.reclaim_status import PLAN_PREFIX
from finintel.recording.replicas import Replica, _archive, _remux, rebuild
from finintel.recording.rolling import publish_manifest, sealed_digest

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@pytest.mark.parametrize("container", ["flv", "mp4", "mpegts"])
def test_reclaim(tmp_path: Path, container: str) -> None:
    asyncio.run(_exercise(tmp_path.resolve(), container))


def test_exact_remux_missing_audio_packet(tmp_path: Path) -> None:
    """旧样本能精确重建，但裁掉了负时间戳的首个 AAC 包。"""
    asyncio.run(_exercise(tmp_path.resolve(), "flv", priming=True))


def _exit_after_file(root: Path, sid: UUID, remove: bool) -> None:
    """只在本次合成样本的独立进程内，文件落盘后不执行事务收尾。"""
    move = reclaim._move

    def interrupted(folder: Path, file: Replica, clearing: bool) -> None:
        assert folder.parent == root
        assert file.kind == "ts"
        assert clearing == remove
        move(folder, file, clearing)
        os._exit(42 if remove else 41)

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    with patch.object(reclaim, "_move", interrupted):
        asyncio.run(advance(database, root, sid))


async def _interrupt(database: Database, root: Path, sid: UUID, ts: Path, *, remove: bool) -> None:
    child = multiprocessing.get_context("spawn").Process(
        target=_exit_after_file, args=(root, sid, remove)
    )
    child.start()
    try:
        await asyncio.to_thread(child.join, 30)
        assert child.exitcode == (42 if remove else 41)
    finally:
        if child.is_alive():
            child.kill()
            child.join()
        child.close()
    assert not await asyncio.to_thread(ts.exists)
    stage = ts.with_name(".reclaim-" + ts.name)
    assert await asyncio.to_thread(stage.exists) is not remove
    async with database.session() as db:
        plan = await db.scalar(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))
        assert plan
        assert plan["status"] == ("STAGED" if remove else "PLANNED")
        assert plan["next"] == 0
        assert plan["released_bytes"] == 0
        assert not await db.scalar(
            select(AuditLog.id).where(
                AuditLog.object_id == sid, AuditLog.operation == "recording.reclaim.released"
            )
        )
        row = (await db.execute(detail_query(sid))).mappings().one()
        assert row["released_bytes"] is None


async def _late_hold(
    database: Database, root: Path, sid: UUID, artifact: UUID, reason: str
) -> None:
    """首轮检查通过后，另一数据库事务在文件核验期间新增使用保护。"""
    checked = asyncio.Event()
    resume = threading.Event()
    loop = asyncio.get_running_loop()

    def pause(folder: Path, run: RecordingRun) -> tuple[dict[str, Any], tuple[Video, ...]]:
        verified = _archive(folder, run)
        loop.call_soon_threadsafe(checked.set)
        assert resume.wait(10)
        return verified

    hold = MediaHold(artifact_id=artifact, reason=reason)
    with patch.object(reclaim, "_archive", pause):
        execution = asyncio.create_task(advance(database, root, sid))
        try:
            await asyncio.wait_for(checked.wait(), timeout=10)
            async with database.session_factory.begin() as db:
                db.add(hold)
        finally:
            resume.set()
            with pytest.raises(ValueError, match="播放、转写或导出"):
                await execution
    async with database.session_factory.begin() as db:
        (await db.get_one(MediaHold, hold.id)).released_at = datetime.now(UTC)


async def _exercise(root: Path, container: str, *, priming: bool = False) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, sid = await create_live(database)
        _, other, second = await create_live(database)
        rid = uuid4()
        lock = uuid4().hex
        now = datetime.now(UTC)
        folder = root / rid.hex
        folder.mkdir()
        protected = root / second.hex
        protected.mkdir()
        sentinel = protected / "spool-000000.ts"
        sentinel.write_bytes(b"other creator")
        mkv = folder / "video-000000.mkv"
        source_path = mkv if priming else root / "complete.ts"
        duration = 4000 if priming else 4064
        await asyncio.to_thread(
            subprocess.run,
            [
                "ffmpeg",
                "-v",
                "error",
                "-nostdin",
                "-f",
                "lavfi",
                "-i",
                "testsrc2=size=160x90:rate=5:duration=4",
                "-f",
                "lavfi",
                "-i",
                "sine=sample_rate=16000:duration=4",
                "-c:v",
                "libx264",
                "-threads",
                "1",
                "-bf",
                "0",
                "-c:a",
                "aac",
                str(source_path),
            ],
            check=True,
            timeout=15,
        )
        if not priming:
            await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg",
                    "-nostdin",
                    "-v",
                    "error",
                    "-i",
                    str(source_path),
                    "-c",
                    "copy",
                    str(mkv),
                ],
                check=True,
                timeout=15,
            )
        ts = folder / "spool-000000.ts"
        raw = folder / input_name(container)
        _remux(mkv, ts, "mpegts", 0, duration)
        _remux(mkv, raw, container, 0, duration)
        source = raw.read_bytes()
        raw.write_bytes(source[:1000])
        part = folder / "capture-input-000001.part"
        part.write_bytes(source[1000:])
        identity = {"run": str(rid), "session": str(sid), "fence": 1}
        original = {
            "name": raw.name,
            **({"format": container} if container != "flv" else {}),
            "size": len(source),
            "parts": [1000, len(source) - 1000],
            "sha256": hashlib.sha256(source).hexdigest(),
        }
        marker = publish_manifest(folder / "capture-input.json", {**identity, **original})
        proof = InputEvidence.from_metadata({**original, "manifest_sha256": marker})
        video = {
            "name": mkv.name,
            "digest": sealed_digest(mkv),
            "size": mkv.stat().st_size,
            "start_ms": 0,
            "end_ms": duration,
        }
        digest = publish_manifest(
            folder / "manifest.json",
            {
                **identity,
                "videos": [video],
                "segments": [[file.name, 0, duration, file.stat().st_size] for file in (mkv, ts)],
                "spool_sha256": [sealed_digest(ts)],
                "input_capture": proof.metadata(),
            },
        )
        total = len(source) + ts.stat().st_size
        async with database.session() as db, db.begin():
            live = await db.get_one(LiveSession, sid)
            live.state = "CLOSED"
            live.platform_state = "OFFLINE"
            live.ended_at = now
            (root / f"{live.account_id}.lock").write_text(lock)
            run = RecordingRun(
                id=rid,
                session_id=sid,
                run_no=1,
                fence=1,
                state="STOPPED",
                started_at=now,
                ended_at=now,
                process_info={
                    "lock_id": lock,
                    "lock_account_id": str(live.account_id),
                    "synthetic": True,
                    "start_ms": 0,
                    "last_end_ms": duration,
                    "manifest": "manifest.json",
                    "manifest_sha256": digest,
                    "media_gap_validation": "VERIFIED",
                    "media_gaps": [],
                    "input_capture": proof.metadata(),
                    "audio_dispatch_complete": True,
                    "audio_dispatch_sha256": digest,
                    "audio_batches": 1,
                },
            )
            db.add(run)
            task = Task(
                kind="live_segment.asr",
                content_id=content,
                state="WAITING_BUDGET",
                idempotency_key=str(uuid4()),
            )
            db.add(task)
            await db.flush()
            for track in ("video", "audio"):
                blob = MediaBlob(
                    sha256=video["digest"]
                    if track == "video"
                    else hashlib.sha256(rid.bytes).hexdigest(),
                    relative_path=rid.hex + "/" + (mkv.name if track == "video" else "audio.wav"),
                    size_bytes=mkv.stat().st_size,
                    mime_type="video/x-matroska" if track == "video" else "audio/wav",
                    state="ready",
                    sealed_at=now,
                )
                db.add(blob)
                await db.flush()
                artifact = MediaArtifact(
                    content_id=content, blob_id=blob.id, kind=track, retention_class="seven_days"
                )
                db.add(artifact)
                await db.flush()
                db.add(
                    MediaSegment(
                        run_id=rid,
                        artifact_id=artifact.id,
                        track=track,
                        sequence_no=0,
                        start_ms=0,
                        end_ms=duration,
                        precision="PTS",
                    )
                )
                if track == "video":
                    retained = blob
                if track == "audio":
                    db.add(
                        MediaHold(
                            artifact_id=artifact.id, reason="asr", task_id=task.id, released_at=now
                        )
                    )
        preview = await cleanup_preview(database, root, sid)
        assert not preview.groups
        assert preview.candidate_bytes is None
        assert "已跳过文件检查" in preview.blocks[0]
        with pytest.raises(ValueError, match="直播、录制或租约"):
            await prepare(database, root, sid)
        async with database.session() as db, db.begin():
            live2 = await db.get_one(LiveSession, second)
            live2.state = "CLOSED"
            live2.ended_at = now
            live2.platform_state = "OFFLINE"
        preview = await cleanup_preview(database, root, sid)
        assert preview.releasable_bytes == 0
        assert preview.candidate_bytes == total, preview.blocks
        assert "尚未确认相关任务全部成功" in preview.blocks
        assert [(g.kind, g.count) for g in preview.groups] == [
            ("MKV", 1),
            ("TS", 1),
            (container.upper(), 2),
        ]
        assert (
            preview.groups[-1].allocated_bytes
            == (raw.stat().st_blocks + part.stat().st_blocks) * 512
        )
        assert preview.groups[-1].equivalence == "UNCHECKED"
        assert str(root) not in preview.model_dump_json()
        with pytest.raises(ValueError, match="任务未成功"):
            await prepare(database, root, sid)
        async with database.session() as db, db.begin():
            (await db.get_one(Task, task.id)).state = "SUCCESS"
            shared = MediaArtifact(
                content_id=other, blob_id=blob.id, kind="audio", retention_class="seven_days"
            )
            db.add(shared)
        # 只在未提交的测试事务中组合保护，核对聚合查询优先级与释放条件。
        async with database.session() as db:
            live = await db.get_one(LiveSession, sid)
            linked = await db.get_one(MediaArtifact, artifact.id)
            media = await db.get_one(MediaBlob, linked.blob_id)
            hold = MediaHold(artifact_id=linked.id, reason="playback")
            db.add(hold)
            media.state = "quarantined"
            linked.pinned = True
            await db.flush()
            assert "锁定" in (await recording_media_delete_blocker(db, live) or "")
            linked.pinned = False
            await db.flush()
            assert "播放" in (await recording_media_delete_blocker(db, live) or "")
            hold.released_at = now
            await db.flush()
            assert "隔离" in (await recording_media_delete_blocker(db, live) or "")
            linked.released_at = now
            await db.flush()
            assert await recording_media_delete_blocker(db, live) is None
            await db.rollback()
        assert "有其他媒体引用同一文件" in (await cleanup_preview(database, root, sid)).blocks
        with pytest.raises(ValueError, match="其他媒体引用"):
            await prepare(database, root, sid)
        async with database.session() as db, db.begin():
            (await db.get_one(MediaArtifact, shared.id)).released_at = now
            current = await db.get_one(RecordingRun, rid)
            current.process_info = {**current.process_info, "synthetic": False}
        preview = await cleanup_preview(database, root, sid)
        assert preview.candidate_bytes == total
        assert preview.releasable_bytes == 0
        with pytest.raises(ValueError, match="合成样本"):
            await prepare(database, root, sid)
        async with database.session() as db, db.begin():
            current = await db.get_one(RecordingRun, rid)
            current.process_info = {**current.process_info, "synthetic": True}
        alias = root / "shared.ts"
        os.link(ts, alias)
        with pytest.raises(ValueError, match="独占"):
            await prepare(database, root, sid)
        assert (await cleanup_preview(database, root, sid)).candidate_bytes is None
        alias.unlink()
        ts.rename(alias)
        ts.symlink_to(sentinel)
        assert (await cleanup_preview(database, root, sid)).candidate_bytes is None
        ts.unlink()
        alias.rename(ts)
        assert sentinel.read_bytes() == b"other creator"
        verified = await preview_isolated(database, root, sid)
        assert verified.candidate_bytes == total
        assert verified.groups[1].reconstruction == "EXACT"
        assert verified.groups[-1].reconstruction == "EXACT"
        if priming:
            assert verified.releasable_bytes == 0
            assert verified.groups[1].equivalence == "MISMATCH"
            assert verified.groups[-1].equivalence == "MISMATCH"
            with pytest.raises(ValueError, match="音视频包或时间轴不一致"):
                await prepare(database, root, sid, include_input=True)
            assert ts.exists()
            assert raw.read_bytes() + part.read_bytes() == source
            return
        assert verified.releasable_bytes == total
        assert all(g.equivalence == "MATCH" for g in verified.groups[1:])
        assert await prepare(database, root, sid, include_input=True) == total
        # 计划后其他账号开播，同样禁止进入文件阶段。
        _, _, another = await create_live(database)
        with pytest.raises(ValueError, match="直播、录制或租约"):
            await advance(database, root, sid)
        assert ts.exists()
        assert raw.exists()
        assert part.exists()
        async with database.session() as db, db.begin():
            active = await db.get_one(LiveSession, another)
            active.state, active.ended_at, active.platform_state = (
                "CLOSED",
                datetime.now(UTC),
                "OFFLINE",
            )
        # FLV 样本以真实子进程在两次磁盘操作后中断，另外两种保留手工改名对照。
        if container == "flv":
            await _late_hold(database, root, sid, artifact.id, "playback")
            assert ts.exists()
            with export_video(root, rid, 0, retained.sha256) as stream:
                with pytest.raises(BlockingIOError):
                    await advance(database, root, sid)
                assert ts.exists()
                assert stream.read(1)
            await _interrupt(database, root, sid, ts, remove=False)
        else:
            ts.rename(folder / (".reclaim-" + ts.name))
        assert not await advance(database, root, sid)
        if container == "flv":
            await _late_hold(database, root, sid, artifact.id, "export")
            assert (folder / (".reclaim-" + ts.name)).exists()
            await _interrupt(database, root, sid, ts, remove=True)
            assert sentinel.read_bytes() == b"other creator"
        assert not ts.exists()
        assert raw.exists()
        async with database.session() as db, db.begin():
            (await db.get_one(MediaArtifact, artifact.id)).pinned = True
        with pytest.raises(ValueError, match="锁定"):
            await advance(database, root, sid)
        async with database.session() as db, db.begin():
            (await db.get_one(MediaArtifact, artifact.id)).pinned = False
        original_mkv = mkv.read_bytes()
        mkv.write_bytes(original_mkv[:-1])
        with pytest.raises(ValueError, match="正式录像内容变化"):
            await advance(database, root, sid)
        assert raw.exists()
        assert part.exists()
        mkv.write_bytes(original_mkv)
        for _ in range(5):
            done = await advance(database, root, sid)
        assert done
        assert await advance(database, root, sid)
        assert not raw.exists()
        assert not part.exists()
        assert sentinel.read_bytes() == b"other creator"
        assert sealed_digest(mkv) == video["digest"]
        restored = root / "restored"
        restored.mkdir()
        rebuild(folder, run, restored, include_input=True)
        (restored / "capture-input.json").write_bytes((folder / "capture-input.json").read_bytes())
        verify_input(restored, run=str(rid), session=str(sid), fence=1, evidence=proof)
        async with database.session() as db:
            completed = await db.get_one(RecordingRun, rid)
            row = (await db.execute(detail_query(sid))).mappings().one()
            assert row["released_bytes"] == total
            assert row["quality_runs"][0]["input_parts"] == 2
            assert (
                len(
                    list(
                        await db.scalars(
                            select(AuditLog).where(
                                AuditLog.object_id == sid,
                                AuditLog.operation == "recording.reclaim.released",
                            )
                        )
                    )
                )
                == 3
            )
        await asyncio.to_thread(
            check_run,
            root,
            completed,
            [(Video(mkv.name, retained.sha256, retained.size_bytes, 0, duration), retained)],
        )
        assert not ts.exists()
        assert not raw.exists()
        print("合成 TS 和分卷回收并重建通过", container, total, "字节")
    finally:
        await database.dispose()


def test_poll_history_scope() -> None:
    asyncio.run(_history())


async def _history() -> None:
    from datetime import timedelta

    from check_recording_evidence import evidence
    from fastapi import HTTPException

    from finintel.collection.poll_history import poll_entry, poll_page

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        since = datetime.now(UTC)
        _, _, sid = await create_live(database)
        _, _, other = await create_live(database)
        now = datetime.now(UTC)
        async with database.session() as db, db.begin():
            account = (await db.get_one(LiveSession, sid)).account_id
            for n in range(37):
                end = now + timedelta(seconds=n // 2)
                db.add(
                    poll_entry(
                        sid,
                        account,
                        "UNKNOWN",
                        "LIMITED",
                        end - timedelta(milliseconds=258),
                        end,
                        end + timedelta(seconds=30),
                    )
                )
            db.add(poll_entry(sid, uuid4(), "LIVE", None, None, now, None))
            foreign = poll_entry(other, account, "OFFLINE", None, None, now, None)
            db.add(foreign)
        async with database.session() as db:
            one = await poll_page(db, sid, None)
        sample = await evidence(database, since)
        assert await evidence(database, since, platform_filter="douyin") == {"样本": None}
        assert await evidence(database, since, platform_filter="bilibili") == sample
        assert sample["轮询次数"] == 37
        assert sample["结果计数"] == {"UNKNOWN": 37}
        assert str(account) not in str(sample)
        async with database.session() as db, db.begin():
            closed = await db.get_one(LiveSession, sid)
            closed.state = "CLOSED"
            closed.platform_state = "OFFLINE"
            closed.ended_at = now
        report = await evidence(database, since, preview_root=Path("/unavailable"))
        assert report["回放索引"] == {}
        assert report["清理预览"]["candidate_bytes"] is None
        assert "session_id" not in report["清理预览"]
        assert "已跳过文件检查" in report["清理预览"]["blocks"][0]
        assert await evidence(database, now + timedelta(days=1)) == {"样本": None}
        assert len(one.items) == 30
        assert one.next_cursor
        async with database.session() as db:
            two = await poll_page(db, sid, one.next_cursor)
        assert len(two.items) == 7
        assert two.next_cursor is None
        items = [*one.items, *two.items]
        assert len({i.id for i in items}) == 37
        assert all(i.reason == "LIMITED" and i.duration_ms == 258 for i in items)
        assert all(i.status == "UNKNOWN" for i in items)
        assert str(account) not in one.model_dump_json()
        async with database.session() as db:
            with pytest.raises(HTTPException) as exc:
                await poll_page(db, sid, foreign.id)
            assert exc.value.status_code == 400
    finally:
        await database.dispose()
