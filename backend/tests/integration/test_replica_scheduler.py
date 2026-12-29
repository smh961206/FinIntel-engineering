"""生产关场结构只在随机端口 PG17、临时目录和本地合成媒体上验证。"""

import asyncio
import errno
import hashlib
import multiprocessing
import os
import re
import shutil
import subprocess
from collections.abc import AsyncIterator
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from threading import Event
from typing import Any
from unittest.mock import patch
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI, HTTPException
from live_fixture import create_live
from sqlalchemy import func, select
from test_envelope_store import _database

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistry,
    register_fake_provider,
)
from finintel.collection.live_sessions import notify_session
from finintel.db.models import (
    AuditLog,
    Content,
    LiveSession,
    MediaArtifact,
    MediaHold,
    MediaSegment,
    PlatformAccount,
    RecordingRun,
    Setting,
    Task,
    TranscriptSegment,
)
from finintel.db.session import Database
from finintel.live_policy import enable_standard_processing
from finintel.recording import dispatch, envelope_store, playback, reclaim, replica_policy
from finintel.recording.access import export_video
from finintel.recording.archive_check import audit
from finintel.recording.deferred_archive import finalize_deferred
from finintel.recording.flv_retry import RecordingBusy
from finintel.recording.lease import PgLeaseStore, Ticket
from finintel.recording.media_gap_audit import audit_media_gaps
from finintel.recording.playback import build_playback_router
from finintel.recording.reclaim_status import PLAN_PREFIX
from finintel.recording.recovery import recover_page
from finintel.recording.replica_policy import Release
from finintel.recording.replica_scheduler import cycle
from finintel.recording.rolling import live_rolling_policy
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream, claim_existing
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskRuntime
from finintel.runtime.worker import TaskWorker
from finintel.transcription.persistence import ASRHandler
from test_input_recovery import _sample

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not os.environ.get("M004_LONG_ROOT"), reason="须使用录制专项的临时库和工作区"
    ),
]


