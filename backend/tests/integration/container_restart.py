"""仅由 test_m1_pipeline.sh --container-restart 在临时采集容器内执行。"""

import asyncio
import os
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from live_fixture import create_live, synthetic
from sqlalchemy import select

from finintel.db.models import LiveSession, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.archive_check import check_clip
from finintel.recording.lease import LeaseConflict, PgLeaseStore, Ticket
from finintel.recording.playback import _videos, playback_index
from finintel.recording.reconcile import reconcile_expired, reconcile_page
from finintel.recording.retry import automatic_retry
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream

ROOT = Path(os.getenv("M102_ROOT") or "/tmp/m102-restart")
MARKER = ROOT / "checkpoint"


AUTO = os.getenv("M102_CASE") in ("--auto-restart", "--container-recreate")


async def fixture_stream(seconds: int, *, block: bool = False) -> AsyncIterator[bytes]:
    raw = await asyncio.to_thread(synthetic, seconds)
    flv = await asyncio.to_thread(
        subprocess.run,
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            "pipe:0",
            "-c",
            "copy",
            "-bsf:a",
            "aac_adtstoasc",
            "-f",
            "flv",
            "pipe:1",
        ],
        input=raw,
        capture_output=True,
        check=True,
    )
    yield flv.stdout
    if block:
        await asyncio.Event().wait()


async def prepare(ticket: Ticket) -> None:
    assert ticket.trial


class ContinuousInput(RecorderSupervisor):
    async def _feed(self, process: asyncio.subprocess.Process, source: bytes) -> None:
        assert process.stdin
        process.stdin.write(source)
        await process.stdin.drain()
        # 模拟仍在等待下一帧的上游，避免 FFmpeg 在故障注入前封存尾片。
        await process.wait()


async def record(db: Database) -> None:
    await asyncio.to_thread(ROOT.mkdir, mode=0o700)
    creator, _, sid = await create_live(db)
    store = PgLeaseStore(db, auto_identity="fixture" if AUTO else None)
    recorder = ContinuousInput(ROOT, store)
    source: bytes | TrialStream
    if AUTO:
        # 合成输入加速送达，回拨测试场次原点，保留数据库真实租约。
        async with db.session_factory.begin() as tx:
            live = await tx.get(LiveSession, sid)
            assert live
            live.clock_origin_at -= timedelta(seconds=80)
        source = TrialStream(fixture_stream(80, block=True), continuous=True)
    else:
        source = await asyncio.to_thread(synthetic, 80)
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(
            recorder.capture(
                Session(sid, datetime.now(UTC)),
                creator,
                source,
                start_ms=0,
                before_start=prepare if AUTO else None,
            )
        )
        while True:
            async with db.session() as tx:
                run = await tx.scalar(select(RecordingRun).where(RecordingRun.session_id == sid))
            if run and run.state == "RECORDING" and run.process_info.get("sealed_videos"):
                assert run.process_info["audio_batches"] == 2
                assert await asyncio.to_thread((ROOT / run.id.hex / "video-000001.mkv").exists)
                if AUTO:
                    await store.update(
                        Ticket(creator, sid, run.id, run.run_no, run.fence, True),
                        {"media_requested": True, "reconnect_attempt": 0},
                    )
                await asyncio.to_thread(MARKER.write_text, f"{creator} {sid} {run.id}")
                print("READY", flush=True)
                break
            await asyncio.sleep(0.2)


