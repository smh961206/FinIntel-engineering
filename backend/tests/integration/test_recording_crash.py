"""只强制结束本测试启动的监管器。FFmpeg 继承真实录制锁，经输入 EOF 自行退出。"""

import asyncio
import os
import signal
import socket
import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

import pytest
from live_fixture import create_live
from sqlalchemy import func, select
from test_live_pipeline import synthetic

from finintel.db.models import MediaSegment, RecordingGap, RecordingLease, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording import supervisor
from finintel.recording.lease import LeaseConflict, PgLeaseStore
from finintel.recording.reconcile import reconcile_page
from finintel.recording.rolling import sealed_digest
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, _claim

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def _database() -> Database:
    return Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))


async def _child(root: Path, creator: UUID, session: UUID, channel: socket.socket) -> None:
    class OpenStream(RecorderSupervisor):
        async def _feed(self, process: asyncio.subprocess.Process, source: bytes) -> None:
            # 保留管道写端副本以控制 EOF，避免监管器被杀后 FFmpeg 过快退出导致竞态。
            stream = process.stdin
            assert stream
            fd = stream.transport.get_extra_info("pipe").fileno()
            socket.send_fds(channel, [b"F"], [fd])
            stream.write(source)
            await stream.drain()
            await process.wait()

    database = _database()
    try:
        await OpenStream(root, PgLeaseStore(database)).capture(
            Session(session, datetime.now(UTC)), creator, synthetic(50), start_ms=0
        )
    finally:
        await database.dispose()


if __name__ == "__main__":
    with socket.socket(fileno=int(sys.argv[4])) as sock:
        asyncio.run(_child(Path(sys.argv[1]), UUID(sys.argv[2]), UUID(sys.argv[3]), sock))


def test_supervisor_crash(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path))