async def _record(
    database: Database,
    media: Path,
    *,
    platform: str = "bilibili",
    seconds: int = 12,
    source: Path | None = None,
    after_end: bool = False,
    previous: RecordingRun | None = None,
    close: bool = True,
) -> RecordingRun:
    # 临时账号走正式 PG 租约、独立封存和视频登记。上游只有本次生成的 FLV。
    if source is None:
        source = media / "fixture.flv"
        source.write_bytes(_sample(seconds, "flv", b_frames=True))
    if previous is None:
        creator, _, sid = await create_live(database)
        async with database.session_factory.begin() as db:
            await enable_standard_processing(db)
            live = await db.get_one(LiveSession, sid)
            account = await db.get_one(PlatformAccount, live.account_id)
            account.platform = platform
            if platform == "douyin":
                account.room_id = None
                account.platform_user_id = account.external_uid
                account.web_rid = live.room_id
            await notify_session(db, live, datetime.now(UTC))
        session = Session(sid, datetime.now(UTC))
    else:
        sid = previous.session_id
        async with database.session() as db:
            live = await db.get_one(LiveSession, sid)
            creator = live.creator_id
        session = Session(
            sid,
            datetime.now(UTC),
            run_no=previous.run_no,
            last_end_ms=previous.process_info["last_end_ms"],
            gap_reason="DISCONNECT",
            gap_precision="WALL_CLOCK_ESTIMATE",
        )
    store = PgLeaseStore(
        database,
        auto_identity="fixture",
        defer_archive=True,
        continue_from=previous.id if previous else None,
    )
    owner: Ticket | None = None

    async def ready(ticket: Ticket) -> None:
        nonlocal owner
        owner = ticket
        await store.update(ticket, {"input_protocol": "FLV", "media_started": True})
        assert await cycle(database, media, {}) == (None, "DISABLED")

    async def chunks(path: Path) -> AsyncIterator[bytes]:
        assert owner
        length = (await asyncio.to_thread(path.stat)).st_size
        supplied = 0
        with path.open("rb") as stream:
            while block := stream.read(128 * 1024):
                yield block
                if seconds >= 600:
                    # 合成固定码率源加速输入。最多领先派生约三片，避免几秒喂完整场
                    # 触发只适用于异常积压的原件重放分支。保留线上 750 ms 交接预算。
                    expected = (seconds * stream.tell() // length - 18) // 6
                    if expected > supplied:
                        spool = media / owner.run_id.hex / f"spool-{expected:06d}.ts"
                        for _ in range(900):
                            if await asyncio.to_thread(spool.is_file):
                                supplied = expected
                                break
                            await asyncio.sleep(0.05)
                        else:
                            raise TimeoutError(f"合成输入等待第 {expected} 片超时")
        await store.update(owner, {"stop_reason": "STREAM_ENDED"})

    result = await RecorderSupervisor(media, store, rolling=live_rolling_policy(media)).capture(
        session,
        creator,
        TrialStream(chunks(source), continuous=True),
        start_ms=session.last_end_ms or 0,
        before_start=ready,
    )
    rid = result.run_id
    async with database.session() as db:
        closed = await db.get_one(RecordingRun, rid)
        info = closed.process_info
        print(
            "交接",
            closed.state,
            "异步封存" if info.get("deferred_archive") else "同步封存",
            "收件时长",
            info.get("input_elapsed_ms"),
            "前缀",
            info.get("last_end_ms"),
            "已重放",
            bool(info.get("raw_recovery")),
            flush=True,
        )
        assert info.get("deferred_archive"), "正常关场应保留独立预约证据"
        assert closed.process_info["media_validation_state"] == "PENDING"
        assert closed.process_info["lock_account_id"] == str(live.account_id)
        assert closed.process_info["synthetic"] is False
    if not after_end:
        await finalize_deferred(database, media, rid)
    if not close:
        assert not after_end
        async with database.session() as db:
            sealed = await db.get_one(RecordingRun, rid)
            assert sealed.state == "STOPPED"
            assert not sealed.process_info.get("deferred_archive")
            return sealed
    async with database.session_factory.begin() as db:
        live = await db.get_one(LiveSession, sid)
        live.state, live.platform_state, live.ended_at = "CLOSED", "OFFLINE", datetime.now(UTC)
        await notify_session(db, live, live.ended_at)
    if after_end:
        with pytest.raises(ValueError, match="尚未完整关场"):
            await envelope_store.persist(database, media, rid)
        assert await _plan(database, sid) is None
        await finalize_deferred(database, media, rid)
    async with database.session() as db:
        current = await db.get_one(RecordingRun, rid)
        assert current.state == "STOPPED"
        assert "deferred_archive" not in current.process_info
        assert bool(current.process_info.get("deferred_after_end")) == after_end
    if previous:
        assert await envelope_store.persist(database, media, previous.id) == "READY"
    assert await envelope_store.persist(database, media, rid) == "READY"
    return current


async def _transcribe(database: Database, media: Path, run: RecordingRun) -> None:
    cfg = load_runtime_config(ROOT)
    runtime = TaskRuntime(database, limits=cfg.queues.limits, config=cfg)
    providers = ProviderRegistry()
    register_fake_provider(providers, provider=FakeProvider(FakeProviderSettings(currency="XTS")))
    budgets = BudgetService(database, BudgetLimits(Decimal(100), Decimal(100), "XTS"))
    worker = TaskWorker(
        runtime, limits=cfg.queues.limits, handlers={"live_asr": ASRHandler(providers, budgets)}
    )
    # 只替换供应商类型判断，走正式清单、包时钟、切分、派发和尾段复核。
    # 注册表内只有 FakeProvider，不能发起网络请求或产生真实费用。
    with patch.object(dispatch, "DeepSeekASRProvider", FakeProvider):
        tasks = await dispatch.dispatch_audio(
            runtime, providers, media, run.id, missing_only=True, real_sessions=(run.session_id,)
        )
        assert tasks
        for view in tasks:
            assert (
                await worker.execute(
                    task_id=view.task.id, dispatch_generation=1, worker_id="fixture"
                )
                == "completed:SUCCESS"
            )
        tail = await dispatch.dispatch_audio(
            runtime, providers, media, run.id, missing_only=True, real_sessions=(run.session_id,)
        )
        for view in tail:
            assert (
                await worker.execute(
                    task_id=view.task.id, dispatch_generation=1, worker_id="fixture"
                )
                == "completed:SUCCESS"
            )
        async with database.session() as db:
            finished = await db.get_one(RecordingRun, run.id)
            review = finished.process_info["audio_review_v1"]
            assert review["state"] == ("APPENDED" if tail else "CHECKED"), review.get(
                "reason", review["state"]
            )
            assert not review["skipped"]
            assert review["manifest"] == finished.process_info["manifest_sha256"]
        assert not await dispatch.dispatch_audio(
            runtime, providers, media, run.id, missing_only=True, real_sessions=(run.session_id,)
        )


async def _plan(database: Database, sid: UUID) -> dict[str, Any] | None:
    async with database.session() as db:
        return await db.scalar(select(Setting.value).where(Setting.key == PLAN_PREFIX + str(sid)))


async def _play(database: Database, media: Path, sid: UUID) -> list[bytes]:
    async def local() -> None:
        return None

    app = FastAPI()
    app.include_router(build_playback_router(database, local, media))
    base = f"/live-sessions/{sid}"
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://fixture"
    ) as client:
        index = (await client.get(f"{base}/playback")).raise_for_status().json()
        spans = index["items"]
        assert spans
        assert all(i["kind"] == "VIDEO" for i in spans)
        prefix = f"{base}/archive-hls/{spans[0]['segment_id']}"
        playlist = (await client.get(f"{prefix}/index.m3u8")).raise_for_status().content
        assert playlist.count(b"#EXTINF") == len(spans)
        result = [playlist]
        for i in sorted({0, len(spans) // 2, len(spans) - 1}):
            clip = f"{base}/playback/{spans[i]['segment_id']}"
            part = (await client.get(clip, headers={"Range": "bytes=0-127"})).raise_for_status()
            assert part.status_code == 206
            assert len(part.content) == 128
            result.append(part.content)
            for audio in (False, True):
                ts = (
                    await client.get(f"{prefix}/{i}.ts", params={"audio_only": audio})
                ).raise_for_status()
                assert ts.content[0] == 0x47
                assert len(ts.content) % 188 == 0
                result.append(hashlib.sha256(ts.content).digest())
        return result


async def _scenario(temp: Path) -> None:
    database = _database()
    media, work = temp / "media", temp / "work"
    media.mkdir()
    work.mkdir()
    since = datetime.now(UTC)
    try:
        run = await _record(database, media, seconds=126, after_end=True)
        sid = run.session_id
        folder = media / run.id.hex
        assert len(list(folder.glob("video-*.mkv"))) == 3
        assert replica_policy.APPROVED is None
        assert await cycle(database, media, {}) == (None, "DISABLED")
        dry = Release(since, work, "fixture")
        start = await _play(database, media, sid)
        with patch.object(replica_policy, "APPROVED", dry):
            assert await cycle(database, media, {}) == (sid, "BLOCKED")
        await _transcribe(database, media, run)
        await _mismatched_audio(database, run)
        original = {f: f.read_bytes() for f in folder.iterdir() if f.is_file()}
        with patch.object(replica_policy, "APPROVED", replace(dry, reclaim=True)):
            assert await cycle(database, media, {}) == (sid, "BLOCKED")
        with patch.object(replica_policy, "APPROVED", replace(dry, since=datetime.now(UTC))):
            assert await cycle(database, media, {}) == (None, "IDLE")
        with patch.object(replica_policy, "APPROVED", dry):
            with pytest.raises(ValueError, match="合成样本"):
                await reclaim.prepare_native(database, media, sid, phase="ts")
            with patch.object(reclaim, "playback_index", side_effect=HTTPException(409)):
                assert await cycle(database, media, {}) == (sid, "BLOCKED")
                assert await _plan(database, sid) is None
            seen: dict[UUID, Any] = {}
            assert await cycle(database, media, seen) == (sid, "VERIFIED")
            assert await cycle(database, media, seen) == (None, "IDLE")
        assert await _plan(database, sid) is None
        assert not list(work.iterdir())
        assert all(f.read_bytes() == data for f, data in original.items())
        release = replace(dry, reclaim=True, m102_passed=True)
        with patch.object(replica_policy, "APPROVED", release):
            assert await cycle(database, media, {}) == (sid, "TS_PLANNED")
            initial = await _plan(database, sid)
            assert initial is not None
            async with database.session() as db:
                with pytest.raises(ValueError, match="审计"):
                    await reclaim._expanded(db, sid, {**initial, "status": "STAGED"})
            # 保留长度和 mtime 的改写也必须被拦截。只改动本测试的输入清单。
            marker = folder / "capture-input.json"
            raw = marker.read_bytes()
            meta = marker.stat()
            marker.write_bytes(raw[::-1])
            os.utime(marker, ns=(meta.st_atime_ns, meta.st_mtime_ns))
            assert await cycle(database, media, {}) == (sid, "BLOCKED")
            assert await _plan(database, sid) == initial
            assert all(f.read_bytes() == data for f, data in original.items() if f != marker)
            marker.write_bytes(raw)
            await _protect_readers(database, media, run, release, start)
            with patch.object(replica_policy, "APPROVED", replace(release, approval="another")):
                assert await cycle(database, media, {}) == (sid, "BLOCKED")
            with patch.object(replica_policy, "APPROVED", None), pytest.raises(PermissionError):
                await reclaim.advance(database, media, sid, release=release)
            assert await audit(database, media, sid) == 2
            with pytest.raises(RecordingBusy):
                await audit_media_gaps(database, media, sid)
            assert await cycle(database, media, {}) == (sid, "TS_DONE")
            assert not list(folder.glob("spool-*.ts"))
            assert (folder / "capture-input.flv").exists()
            assert await _play(database, media, sid) == start
            assert await cycle(database, media, {}) == (sid, "INPUT_PLANNED")
            assert await cycle(database, media, {}) == (sid, "DONE")
            assert await _play(database, media, sid) == start
        assert not list(folder.glob(".reclaim-*"))
        assert not (folder / "capture-input.flv").exists()
        assert all(f.read_bytes() == data for f, data in original.items() if f.suffix == ".mkv")
        plan = await _plan(database, sid)
        assert plan
        assert plan["status"] == "DONE"
        cfg = load_runtime_config(ROOT)
        runtime = TaskRuntime(database, limits=cfg.queues.limits, config=cfg)
        providers = ProviderRegistry()
        register_fake_provider(
            providers, provider=FakeProvider(FakeProviderSettings(currency="XTS"))
        )
        seen_manifests: dict[UUID, str] = {}
        with (
            patch.object(dispatch, "DeepSeekASRProvider", FakeProvider),
            patch.object(
                dispatch, "_read", side_effect=AssertionError("不得重读已核销 TS")
            ) as read,
            patch.object(dispatch, "enqueue_asr") as enqueue,
            patch("finintel.recording.recovery.audio_dispatch_failed") as failed,
        ):
            for _ in range(2):
                assert (
                    await recover_page(
                        runtime,
                        providers,
                        media,
                        real_sessions=(sid,),
                        completed_manifests=seen_manifests,
                    )
                    is None
                )
            assert seen_manifests == {run.id: run.process_info["manifest_sha256"]}
            read.assert_not_called()
            enqueue.assert_not_called()
            failed.assert_not_called()
        async with database.session() as db:
            live = await db.get_one(LiveSession, sid)
            finished = await db.get_one(RecordingRun, run.id)
            review = await envelope_store.retention_review(db, live, [finished], has_gaps=False)
            assert review["真实回收"] == "关闭"
            assert review["核销登记"] == {
                "阶段": "input",
                "状态": "DONE",
                "累计逻辑字节": plan["released_bytes"],
            }
            assert not review["保留原因"]
        assert await audit(database, media, sid) == 0
        assert (await audit_media_gaps(database, media, sid))[0]["gaps"] == []
        with pytest.raises(ValueError, match="仅允许复验"):
            await audit_media_gaps(database, media, sid, apply=True)
        async with database.session() as db:
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(TranscriptSegment)
                    .join(MediaSegment, MediaSegment.artifact_id == TranscriptSegment.artifact_id)
                    .where(MediaSegment.run_id == run.id)
                )
                == 5
            )
        with patch.object(replica_policy, "APPROVED", release):
            assert await cycle(database, media, {}) == (sid, "DONE")
        assert await _plan(database, sid) == plan
        await _assert_audit(database, sid, plan)
        print("三片 MKV 转写及回放验证", plan["released_by_kind"])
    finally:
        await database.dispose()


