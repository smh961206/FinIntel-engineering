"""临时 PG 模拟监管器丢失，测试进程持真实文件锁模拟子进程存活。"""

import asyncio
import io
import os
import wave
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import pytest
from live_fixture import create_live
from sqlalchemy import func, select

from finintel.db.models import DomainEvent, MediaSegment, RecordingLease, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.recording.audio import AudioSegment
from finintel.recording.dispatch import dispatchable
from finintel.recording.lease import LeaseConflict, PgLeaseStore, RecordingDatabaseBusy
from finintel.recording.playback import playback_index
from finintel.recording.reconcile import reconcile_page, recover_real_prefix, verify_prefix
from finintel.recording.retirement import lock_retained_run
from finintel.recording.rolling import RollingIndex
from finintel.recording.supervisor import _claim

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_expired_recording(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path))


def test_recording_update_rolls_back_under_real_statement_timeout() -> None:
    async def scenario() -> None:
        dsn = os.environ["M004_APP_ASYNC_DSN"]
        database = Database(DatabaseSettings(dsn))
        writer = Database(DatabaseSettings(dsn, statement_timeout_ms=200))
        try:
            creator, _, session = await create_live(database)
            store = PgLeaseStore(database)
            ticket = await store.acquire(creator, session, {"synthetic": True, "start_ms": 0})
            async with database.session_factory.begin() as blocking:
                lease = await blocking.scalar(
                    select(RecordingLease)
                    .where(RecordingLease.session_id == session)
                    .with_for_update()
                )
                assert lease is not None
                with pytest.raises(RecordingDatabaseBusy):
                    await PgLeaseStore(writer).update(ticket, {"media_started": True})
            # 争用解除后原租约仍可正常结束。终态后不能补写超时进度。
            await store.update(ticket, {}, terminal="FAILED")
            with pytest.raises(LeaseConflict):
                await store.update(ticket, {"media_started": True})
            async with database.session() as db:
                run = await db.get(RecordingRun, ticket.run_id)
                assert run is not None
                assert "media_started" not in run.process_info
        finally:
            await writer.dispose()
            await database.dispose()

    asyncio.run(scenario())


@pytest.mark.parametrize("confirm_during_check", [False, True, "review"])
def test_real_interrupted_prefix(tmp_path: Path, confirm_during_check: bool | str) -> None:
    asyncio.run(_real_interrupted_prefix(tmp_path, confirm_during_check))


async def _real_interrupted_prefix(root: Path, confirm_during_check: bool | str) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        store = PgLeaseStore(database)
        with _claim(root, creator) as (_, lock_id):
            info = {"synthetic": False, "continuous": True, "lock_id": lock_id, "start_ms": 0}
            ticket = await store.acquire(creator, session, info)
            folder = root / ticket.run_id.hex
            folder.mkdir()
            for i in range(6):
                (folder / f"spool-{i:06d}.ts").write_bytes(b"ts")
            (folder / "spool.csv").write_text(
                "".join(f"spool-{i:06d}.ts,{i * 6},{(i + 1) * 6}\n" for i in range(5))
            )
            video = folder / "video-000000.mkv"
            video.write_bytes(str(ticket.run_id).encode())
            tail = folder / "video-000001.mkv"
            tail.write_bytes(b"unverified")
            (folder / "video.csv").write_text("video-000000.mkv,0,20\n")
            prefix = RollingIndex(folder, ticket, 0).checkpoint()
            assert prefix
            await store.update(ticket, prefix)
            # 两轨均从序号 0 开始。模拟 ASR 已登记，录像尚待异常恢复的真实顺序。
            wav = io.BytesIO()
            with wave.open(wav, "wb") as writer:
                writer.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
                writer.writeframes(ticket.run_id.bytes * 2000)
            audio = AudioSegment(ticket.run_id, 0, 0, 16000, wav.getvalue())
            audio_id = await seal_audio(database, root, audio)
            await store.update(ticket, {"stop_reason": "FAILURE"}, terminal="FAILED")
            with pytest.raises(LeaseConflict):
                await recover_real_prefix(database, root, session, ticket.run_id)
        raw = video.read_bytes()
        video.write_bytes(b"corrupt")
        with pytest.raises(ValueError, match="摘要"):
            await recover_real_prefix(database, root, session, ticket.run_id)
        video.write_bytes(raw)
        loop = asyncio.get_running_loop()

        async def confirm_audio() -> None:
            async with database.session_factory.begin() as db:
                current = await lock_retained_run(db, ticket.run_id)
                assert current
                current.process_info = {
                    **current.process_info,
                    "audio_dispatch_complete": True,
                    "audio_dispatch_sha256": current.process_info["manifest_sha256"],
                }

                if confirm_during_check == "review":
                    current.process_info = {
                        **current.process_info,
                        "audio_review_v1": {
                            "manifest": current.process_info["manifest_sha256"],
                            "state": "PENDING",
                            "skipped": [],
                            "audio_end_ms": 1000,
                            "end_ms": current.process_info["last_end_ms"],
                        },
                    }

        def check(folder: Path, snapshot: RecordingRun) -> str:
            state = verify_prefix(folder, snapshot)
            if confirm_during_check:
                asyncio.run_coroutine_threadsafe(confirm_audio(), loop).result(timeout=5)
            return state

        with patch("finintel.recording.reconcile.verify_prefix", side_effect=check):
            await recover_real_prefix(database, root, session, ticket.run_id)
        await recover_real_prefix(database, root, session, ticket.run_id)
        async with database.session() as db:
            if confirm_during_check:
                run = await db.get(RecordingRun, ticket.run_id)
                assert run
                assert run.process_info["audio_dispatch_complete"] is True
                assert run.process_info["audio_dispatch_sha256"] == prefix["manifest_sha256"]
                if confirm_during_check == "review":
                    assert run.process_info["audio_review_v1"]["state"] == "PENDING"
            tracks = list(
                await db.scalars(
                    select(MediaSegment)
                    .where(MediaSegment.run_id == ticket.run_id)
                    .order_by(MediaSegment.track)
                )
            )
            assert [(s.track, s.sequence_no) for s in tracks] == [("audio", 0), ("video", 0)]
            assert tracks[0].artifact_id == audio_id
            events = (
                await db.scalars(select(DomainEvent).where(DomainEvent.object_id == session))
            ).all()
            assert sum(event.payload.get("recorded_ms") == 20000 for event in events) == 1
        assert tail.read_bytes() == b"unverified"
        index = await playback_index(database, session)
        assert [(s.kind, s.start_ms, s.end_ms) for s in index.items] == [("VIDEO", 0, 20000)]
        continued = PgLeaseStore(database, continue_from=ticket.run_id)
        previous, start = await continued.continuation(session)
        assert previous == 20000
        with _claim(root, creator):
            resumed = await continued.acquire(
                creator, session, {**info, "previous_end_ms": previous, "start_ms": start}
            )
            assert resumed.fence == ticket.fence + 1
            await continued.update(
                resumed, {"stop_reason": "PRECHECK", "media_requested": True}, terminal="FAILED"
            )
        retry = PgLeaseStore(
            database, continue_from=ticket.run_id, retry_precheck_run=resumed.run_id
        )
        previous, start = await retry.continuation(session)
        with _claim(root, creator):
            reviewed = await retry.acquire(
                creator, session, {**info, "previous_end_ms": previous, "start_ms": start}
            )
            assert reviewed.fence == resumed.fence + 1
            await retry.update(reviewed, {}, terminal="FAILED")
        with pytest.raises(LeaseConflict):
            await retry.continuation(session)
        with pytest.raises(LeaseConflict):
            await recover_real_prefix(database, root, session, ticket.run_id)
    finally:
        await database.dispose()


