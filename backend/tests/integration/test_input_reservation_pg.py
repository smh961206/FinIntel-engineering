"""临时 PostgreSQL 17 与合成 FLV。旧派生不可用时先续录，关场后独立补登。"""

import asyncio
import errno
import os
import subprocess
from collections.abc import AsyncIterator
from datetime import UTC, datetime
from pathlib import Path

import pytest
from live_fixture import create_live, synthetic
from sqlalchemy import func, select

from finintel.collection.live_sessions import notify_session
from finintel.db.models import (
    AuditLog,
    DomainEvent,
    LiveSession,
    MediaSegment,
    RecordingGap,
    RecordingLease,
    RecordingRun,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.recording import supervisor
from finintel.recording.archive_check import check_reconnections, check_timeline
from finintel.recording.continuous_processor import Processor
from finintel.recording.deferred_archive import finalize_deferred
from finintel.recording.lease import LeaseConflict, PgLeaseStore, Ticket
from finintel.recording.playback import playback_index
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor, TrialStream
from finintel.runtime.models import EventTopic, LivePayload

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def _flv(frequency: int) -> bytes:
    return subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-f",
            "mpegts",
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
        input=synthetic(4, frequency=frequency),
        stdout=subprocess.PIPE,
        check=True,
        timeout=15,
    ).stdout


@pytest.mark.parametrize("newer_first", [False, True])
def test_raw_handoff_reconnects_before_replay_and_corrects_closed_session_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, newer_first: bool
) -> None:
    root = tmp_path.resolve()
    first, second = _flv(741), _flv(862)

    async def no_processor(*args: object) -> None:
        raise OSError(errno.EAGAIN, "模拟派生未启动")

    def forbidden(*args: object) -> None:
        pytest.fail("不允许在采集锁中重放旧原件")

    monkeypatch.setattr(Processor, "start", no_processor)
    monkeypatch.setattr(supervisor, "recover_input", forbidden)

    async def exercise() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        worker = None
        active, release = asyncio.Event(), asyncio.Event()
        tickets: list[Ticket] = []
        try:
            creator, _, sid = await create_live(database)
            store = PgLeaseStore(database, auto_identity="f" * 64, defer_archive=True)

            async def prepare(ticket: Ticket) -> None:
                tickets.append(ticket)
                await store.update(ticket, {"stop_reason": "TIMEOUT", "media_requested": True})

            async def prior_input() -> AsyncIterator[bytes]:
                yield first
                # 尾包后空等必须记为预约估算，不能算入录像时长。
                await asyncio.sleep(0.5)

            previous = await RecorderSupervisor(root, store).capture(
                Session(sid, datetime.now(UTC)),
                creator,
                TrialStream(prior_input(), True),
                start_ms=0,
                before_start=prepare,
            )
            prior_id = previous.run_id
            assert not previous.videos
            assert not (root / prior_id.hex / "video.csv").exists()
            async with database.session() as db:
                prior = await db.get(RecordingRun, prior_id)
                assert prior
                assert prior.state == "STOPPED"
                info = prior.process_info
                assert info["deferred_archive"]["kind"] == "INPUT_V1"
                assert "video_csv_sha256" not in info["deferred_archive"]
                assert info["media_validation_state"] == "PENDING"
                assert "last_end_ms" not in info
                assert not await db.scalar(
                    select(MediaSegment.id).where(MediaSegment.run_id == prior_id)
                )
            store = PgLeaseStore(
                database, continue_from=prior_id, auto_identity="f" * 64, defer_archive=True
            )
            reserved, start = await store.continuation(sid)
            assert start >= reserved > 4200

            async def resume_input() -> AsyncIterator[bytes]:
                yield second
                active.set()
                await release.wait()

            worker = asyncio.create_task(
                RecorderSupervisor(root, store).capture(
                    Session(
                        sid,
                        datetime.now(UTC),
                        last_end_ms=reserved,
                        gap_reason="DISCONNECT",
                        gap_precision="WALL_CLOCK_ESTIMATE",
                    ),
                    creator,
                    TrialStream(resume_input(), True),
                    start_ms=start,
                    before_start=prepare,
                )
            )
            await asyncio.wait_for(active.wait(), timeout=10)
            with pytest.raises(LeaseConflict):
                await store.update(tickets[0], {"media_started": True})
            await finalize_deferred(database, root, prior_id)
            async with database.session() as db:
                current = await db.get(RecordingRun, tickets[1].run_id)
                lease = await db.scalar(
                    select(RecordingLease).where(RecordingLease.creator_id == creator)
                )
                assert current
                assert not current.ended_at
                assert current.process_info["previous_end_ms"] == reserved
                assert lease
                assert lease.owner_id == str(current.id)
                assert lease.fence == tickets[1].fence > tickets[0].fence
            release.set()
            next_id = (await worker).run_id
            async with database.session() as db, db.begin():
                live = await db.get(LiveSession, sid, with_for_update=True)
                assert live
                live.state, live.platform_state = "CLOSED", "OFFLINE"
                live.ended_at = await db.scalar(select(func.clock_timestamp()))
                assert live.ended_at
                await notify_session(db, live, live.ended_at)

            order = (next_id, prior_id) if newer_first else (prior_id, next_id)
            for run_id in order:
                await finalize_deferred(database, root, run_id)
                await finalize_deferred(database, root, run_id)
            async with database.session() as db:
                runs = list(
                    await db.scalars(
                        select(RecordingRun)
                        .where(RecordingRun.session_id == sid)
                        .order_by(RecordingRun.run_no)
                    )
                )
                assert len(runs) == 2
                actual = runs[0].process_info["last_end_ms"]
                assert 3900 < actual < reserved
                assert runs[1].process_info["previous_end_ms"] == actual
                assert runs[1].process_info["previous_input_reserved_ms"] == reserved
                assert all("deferred_archive" not in run.process_info for run in runs)
                gaps = list(
                    await db.scalars(select(RecordingGap).where(RecordingGap.session_id == sid))
                )
                assert [(g.start_ms, g.end_ms) for g in gaps] == [(actual, start)]
                updates = list(
                    await db.scalars(
                        select(DomainEvent)
                        .where(
                            DomainEvent.object_id == sid,
                            DomainEvent.topic == EventTopic.LIVE_RECORDING_UPDATED.value,
                            DomainEvent.payload["session_state"].astext == "CLOSED",
                        )
                        .order_by(DomainEvent.event_id)
                    )
                )
                assert len(updates) == 2
                assert [
                    run.process_info["deferred_after_end"]["event_id"]
                    for run in sorted(runs, key=lambda r: order.index(r.id))
                ] == [event.event_id for event in updates]
                assert (
                    await db.scalar(
                        select(func.count(AuditLog.id)).where(
                            AuditLog.object_id == sid,
                            AuditLog.operation == "recording.deferred_archive",
                        )
                    )
                    == 2
                )
            index = await playback_index(database, sid)
            assert check_reconnections(index, runs) == [(actual, start)]
            assert check_timeline(index, [LivePayload.model_validate(updates[-1].payload)]) > 7800
            for key, raw in [(prior_id, first), (next_id, second)]:
                assert (root / key.hex / "capture-input.flv").read_bytes() == raw
        finally:
            release.set()
            if worker:
                await asyncio.gather(worker, return_exceptions=True)
            await database.dispose()

    asyncio.run(exercise())