def test_production_shape(tmp_path: Path) -> None:
    assert tmp_path.resolve().is_relative_to(Path(os.environ["M004_LONG_ROOT"]).resolve() / "cases")
    asyncio.run(_scenario(tmp_path.resolve()))


async def _assert_audit(database: Database, sid: UUID, plan: dict[str, Any]) -> None:
    async with database.session() as db:
        events = (
            await db.scalars(
                select(AuditLog.changes).where(
                    AuditLog.object_id == sid,
                    AuditLog.actor == "scheduler",
                    AuditLog.operation == "recording.reclaim.released",
                )
            )
        ).all()
        assert len(events) == len({(e["run"], e["name"]) for e in events})
        assert sum(e["size"] for e in events) == plan["released_bytes"]
        assert len(events) == sum(e["files"] for e in plan["released_by_kind"].values())


async def _mismatched_audio(database: Database, run: RecordingRun) -> None:
    async with database.session() as db:
        live = await db.get_one(LiveSession, run.session_id)
        record = await db.get_one(RecordingRun, run.id)
        pieces = list(
            await db.scalars(
                select(MediaSegment)
                .where(MediaSegment.run_id == run.id, MediaSegment.track == "audio")
                .order_by(MediaSegment.sequence_no)
            )
        )
        assert len(pieces) >= 5
        replica_policy.require_batches(record, pieces)
        with pytest.raises(ValueError, match="次序"):
            replica_policy.require_batches(record, [pieces[0], *pieces[2:]])
        with pytest.raises(ValueError, match="尾音"):
            replica_policy.require_batches(record, pieces[:-1])
        # 任务和逐字稿均成功，但音频登记与冻结的样本数不匹配。只在本事务中注入。
        first = pieces[0]
        first.source_pts = {
            **first.source_pts,
            "sample_count": first.source_pts["sample_count"] - 1,
        }
        await db.flush()
        with pytest.raises(ValueError, match="转写或媒体引用"):
            await replica_policy.require_publication(db, live, [record])
        await db.rollback()