async def recover(db: Database) -> None:
    creator, sid, rid = map(UUID, (await asyncio.to_thread(MARKER.read_text)).split())
    if AUTO:
        await recover_auto(db, creator, sid, rid)
        return
    store = PgLeaseStore(db)
    # 使用数据库实际租约，重启不能提前接管，也不人为缩短到期时间。
    await reconcile_page(db, ROOT)
    try:
        await store.recovery_point(creator, sid)
    except LeaseConflict:
        print("旧租约保护有效", flush=True)
    else:
        raise AssertionError("重启后未验证租约保护窗口")
    async with asyncio.timeout(45):
        while True:
            await reconcile_page(db, ROOT)
            try:
                end = await store.recovery_point(creator, sid)
                break
            except LeaseConflict:
                await asyncio.sleep(0.5)
    async with db.session() as tx:
        prior = await tx.get(RecordingRun, rid)
        assert prior
        assert prior.state == "INTERRUPTED"
        assert prior.process_info["tail_unverified"]
        assert prior.process_info["recovered_videos"] == 1
        assert end
        assert end == prior.process_info["last_end_ms"]
    # 旧代即使持有原票据也不能续写。模拟再次确认同场 LIVE，注入五秒媒体空档。
    old = Ticket(creator, sid, rid, prior.run_no, prior.fence)
    resumed = Session(
        sid,
        prior.started_at,
        run_no=prior.run_no,
        last_end_ms=end,
        recorder="RECONNECT_WAIT",
        needs_confirmation=True,
        gap_reason="DISCONNECT",
    )
    observed = resumed.observe("LIVE", datetime.now(UTC), matched_session=sid)
    later = await RecorderSupervisor(ROOT, store).capture(
        observed, creator, await asyncio.to_thread(synthetic, 8), start_ms=end + 5000
    )
    try:
        await store.update(old, {"last_end_ms": 0})
    except LeaseConflict:
        pass
    else:
        raise AssertionError("旧代写入未被拒绝")
    await reconcile_page(db, ROOT)
    async with db.session() as tx:
        current = await tx.get(RecordingRun, later.run_id)
        assert current
        assert current.run_no == prior.run_no + 1
        assert current.fence == prior.fence + 1
        assert current.process_info["epoch"] != prior.process_info["epoch"]
        assert current.process_info["lock_id"] == prior.process_info["lock_id"]
    first, gap, last = (await playback_index(db, sid)).items
    assert (first.kind, first.start_ms, first.end_ms) == ("VIDEO", 0, end)
    assert (gap.kind, gap.start_ms, gap.end_ms, gap.gap_cause) == (
        "GAP",
        end,
        end + 5000,
        "DISCONNECT",
    )
    assert (last.kind, last.start_ms, last.end_ms) == ("VIDEO", end + 5000, later.videos[-1].end_ms)
    assert await asyncio.to_thread((ROOT / rid.hex / "video-000001.mkv").exists)
    async with db.session() as tx:
        rows = (await tx.execute(_videos(sid))).all()
    assert {row[0].id for row in rows} == {first.segment_id, last.segment_id}
    for segment, _, blob, run, _ in rows:
        await asyncio.to_thread(
            check_clip, ROOT, blob, segment.start_ms - run.process_info["start_ms"]
        )
    print("PASS: 续录及前后片解码通过，未核验尾片保留，回放缺口(ms)", end, end + 5000)


async def recover_auto(db: Database, creator: UUID, sid: UUID, rid: UUID) -> None:
    await reconcile_expired(db, ROOT)
    async with db.session() as tx:
        prior = await tx.get(RecordingRun, rid)
        assert prior
        assert not prior.ended_at
    async with asyncio.timeout(45):
        while True:
            await asyncio.sleep(0.5)
            await reconcile_expired(db, ROOT)
            async with db.session() as tx:
                prior = await tx.get(RecordingRun, rid)
                assert prior
                if prior.ended_at:
                    break
    assert prior.state == "INTERRUPTED"
    assert prior.process_info["tail_unverified"]
    assert prior.process_info["recovered_videos"] == 1
    retry = automatic_retry(prior, "fixture", datetime.now(UTC))
    assert retry
    assert retry.anchor == rid
    assert retry.attempt == 1
    store = PgLeaseStore(db, auto_identity="fixture", continue_from=rid, resume=retry)
    end, start = await store.continuation(sid)
    assert end == prior.process_info["recovered_video_end_ms"]
    assert start > end
    session = Session(
        sid,
        prior.started_at,
        last_end_ms=end,
        gap_reason="DISCONNECT",
        gap_precision="WALL_CLOCK_ESTIMATE",
    )
    later = await RecorderSupervisor(ROOT, store).capture(
        session,
        creator,
        TrialStream(fixture_stream(8), continuous=True),
        start_ms=start,
        before_start=prepare,
    )
    async with db.session() as tx:
        current = await tx.get(RecordingRun, later.run_id)
        assert current
        assert current.fence == prior.fence + 1
        assert current.process_info["epoch"] != prior.process_info["epoch"]
        assert current.process_info["lock_id"] == prior.process_info["lock_id"]
        rows = (await tx.execute(_videos(sid))).all()
    first, gap, last = (await playback_index(db, sid)).items
    assert (first.end_ms, gap.start_ms, gap.end_ms, gap.gap_cause, last.start_ms) == (
        end,
        end,
        start,
        "DISCONNECT",
        start,
    )
    assert len(rows) == 2
    for segment, _, blob, run, _ in rows:
        await asyncio.to_thread(
            check_clip, ROOT, blob, segment.start_ms - run.process_info["start_ms"]
        )
    assert await asyncio.to_thread((ROOT / rid.hex / "video-000001.mkv").exists)
    action = "容器重建" if os.getenv("M102_CASE") == "--container-recreate" else "容器重启"
    print(f"PASS: 常态录制合成 FLV 跨{action}自动接管并解码通过，原尾片保留，缺口(ms)", end, start)


async def main() -> None:
    if not __debug__ or os.getpid() != 1:
        raise RuntimeError("要求临时容器以 Python 作为入口并启用断言")
    db = Database(DatabaseSettings(dsn=os.environ["M102_TEMP_DSN"]))
    try:
        async with asyncio.timeout(60):
            if await asyncio.to_thread(MARKER.exists):
                await recover(db)
            else:
                await record(db)
    finally:
        await db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