async def _scenario(root: Path) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        store = PgLeaseStore(database)
        with _claim(root, creator) as (_, lock_id):
            info = {"synthetic": True, "lock_id": lock_id, "start_ms": 0}
            ticket = await store.acquire(creator, session, info)
            folder = root / ticket.run_id.hex
            folder.mkdir()
            for i in range(6):
                (folder / f"spool-{i:06d}.ts").write_bytes(b"ts")
            (folder / "spool.csv").write_text(
                "".join(f"spool-{i:06d}.ts,{i * 6},{(i + 1) * 6}\n" for i in range(5))
            )
            prefix = RollingIndex(folder, ticket, 0).checkpoint()
            assert prefix
            await store.update(ticket, prefix)
        assert await reconcile_page(database, root, limit=1) is None
        with _claim(root, creator):
            async with database.session() as db, db.begin():
                lease = (
                    await db.scalars(
                        select(RecordingLease).where(RecordingLease.creator_id == creator)
                    )
                ).one()
                lease.expires_at = (
                    await db.execute(select(func.clock_timestamp()))
                ).scalar_one() - timedelta(seconds=1)
            assert await reconcile_page(database, root, limit=1) == ticket.run_id
        eligible = select(RecordingRun.id).where(RecordingRun.id == ticket.run_id, dispatchable())
        async with database.session() as db:
            assert await db.scalar(eligible) is None
        first = folder / "spool-000000.ts"
        first.write_bytes(b"xx")
        await reconcile_page(database, root)
        with pytest.raises(LeaseConflict, match="对账"):
            await store.recovery_point(creator, session)
        with _claim(root, creator), pytest.raises(LeaseConflict, match="对账"):
            await store.acquire(
                creator, session, {**info, "previous_end_ms": 30000, "start_ms": 30000}
            )
        first.write_bytes(b"ts")
        await reconcile_page(database, root)
        assert await reconcile_page(database, root, limit=1) is None
        assert await store.recovery_point(creator, session) == 30000
        assert (folder / "spool-000005.ts").read_bytes() == b"ts"
        async with database.session() as db:
            assert await db.scalar(eligible) == ticket.run_id
            run = await db.get(RecordingRun, ticket.run_id)
            assert run
            assert run.state == "INTERRUPTED"
            assert run.process_info["tail_unverified"] is True
        with _claim(root, creator):
            resumed = await store.acquire(
                creator, session, {**info, "previous_end_ms": 30000, "start_ms": 30000}
            )
            assert resumed.fence == ticket.fence + 1
            await store.update(resumed, {}, terminal="FAILED")
    finally:
        await database.dispose()