async def _protect_readers(
    database: Database, media: Path, run: RecordingRun, release: Release, expected: list[bytes]
) -> None:
    sid = run.session_id
    before = await _plan(database, sid)
    async with database.session_factory.begin() as db:
        await db.get_one(LiveSession, sid, with_for_update=True)
        backoff: dict[UUID, Any] = {}
        assert await asyncio.wait_for(cycle(database, media, backoff), 15) == (sid, "BLOCKED")
        assert await cycle(database, media, backoff) == (None, "IDLE")
        assert await _plan(database, sid) == before
    entered, finish = Event(), Event()
    derive = playback._derive

    def pause(*args: Any, **kwargs: Any) -> None:
        entered.set()
        assert finish.wait(20)
        derive(*args, **kwargs)

    with patch.object(playback, "_derive", pause):
        reader = asyncio.create_task(_play(database, media, sid))
        try:
            assert await asyncio.to_thread(entered.wait, 10)
            with pytest.raises(ValueError, match="播放、转写或导出"):
                await reclaim.advance(database, media, sid, release=release)
        finally:
            finish.set()
            assert await reader == expected
    path = media / run.id.hex / "video-000000.mkv"
    original = path.read_bytes()
    with export_video(media, run.id, 0, hashlib.sha256(original).hexdigest()) as stream:
        assert await cycle(database, media, {}) == (sid, "BLOCKED")
        assert stream.read() == original
    async with database.session_factory.begin() as db:
        audio = (
            await db.execute(
                select(MediaSegment.artifact_id)
                .where(MediaSegment.run_id == run.id, MediaSegment.track == "audio")
                .limit(1)
            )
        ).scalar_one()
        hold = MediaHold(artifact_id=audio, reason="backup")
        db.add(hold)
    assert await cycle(database, media, {}) == (sid, "BLOCKED")
    async with database.session_factory.begin() as db:
        (await db.get_one(MediaHold, hold.id)).released_at = datetime.now(UTC)
        (await db.get_one(MediaArtifact, audio)).pinned = True
    assert await cycle(database, media, {}) == (sid, "BLOCKED")
    async with database.session_factory.begin() as db:
        (await db.get_one(MediaArtifact, audio)).pinned = False
        live = await db.get_one(LiveSession, sid)
        waiting = Task(
            kind="live_segment.asr",
            state="WAITING_BUDGET",
            content_id=live.content_id,
            idempotency_key="fixture-wait-" + str(sid),
        )
        db.add(waiting)
    assert await cycle(database, media, {}) == (sid, "BLOCKED")
    async with database.session_factory.begin() as db:
        (await db.get_one(Task, waiting.id)).state = "RETRY_WAITING"
    assert await cycle(database, media, {}) == (sid, "BLOCKED")
    async with database.session_factory.begin() as db:
        (await db.get_one(Task, waiting.id)).state = "SUCCESS"
    assert await _plan(database, sid) == before
    assert not list(path.parent.glob(".reclaim-*"))