def test_expiry_during_digest(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def run() -> None:
        database = _database()
        try:
            creator, _, session = await create_live(database)
            loop = asyncio.get_running_loop()
            store = PgLeaseStore(database)
            recorder = RecorderSupervisor(tmp_path, store)
            initial = Session(session, datetime.now(UTC))
            source = await asyncio.to_thread(synthetic, 2)

            async def expire() -> None:
                async with database.session_factory.begin() as db:
                    lease = await db.scalar(
                        select(RecordingLease).where(RecordingLease.creator_id == creator)
                    )
                    assert lease
                    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
                    lease.expires_at = now - timedelta(seconds=1)
                # 摘要线程仍受本机排他锁保护，过期也不能并发接管。
                with pytest.raises(LeaseConflict, match="持锁"):
                    await recorder.capture(initial, creator, source, start_ms=0)

            def expire_on_video(path: Path) -> str:
                if path.suffix == ".mkv":
                    asyncio.run_coroutine_threadsafe(expire(), loop).result(timeout=10)
                return sealed_digest(path)

            with monkeypatch.context() as patch:
                patch.setattr(supervisor, "sealed_digest", expire_on_video)
                with pytest.raises(LeaseConflict, match="已失效"):
                    await recorder.capture(initial, creator, source, start_ms=0)
            await reconcile_page(database, tmp_path)
            async with database.session() as db:
                old = await db.scalar(
                    select(RecordingRun).where(RecordingRun.session_id == session)
                )
                assert old
                assert old.state == "FAILED"
                assert old.process_info["tail_unverified"]
                assert not await db.scalar(
                    select(MediaSegment.id).where(MediaSegment.run_id == old.id)
                )
            assert not await asyncio.to_thread((tmp_path / old.id.hex / "manifest.json").exists)
            new = await recorder.capture(initial, creator, source, start_ms=0)
            await reconcile_page(database, tmp_path)
            async with database.session() as db:
                saved = await db.get(RecordingRun, new.run_id)
                assert saved
                assert saved.fence > old.fence
                assert saved.state == "RECONNECT_WAIT"
        finally:
            await database.dispose()

    asyncio.run(run())


def test_lease_expires_after_start_before_first_heartbeat(tmp_path: Path) -> None:
    async def run() -> None:
        database = _database()
        try:
            creator, _, session = await create_live(database)

            class ExpiringRecorder(RecorderSupervisor):
                async def _feed(self, process: asyncio.subprocess.Process, source: bytes) -> None:
                    # PID 已登记，FFmpeg 尚未收到输入。短片可能在周期心跳前就结束。
                    async with database.session_factory.begin() as db:
                        lease = await db.scalar(
                            select(RecordingLease).where(RecordingLease.creator_id == creator)
                        )
                        assert lease
                        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
                        lease.expires_at = now - timedelta(seconds=1)
                    await super()._feed(process, source)

            recorder = ExpiringRecorder(tmp_path, PgLeaseStore(database))
            with pytest.raises(LeaseConflict, match="已失效"):
                await recorder.capture(
                    Session(session, datetime.now(UTC)), creator, synthetic(2), start_ms=0
                )
            assert not await asyncio.to_thread(lambda: list(tmp_path.glob("*/manifest.json")))
            async with database.session() as db:
                old = await db.scalar(
                    select(RecordingRun).where(RecordingRun.session_id == session)
                )
                assert old
                assert old.ended_at is None
                assert "pending_final_sha256" not in old.process_info
            with _claim(tmp_path, await PgLeaseStore(database).lock_scope(creator, session)):
                pass
        finally:
            await database.dispose()

    asyncio.run(run())


async def _crash(database: Database, root: Path, creator: UUID, session: UUID) -> RecordingRun:
    parent, child = socket.socketpair()
    with parent, child:
        parent.settimeout(20)
        proc = await asyncio.create_subprocess_exec(
            sys.executable,
            __file__,
            str(root),
            str(creator),
            str(session),
            str(child.fileno()),
            pass_fds=(child.fileno(),),
        )
        child.close()
        handles: list[int] = []
        try:
            _, handles, _, _ = await asyncio.to_thread(socket.recv_fds, parent, 1, 1)
            assert len(handles) == 1
            async with asyncio.timeout(15):
                while True:
                    async with database.session() as db:
                        run = await db.scalar(
                            select(RecordingRun).where(
                                RecordingRun.session_id == session,
                                RecordingRun.state == "RECORDING",
                                RecordingRun.process_info["audio_batches"].as_integer() == 1,
                            )
                        )
                    if run:
                        break
                    await asyncio.sleep(0.05)
            proc.kill()
            assert await asyncio.wait_for(proc.wait(), timeout=5) == -signal.SIGKILL
            # 压缩租约等待，监管器已退出，此时只有 FFmpeg 仍持有录制锁。
            async with database.session_factory.begin() as db:
                lease = (
                    await db.scalars(
                        select(RecordingLease).where(RecordingLease.creator_id == creator)
                    )
                ).one()
                assert lease.owner_id == str(run.id)
                lease.expires_at = (
                    await db.execute(select(func.clock_timestamp()))
                ).scalar_one() - timedelta(seconds=1)
            with (
                pytest.raises(LeaseConflict, match="持锁"),
                _claim(root, await PgLeaseStore(database).lock_scope(creator, session)),
            ):
                pytest.fail("存活的 FFmpeg 未继承录制锁")
            await reconcile_page(database, root)
            async with database.session() as db:
                assert (
                    await db.scalar(select(RecordingRun.state).where(RecordingRun.id == run.id))
                    == "RECORDING"
                )
            return run
        finally:
            for fd in handles:
                os.close(fd)
            if proc.returncode is None:
                proc.kill()
                await asyncio.wait_for(proc.wait(), timeout=5)


async def _scenario(root: Path) -> None:
    database = _database()
    try:
        creator, _, session = await create_live(database)
        run = await _crash(database, root, creator, session)
        store = PgLeaseStore(database)
        async with asyncio.timeout(10):
            while True:
                await reconcile_page(database, root)
                try:
                    end = await store.recovery_point(creator, session)
                    break
                except LeaseConflict:
                    await asyncio.sleep(0.05)
        assert end
        assert end == run.process_info["last_end_ms"]
        restored = Session(
            session,
            run.started_at,
            run_no=run.run_no,
            last_end_ms=end,
            recorder="RECONNECT_WAIT",
            needs_confirmation=True,
            gap_reason="DISCONNECT",
        )
        observed = restored.observe("LIVE", datetime.now(UTC), matched_session=session)
        later = await RecorderSupervisor(root, store).capture(
            observed, creator, synthetic(8), start_ms=end + 5000
        )
        async with database.session() as db:
            old = await db.get(RecordingRun, run.id)
            new = await db.get(RecordingRun, later.run_id)
            assert old
            assert old.state == "INTERRUPTED"
            assert old.process_info["tail_unverified"]
            assert new
            assert new.fence == old.fence + 1
            assert new.run_no == old.run_no + 1
            assert new.process_info["epoch"] != old.process_info["epoch"]
            gap = (
                await db.scalars(select(RecordingGap).where(RecordingGap.session_id == session))
            ).one()
            assert (gap.start_ms, gap.end_ms, gap.reason) == (end, end + 5000, "DISCONNECT")
    finally:
        await database.dispose()