def _crash(media: Path, sid: UUID, release: Release, remove: bool) -> None:
    move = reclaim._move

    def crash(*args: Any, **kwargs: Any) -> None:
        assert args[2] is remove
        move(*args, **kwargs)
        os._exit(72)

    with patch.object(reclaim, "_move", crash), patch.object(replica_policy, "APPROVED", release):
        asyncio.run(reclaim.advance(_database(), media, sid, release=release))


async def _crash_once(media: Path, sid: UUID, release: Release, *, remove: bool) -> None:
    ctx = multiprocessing.get_context("spawn")
    process = ctx.Process(target=_crash, args=(media, sid, release, remove))
    process.start()
    try:
        await asyncio.to_thread(process.join, 45)
        assert process.exitcode == 72
    finally:
        if process.is_alive():
            process.kill()
            await asyncio.to_thread(process.join, 5)
        process.close()


async def _interrupt(temp: Path) -> None:
    media, work = temp / "media", temp / "work"
    media.mkdir()
    work.mkdir()
    database = _database()
    release = Release(datetime.now(UTC), work, "fixture-restart", m102_passed=True, reclaim=True)
    try:
        run = await _record(database, media, platform="douyin", seconds=17)
        sid = run.session_id
        folder = media / run.id.hex
        await _transcribe(database, media, run)
        first = folder / "spool-000000.ts"
        stage = folder / ".reclaim-spool-000000.ts"
        raw = folder / "capture-input.flv"
        original = raw.read_bytes()
        with patch.object(replica_policy, "APPROVED", release):
            assert await cycle(database, media, {}) == (sid, "TS_PLANNED")
            checkpoint = await _plan(database, sid)
            await _crash_once(media, sid, release, remove=False)
            assert await _plan(database, sid) == checkpoint
            assert stage.is_file()
            assert not first.exists()
            assert await cycle(database, media, {}, steps=1) == (sid, "ADVANCED")
            staged = await _plan(database, sid)
            assert staged
            assert staged["status"] == "STAGED"
            await _crash_once(media, sid, release, remove=True)
            assert await _plan(database, sid) == staged
            assert not stage.exists()
            assert raw.read_bytes() == original
            assert await cycle(database, media, {}) == (sid, "TS_DONE")
            assert await cycle(database, media, {}) == (sid, "INPUT_PLANNED")
            # 模拟回收分卷遇文件系统只读及同步失败，不能跳过失败件或复用半份账本。
            before = await _plan(database, sid)
            with patch.object(reclaim, "_move", side_effect=OSError(errno.EROFS, "只读卷")):
                assert await cycle(database, media, {}) == (sid, "BLOCKED")
            assert await _plan(database, sid) == before
            assert raw.read_bytes() == original
            move = reclaim._move

            def fail_sync(*args: Any, **kwargs: Any) -> None:
                with patch.object(os, "fsync", side_effect=OSError(errno.EIO, "目录同步失败")):
                    move(*args, **kwargs)

            with patch.object(reclaim, "_move", fail_sync):
                assert await cycle(database, media, {}) == (sid, "BLOCKED")
            assert (folder / ".reclaim-capture-input.flv").read_bytes() == original
            assert await _plan(database, sid) == before
            assert await cycle(database, media, {}) == (sid, "DONE")
            plan = await _plan(database, sid)
            assert plan
            await _assert_audit(database, sid, plan)
            # 冻结证据与标记任意一个损坏，不能由另一个代替。
            async with database.session_factory.begin() as db:
                saved = (
                    await db.execute(
                        select(Setting).where(Setting.key == reclaim._evidence_key(sid, "ts"))
                    )
                ).scalar_one()
                saved.value = {**saved.value, "files": []}
            with pytest.raises(ValueError, match="第一阶段"):
                await audit_media_gaps(database, media, sid)
            assert await cycle(database, media, {}) == (sid, "BLOCKED")
        assert not list(work.iterdir())
    finally:
        await database.dispose()


def test_two_crashes_and_disk_failure(tmp_path: Path) -> None:
    assert tmp_path.resolve().is_relative_to(Path(os.environ["M004_LONG_ROOT"]).resolve() / "cases")
    asyncio.run(_interrupt(tmp_path.resolve()))


async def _give_way(temp: Path) -> None:
    database = _database()
    media, work = temp / "media", temp / "work"
    media.mkdir()
    work.mkdir()
    release = Release(datetime.now(UTC), work, "fixture-dry")
    try:
        run = await _record(database, media, seconds=20)
        sid = run.session_id
        await _transcribe(database, media, run)
        async with database.session() as db:
            live = await db.get_one(LiveSession, sid)
        with patch.object(replica_policy, "APPROVED", release):
            real_create = asyncio.create_subprocess_exec
            started = asyncio.Event()
            children: list[asyncio.subprocess.Process] = []

            async def create(*args: Any, **kwargs: Any) -> asyncio.subprocess.Process:
                assert "finintel.recording.replica_probe" in args
                assert set(kwargs["env"]) == {"HOME", "PATH", "PYTHONPATH", "TMPDIR"}
                child = await real_create(*args, **kwargs)
                children.append(child)
                started.set()
                return child

            with patch.object(asyncio, "create_subprocess_exec", create):
                job = asyncio.create_task(cycle(database, media, {}))
                await asyncio.wait_for(started.wait(), 15)
                # 深度核验期间即使同账号重新开播，也应能立即取得原账号录制锁。
                with claim_existing(media, live.account_id):
                    _, _, other = await create_live(database)
                    assert await asyncio.wait_for(job, 12) == (sid, "BUSY")
                assert children[0].returncode is not None
            assert await cycle(database, media, {}) == (None, "BUSY")
            async with database.session_factory.begin() as db:
                active = await db.get_one(LiveSession, other)
                active.state, active.platform_state, active.ended_at = (
                    "CLOSED",
                    "OFFLINE",
                    datetime.now(UTC),
                )
            assert not list(work.iterdir())
            assert await _plan(database, sid) is None
            with (
                patch.object(shutil, "disk_usage", return_value=type("Volume", (), {"free": 0})()),
                pytest.raises(OSError, match="工作空间不足"),
            ):
                await reclaim.prepare_native(database, media, sid, phase="ts", release=release)
            assert await _plan(database, sid) is None
            assert (media / run.id.hex / "capture-input.flv").exists()
            assert list((media / run.id.hex).glob("spool-*.ts"))
    finally:
        await database.dispose()


def test_priority_and_space(tmp_path: Path) -> None:
    assert tmp_path.resolve().is_relative_to(Path(os.environ["M004_LONG_ROOT"]).resolve() / "cases")
    asyncio.run(_give_way(tmp_path.resolve()))


def _recreate(temp: Path, sid: UUID, since: datetime, step: str) -> int:
    # 只加入外层脚本新建的 PG 网络命名空间，确认与所用随机回环端口一致。
    container = os.environ["M004_TEMP_CONTAINER"]
    assert re.fullmatch("[a-f0-9]{64}", container)
    port = subprocess.check_output(
        ["docker", "port", container, "5432/tcp"], text=True, timeout=10
    ).strip()
    assert port == "127.0.0.1:" + os.environ["M101_TEST_PORT"]
    test = Path(__file__).resolve().with_name("container_replica.py")
    return subprocess.run(
        [
            "docker",
            "run",
            "--pull=never",
            "--rm",
            "--init",
            "--read-only",
            "--network",
            "container:" + container,
            "--cap-drop",
            "ALL",
            "--security-opt=no-new-privileges",
            "--cpus=1",
            "--memory=512m",
            "--tmpfs",
            "/tmp:rw,noexec,nosuid,size=64m",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-e",
            "PGPASSWORD",
            "-e",
            "PYTHONPATH=/app/src",
            "-v",
            f"{ROOT}/backend/src:/app/src:ro",
            "-v",
            f"{test}:/case.py:ro",
            "-v",
            f"{temp}:/isolated",
            "--entrypoint",
            "python",
            "finintel-playback-api:adr145-continuity",
            "-B",
            "/case.py",
            sid.hex,
            step,
            since.isoformat(),
        ],
        timeout=180,
        check=False,
    ).returncode


async def _recreated(temp: Path) -> None:
    media, scratch = temp / "media", temp / "work"
    media.mkdir()
    scratch.mkdir()
    database = _database()
    since = datetime.now(UTC)
    try:
        run = await _record(database, media, platform="douyin", seconds=15, after_end=True)
        sid = run.session_id
        (temp / "fixture").write_text(sid.hex)
        await _transcribe(database, media, run)
        expected = await _play(database, media, sid)
        folder = media / run.id.hex
        stage = folder / ".reclaim-spool-000000.ts"
        for mode, code, state in (
            ("rename", 72, "PLANNED"),
            ("unlink", 73, "STAGED"),
            ("finish", 0, "DONE"),
        ):
            assert await asyncio.to_thread(_recreate, temp, sid, since, mode) == code
            plan = await _plan(database, sid)
            assert plan
            assert plan["status"] == state
            assert stage.exists() == (mode == "rename")
            assert (folder / "capture-input.flv").exists() == (mode != "finish")
            if mode != "finish":
                assert plan["released_bytes"] == 0
            else:
                await _assert_audit(database, sid, plan)
            assert not list(scratch.iterdir())
        assert await _play(database, media, sid) == expected
        assert await audit(database, media, sid) == 0
    finally:
        await database.dispose()


def test_recreated_service(tmp_path: Path) -> None:
    assert tmp_path.resolve().is_relative_to(Path(os.environ["M004_LONG_ROOT"]).resolve() / "cases")
    asyncio.run(_recreated(tmp_path.resolve()))


async def _continuation(temp: Path) -> None:
    database = _database()
    media, work = temp / "media", temp / "work"
    media.mkdir()
    work.mkdir()
    release = Release(
        datetime.now(UTC), work, "fixture-continuation", m102_passed=True, reclaim=True
    )
    try:
        # 两份不同的合成源。用上一次封存位置续接，运行号与 fence 由实际租约分配。
        initial = temp / "first.flv"
        initial.write_bytes(_sample(14, "flv"))
        first = await _record(database, media, source=initial, close=False)
        # 与中断用例的音频时长不同，共享引用在下方单独建立和释放。
        second = await _record(database, media, seconds=13, previous=first)
        sid = first.session_id
        assert second.session_id == sid
        assert second.run_no == first.run_no + 1
        assert second.fence > first.fence
        assert second.process_info["continued_from"] == str(first.id)
        await _transcribe(database, media, first)
        await _transcribe(database, media, second)
        before = await _play(database, media, sid)
        with patch.object(replica_policy, "APPROVED", release):
            # 第二次运行有一份音频被其他内容共用，整场两次运行均须保留。
            async with database.session_factory.begin() as db:
                live = await db.get_one(LiveSession, sid)
                other = Content(
                    creator_id=live.creator_id, kind="live", title="隔离共享", state="active"
                )
                db.add(other)
                await db.flush()
                blob = (
                    await db.execute(
                        select(MediaArtifact.blob_id)
                        .join(MediaSegment, MediaSegment.artifact_id == MediaArtifact.id)
                        .where(MediaSegment.run_id == second.id, MediaSegment.track == "audio")
                        .limit(1)
                    )
                ).scalar_one()
                shared = MediaArtifact(
                    content_id=other.id, blob_id=blob, kind="audio", retention_class="seven_days"
                )
                db.add(shared)
            with pytest.raises(ValueError, match="有其他媒体引用同一文件"):
                await reclaim.prepare_native(database, media, sid, phase="ts", release=release)
            assert await cycle(database, media, {}) == (sid, "BLOCKED")
            assert await _plan(database, sid) is None
            for item in (first, second):
                assert (media / item.id.hex / "capture-input.flv").is_file()
                assert list((media / item.id.hex).glob("spool-*.ts"))
            async with database.session_factory.begin() as db:
                (await db.get_one(MediaArtifact, shared.id)).released_at = datetime.now(UTC)
            # 文件和时间边界未变，但错误的续接关系仍应阻止整场回收。
            async with database.session_factory.begin() as db:
                run = await db.get_one(RecordingRun, second.id)
                original = run.process_info
                run.process_info = {**original, "continued_from": str(second.id)}
            with pytest.raises(ValueError, match="续录来源"):
                await reclaim.prepare_native(database, media, sid, phase="ts", release=release)
            assert await cycle(database, media, {}) == (sid, "BLOCKED")
            assert await _plan(database, sid) is None
            async with database.session_factory.begin() as db:
                (await db.get_one(RecordingRun, second.id)).process_info = original
            for state in ("TS_PLANNED", "TS_DONE", "INPUT_PLANNED", "DONE"):
                assert await cycle(database, media, {}) == (sid, state)
                for item in (first, second):
                    folder = media / item.id.hex
                    assert bool(list(folder.glob("spool-*.ts"))) == (state == "TS_PLANNED")
                    assert (folder / "capture-input.flv").exists() == (state != "DONE")
                    assert (folder / "capture-input.json").is_file()
        assert await _play(database, media, sid) == before
        assert await audit(database, media, sid) == 0
        plan = await _plan(database, sid)
        assert plan
        assert plan["released_by_kind"]["input"]["files"] == 2
        await _assert_audit(database, sid, plan)
    finally:
        await database.dispose()


def test_recorded_continuation(tmp_path: Path) -> None:
    assert tmp_path.resolve().is_relative_to(Path(os.environ["M004_LONG_ROOT"]).resolve() / "cases")
    asyncio.run(_continuation(tmp_path.resolve()))
