"""真实 FFmpeg 清单落盘后，模拟摘要登记或写入终态前中断。"""

import asyncio
import json
import os
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_live_pipeline import synthetic

from finintel.db.models import MediaSegment, RecordingGap, RecordingLease, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.recording.lease import LeaseConflict, PgLeaseStore, Ticket
from finintel.recording.reconcile import reconcile_page
from finintel.recording.rolling import RollingPolicy
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


class InterruptedStore(PgLeaseStore):
    prefix_only: bool = False

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        if terminal == "RECONNECT_WAIT" or (self.prefix_only and "pending_final_sha256" in info):
            raise OSError("终态写入前中断")
        await super().update(ticket, info, terminal=terminal)


@pytest.mark.parametrize("prior", [False, True])
def test_short_unregistered_manifest(tmp_path: Path, prior: bool) -> None:
    asyncio.run(_verify(tmp_path, synthetic(8), prefix_only=True, short=True, prior=prior))


@pytest.mark.parametrize("prefix_only", [True, False])
def test_tail(tmp_path: Path, prefix_only: bool) -> None:
    asyncio.run(_verify(tmp_path, synthetic(80 if prefix_only else 8), prefix_only))


async def _verify(
    root: Path, source: bytes, prefix_only: bool, *, short: bool = False, prior: bool = False
) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        leases = PgLeaseStore(database)
        initial = Session(session, datetime.now(UTC))
        if prior:
            first = await RecorderSupervisor(root, leases).capture(
                initial, creator, source, start_ms=0
            )
            initial = first.session.observe("LIVE", datetime.now(UTC), matched_session=session)
        trusted = initial.last_end_ms
        store = InterruptedStore(database)
        store.prefix_only = prefix_only
        supervisor = RecorderSupervisor(
            root, store, rolling=RollingPolicy(readrate=16 if prefix_only and not short else 0)
        )
        with pytest.raises(OSError, match="终态写入"):
            await supervisor.capture(initial, creator, source, start_ms=trusted or 0)
        async with database.session_factory.begin() as db:
            lease = (
                await db.scalars(select(RecordingLease).where(RecordingLease.creator_id == creator))
            ).one()
            lease.expires_at = datetime.now(UTC) - timedelta(seconds=5)
            run = (
                await db.scalars(
                    select(RecordingRun).where(
                        RecordingRun.session_id == session, RecordingRun.ended_at.is_(None)
                    )
                )
            ).one()
            assert ("pending_final_sha256" in run.process_info) != prefix_only
            if prefix_only and not short:
                assert len(run.process_info["sealed_videos"]) == 1
        folder = root / run.id.hex
        video = folder / "video-000000.mkv"
        query = select(MediaSegment).where(MediaSegment.run_id == run.id)
        if short:
            manifest = folder / "manifest.json"
            original_manifest = manifest.read_bytes()
            original_video = video.read_bytes()
            assert original_manifest
            assert original_video
            await reconcile_page(database, root)
            await reconcile_page(database, root)
            async with database.session() as db:
                assert not await db.scalar(query)
                saved = await db.get(RecordingRun, run.id)
                assert saved
                assert saved.state == "FAILED"
                assert saved.ended_at
                assert saved.process_info["tail_unverified"] is True
                assert saved.process_info["recovered_videos"] == 0
                assert "last_end_ms" not in saved.process_info
                assert "manifest_sha256" not in saved.process_info
            await _restart(database, root, creator, run, trusted, original_manifest, source)
            assert manifest.read_bytes() == original_manifest
            assert video.read_bytes() == original_video
            return
        original = video.read_bytes()
        video.write_bytes(b"X" + original[1:])
        await reconcile_page(database, root)
        async with database.session() as db:
            assert not await db.scalar(query)
        video.write_bytes(original)
        await asyncio.gather(reconcile_page(database, root), reconcile_page(database, root))
        await reconcile_page(database, root)
        async with database.session() as db:
            segment = (await db.scalars(query)).one()
            assert segment.track == "video"
            saved = await db.get(RecordingRun, run.id)
            assert saved
            assert saved.state == ("INTERRUPTED" if prefix_only else "RECONNECT_WAIT")
            assert saved.process_info["last_end_ms"] == segment.end_ms
            assert saved.process_info["tail_unverified"] == prefix_only
            assert saved.process_info["audio_batches"] == (2 if prefix_only else 1)
        assert video.read_bytes() == original
    finally:
        await database.dispose()


async def _restart(
    database: Database,
    root: Path,
    creator: UUID,
    run: RecordingRun,
    trusted: int | None,
    original_manifest: bytes,
    source: bytes,
) -> None:
    session = run.session_id
    leases = PgLeaseStore(database)
    assert await leases.recovery_point(creator, session) == trusted
    unverified = json.loads(original_manifest)["videos"][-1]["end_ms"]
    assert unverified > (trusted or 0)
    restarted = RecorderSupervisor(root, leases)
    stale = Session(session, datetime.now(UTC), last_end_ms=unverified)
    with pytest.raises(LeaseConflict, match="封存位置"):
        await restarted.capture(stale, creator, source, start_ms=unverified)
    # 偏移来自合成输入，只有已封存前缀才能作为断流缺口的左边界。
    offset = trusted + 12000 if trusted is not None else 0
    restored = Session(session, datetime.now(UTC), last_end_ms=trusted, gap_reason="DISCONNECT")
    later = await restarted.capture(restored, creator, source, start_ms=offset)
    await reconcile_page(database, root)
    async with database.session() as db:
        new = await db.get(RecordingRun, later.run_id)
        assert new
        assert new.run_no == run.run_no + 1
        assert new.fence == run.fence + 1
        assert not await db.scalar(select(MediaSegment).where(MediaSegment.run_id == run.id))
        piece = (
            await db.scalars(select(MediaSegment).where(MediaSegment.run_id == later.run_id))
        ).one()
        assert piece.start_ms == offset
        assert piece.end_ms == later.session.last_end_ms
        gaps = (
            await db.scalars(select(RecordingGap).where(RecordingGap.session_id == session))
        ).all()
        assert [(g.start_ms, g.end_ms, g.reason) for g in gaps] == (
            [(trusted, offset, "DISCONNECT")] if trusted is not None else []
        )
    assert await leases.recovery_point(creator, session) == later.session.last_end_ms


@pytest.mark.parametrize("successor", ["disconnected", "failed", "reviewed"])
def test_closed_verified_video_backfill(tmp_path: Path, successor: str) -> None:
    asyncio.run(_backfill(tmp_path.resolve(), successor))


async def _backfill(root: Path, successor: str) -> None:
    import csv
    from dataclasses import replace

    from finintel.db.models import AuditLog, DomainEvent, LiveSession
    from finintel.recording.backfill import Evidence, backfill
    from finintel.recording.playback import playback_index
    from finintel.recording.rolling import sealed_digest
    from finintel.recording.tail import verify_tail

    failed = successor == "failed"
    reviewed = successor == "reviewed"
    cause = "CAPTURE_PAUSE" if reviewed else "DISCONNECT"
    precheck = uuid4()
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, sid = await create_live(database)
        store = InterruptedStore(database)
        store.prefix_only = True
        recorder = RecorderSupervisor(root, store, rolling=RollingPolicy(readrate=16))
        with pytest.raises(OSError, match="终态写入"):
            await recorder.capture(
                Session(sid, datetime.now(UTC)), creator, synthetic(80), start_ms=0
            )
        async with database.session_factory.begin() as db:
            lease = (
                await db.scalars(select(RecordingLease).where(RecordingLease.creator_id == creator))
            ).one()
            lease.expires_at = datetime.now(UTC) - timedelta(seconds=3)
            first = UUID(lease.owner_id)
        await reconcile_page(database, root)
        leases = PgLeaseStore(database)
        end = await leases.recovery_point(creator, sid)
        assert end
        start = end + 30000
        if failed:
            second = uuid4()
            async with database.session_factory.begin() as db:
                lease = (
                    await db.scalars(
                        select(RecordingLease).where(RecordingLease.creator_id == creator)
                    )
                ).one()
                lease.owner_id = str(second)
                lease.fence += 1
                db.add(
                    RecordingRun(
                        id=second,
                        session_id=sid,
                        run_no=2,
                        fence=lease.fence,
                        state="FAILED",
                        started_at=datetime.now(UTC),
                        ended_at=datetime.now(UTC),
                        process_info=dict(
                            synthetic=False,
                            stop_reason="PRECHECK",
                            previous_end_ms=end,
                            continued_from=str(first),
                        ),
                    )
                )
        else:
            later = await RecorderSupervisor(root, leases).capture(
                Session(
                    sid,
                    datetime.now(UTC),
                    last_end_ms=end,
                    gap_reason=cause,
                    gap_precision="WALL_CLOCK_ESTIMATE",
                ),
                creator,
                synthetic(4),
                start_ms=start,
            )
            second = later.run_id
        folder = root / first.hex
        copies = [
            Evidence(name, left, right, sealed_digest(folder / name))
            for name, left, right in csv.reader((folder / "video.csv").read_text().splitlines())
        ]
        assert len(copies) == 2
        async with database.session_factory.begin() as db:
            old = await db.get(RecordingRun, first)
            new = await db.get(RecordingRun, second)
            assert old
            assert new
            old.process_info = {
                **old.process_info,
                "synthetic": False,
                "continuous": True,
                "recovered_video_end_ms": end,
                "gaps": [],
            }
            if not failed:
                new.state = "STOPPED"
                new.process_info = {
                    **new.process_info,
                    "synthetic": False,
                    "continued_from": str(first),
                }
            if reviewed:
                lease = (
                    await db.scalars(
                        select(RecordingLease).where(RecordingLease.creator_id == creator)
                    )
                ).one()
                lease.fence += 1
                new.run_no += 1
                new.fence += 1
                await db.flush()
                db.add(
                    RecordingRun(
                        id=precheck,
                        session_id=sid,
                        run_no=2,
                        fence=new.fence - 1,
                        state="FAILED",
                        started_at=new.started_at,
                        ended_at=new.started_at,
                        process_info=dict(
                            synthetic=False,
                            stop_reason="PRECHECK",
                            previous_end_ms=end,
                            continued_from=str(first),
                        ),
                    )
                )
        with pytest.raises(LeaseConflict, match="下播"):
            await backfill(database, root, sid, {first: copies}, apply=True)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, sid)
            assert live
            live.state = "CLOSED"
            live.platform_state = "OFFLINE"
            live.ended_at = datetime.now(UTC)
        with pytest.raises(ValueError, match="摘要"):
            await backfill(
                database,
                root,
                sid,
                {first: [copies[0], replace(copies[1], sha256="0" * 64)]},
                apply=True,
            )
        assert await backfill(database, root, sid, {first: copies}) == 1
        before = await playback_index(database, sid)
        assert len(before.items) == (1 if failed else 3)
        if reviewed:
            with pytest.raises(LeaseConflict, match="人工续录"):
                await backfill(database, root, sid, {first: copies}, apply=True)
            assert await playback_index(database, sid) == before
            async with database.session_factory.begin() as db:
                new = await db.get(RecordingRun, second)
                assert new
                new.process_info = {**new.process_info, "retry_precheck_run": str(precheck)}
        assert await backfill(database, root, sid, {first: copies}, apply=True) == 1
        assert await backfill(database, root, sid, {first: copies}, apply=True) == 0
        after = await playback_index(database, sid)
        if failed:
            assert [s.kind for s in after.items] == ["VIDEO", "VIDEO"]
        else:
            assert [s.kind for s in after.items] == ["VIDEO", "VIDEO", "GAP", "VIDEO"]
            assert after.items[0] == before.items[0]
            assert after.items[-1] == before.items[-1]
            assert after.items[2].start_ms == after.items[1].end_ms
            assert after.items[2].end_ms == start
            assert after.items[2].gap_cause == cause
        async with database.session() as db:
            saved = await db.get(RecordingRun, first)
            assert saved
            assert len(verify_tail(root, saved).videos) == 2
            log = (
                await db.scalars(
                    select(AuditLog).where(
                        AuditLog.object_id == sid, AuditLog.operation == "recording.video_backfill"
                    )
                )
            ).one()
            assert log.changes["runs"][0]["original_end_ms"] == end
            event = await db.scalar(
                select(DomainEvent)
                .where(DomainEvent.object_id == sid)
                .order_by(DomainEvent.event_id.desc())
            )
            assert event
            assert event.payload["recorded_ms"] == sum(
                (s.end_ms or 0) - s.start_ms for s in after.items if s.kind == "VIDEO"
            )
    finally:
        await database.dispose()


@pytest.mark.parametrize("expired", [False, True])
def test_published_first_segment_recovered_and_reclaimable(tmp_path: Path, expired: bool) -> None:
    asyncio.run(_published_first_segment(tmp_path, expired))


async def _published_first_segment(root: Path, expired: bool) -> None:
    import subprocess

    from finintel.recording.reconcile import recover_real_prefix
    from finintel.recording.retry import automatic_retry
    from finintel.recording.rolling import RollingIndex
    from finintel.recording.supervisor import _claim, _output
    from finintel.recording.tail import verify_tail

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, session = await create_live(database)
        store = PgLeaseStore(database, auto_identity="fixture")
        with _claim(root, creator) as (_, lock_id):
            ticket = await store.acquire(
                creator,
                session,
                {
                    "synthetic": False,
                    "continuous": True,
                    "lock_id": lock_id,
                    "start_ms": 0,
                    "previous_end_ms": None,
                },
            )
            folder = root / ticket.run_id.hex
            folder.mkdir()
            await asyncio.to_thread(
                subprocess.run,
                [
                    "ffmpeg",
                    "-v",
                    "error",
                    "-f",
                    "mpegts",
                    "-i",
                    "pipe:0",
                    *_output("spool", "ts", 6),
                ],
                input=synthetic(18),
                cwd=folder,
                check=True,
                timeout=20,
            )
            checkpoint = RollingIndex(folder, ticket, 0).checkpoint(publish_live=True)
            assert checkpoint
            assert len(checkpoint["hls_tail"]) == 2
            await store.update(ticket, {**checkpoint, "media_requested": True})
            if not expired:
                await store.update(
                    ticket,
                    {"stop_reason": "FAILURE", "recoverable_failure": "RecorderProcessFailed"},
                    terminal="FAILED",
                )
        if expired:
            async with database.session() as db, db.begin():
                lease = await db.scalar(
                    select(RecordingLease).where(RecordingLease.session_id == session)
                )
                assert lease
                lease.heartbeat_at = datetime.now(UTC) - timedelta(seconds=40)
                lease.expires_at = datetime.now(UTC) - timedelta(seconds=10)
        originals = {p: p.read_bytes() for p in folder.iterdir()}
        await recover_real_prefix(database, root, session, ticket.run_id, expired=expired)
        from finintel.recording.playback import playback_index

        index = await playback_index(database, session)
        assert len(index.items) == 1
        assert index.items[0].kind == "VIDEO"
        assert index.items[0].end_ms == 12064
        async with database.session() as db:
            run = await db.get(RecordingRun, ticket.run_id)
            assert run
            assert run.state == "INTERRUPTED"
            assert run.process_info["ts_recovery"]["automatic"] is True
            assert run.process_info["recovered_video_end_ms"] == 12064
            assert verify_tail(root, run).videos[0].end_ms == 12064
            segment = await db.scalar(select(MediaSegment).where(MediaSegment.run_id == run.id))
            assert segment
            assert segment.end_ms == 12064
            retry = automatic_retry(run, "fixture", datetime.now(UTC))
            assert retry
            assert retry.anchor == run.id
        assert all(p.read_bytes() == raw for p, raw in originals.items())
        # 已登记后重复对账不新增分片。
        await recover_real_prefix(database, root, session, ticket.run_id)
        async with database.session() as db:
            assert (
                len(
                    (
                        await db.scalars(
                            select(MediaSegment).where(MediaSegment.run_id == ticket.run_id)
                        )
                    ).all()
                )
                == 1
            )
        # 停止跟踪后只对已关闭原始 TS 作显式复核，保留旧首段并追加派生尾片。
        from finintel.db.models import LiveSession
        from finintel.recording.spool_backfill import recover_stopped_spool

        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            run = await db.get(RecordingRun, ticket.run_id)
            assert live
            assert run
            live.state, live.platform_state, live.ended_at = (
                "INTERRUPTED",
                "UNKNOWN",
                datetime.now(UTC),
            )
            run.process_info = {**run.process_info, "recoverable_failure": "SpoolTimelineError"}
        preview = await recover_stopped_spool(database, root, session)
        assert preview[0].added
        assert preview[0].added.start_ms == 12064
        assert not (folder / "recovered-tail-000001.mkv").exists()
        await recover_stopped_spool(database, root, session, apply=True)
        index = await playback_index(database, session)
        assert [span.kind for span in index.items] == ["VIDEO", "VIDEO"]
        assert index.items[0].end_ms == index.items[1].start_ms == 12064
        repeated = await recover_stopped_spool(database, root, session, apply=True)
        assert repeated[0].added is None
        assert all(p.read_bytes() == raw for p, raw in originals.items())
    finally:
        await database.dispose()


@pytest.mark.parametrize(
    ("expired", "closed", "damaged"),
    [
        (False, False, False),
        (True, False, False),
        (False, True, False),
        (False, True, True),
        (False, True, "empty"),
    ],
)
def test_deferred_spool_recovers_independently_closed_video(
    tmp_path: Path, expired: bool, closed: bool, damaged: bool | str
) -> None:
    """覆盖未公布 TS 和关场时仅有 7 片录像前缀两种情形，均保留原失败事实。"""
    import subprocess
    from unittest.mock import patch

    from finintel.collection.live_sessions import notify_session
    from finintel.db.models import AuditLog, DomainEvent, LiveSession
    from finintel.recording.archive_check import audit
    from finintel.recording.playback import playback_index
    from finintel.recording.reconcile import recover_real_prefix
    from finintel.recording.rolling import RollingIndex
    from finintel.recording.supervisor import _claim, _output, verify_closed_videos
    from finintel.recording.tail import verify_tail
    from finintel.runtime.models import EventTopic

    async def exercise() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            creator, _, session = await create_live(database)
            store = PgLeaseStore(database, auto_identity="fixture")
            with _claim(tmp_path, creator) as (_, lock_id):
                ticket = await store.acquire(
                    creator,
                    session,
                    {
                        "synthetic": False,
                        "continuous": True,
                        "lock_id": lock_id,
                        "start_ms": 0,
                        "previous_end_ms": None,
                    },
                )
                folder = tmp_path / ticket.run_id.hex
                folder.mkdir()
                await asyncio.to_thread(
                    subprocess.run,
                    [
                        "ffmpeg",
                        "-v",
                        "error",
                        "-f",
                        "mpegts",
                        "-i",
                        "pipe:0",
                        *_output("video", "mkv", 4 if closed else 60),
                        *(_output("spool", "ts", 2) if closed else []),
                    ],
                    input=synthetic(32 if closed else 12),
                    cwd=folder,
                    check=True,
                    timeout=20,
                )
                if closed:
                    prefix = RollingIndex(folder, ticket, 0).checkpoint()
                    assert prefix
                    assert len(prefix["sealed_videos"]) == 7
                    await store.update(ticket, prefix)
                await store.update(
                    ticket, {"media_started": True, "media_validation_state": "PENDING"}
                )
                if not expired:
                    cause = (
                        {
                            "stop_error_type": "FlvContinuityError",
                            "stop_error_stage": "FINALIZE",
                            "input_protocol": "FLV",
                            "input_capture": {"format": "flv"},
                        }
                        if closed
                        else {"recoverable_failure": "SpoolTimelineError"}
                    )
                    await store.update(
                        ticket,
                        {"stop_reason": "FAILURE", **cause},
                        terminal="FAILED",
                    )
            if closed:
                async with database.session_factory.begin() as db:
                    live = await db.get(LiveSession, session, with_for_update=True)
                    assert live
                    live.state, live.platform_state, live.ended_at = (
                        "CLOSED",
                        "OFFLINE",
                        datetime.now(UTC),
                    )
                    await notify_session(db, live, live.ended_at)
            if expired:
                async with database.session() as db, db.begin():
                    lease = await db.scalar(
                        select(RecordingLease).where(RecordingLease.session_id == session)
                    )
                    assert lease
                    lease.heartbeat_at = datetime.now(UTC) - timedelta(seconds=40)
                    lease.expires_at = datetime.now(UTC) - timedelta(seconds=10)
            originals = {p: p.read_bytes() for p in folder.iterdir()}
            expected = None
            if closed:
                expected = await asyncio.to_thread(verify_closed_videos, folder, 0)
                assert len(expected[0]) == 8
                # 预检后完整核验仍有可能失败。不能因此把可补齐的 8 片冻结为 7 片。
                for failed in (ValueError("解码失败"), (expected[0][:-1], expected[1])):
                    with (
                        patch(
                            "finintel.recording.reconcile.verify_closed_videos",
                            side_effect=[failed],
                        ),
                        pytest.raises(LeaseConflict, match="整批录像与关场预检不符"),
                    ):
                        await recover_real_prefix(
                            database,
                            tmp_path,
                            session,
                            ticket.run_id,
                            expected_closed_videos=expected,
                        )
                async with database.session() as db:
                    assert not await db.scalar(
                        select(MediaSegment.id).where(MediaSegment.run_id == ticket.run_id)
                    )
            if closed:
                from finintel.live_read import _session_view, detail_query
                from finintel.recording.cleanup_preview import cleanup_preview
                from finintel.recording.flv_retry import retry_closed_flv

                if damaged:
                    assert expected
                    # 模拟最后一片在写入时损坏，前七片均已按滚动摘要封存。
                    path = folder / expected[0][-1].name
                    path.write_bytes(b"" if damaged == "empty" else b"truncated")
                    originals[path] = path.read_bytes()
                from finintel.notice_archive import archive_signals
                from finintel.notice_live import LiveAssessment

                async def scan_archives() -> list[str]:
                    async with database.session() as tx:
                        notices = await archive_signals(
                            tx, datetime.now(UTC) + timedelta(seconds=120), LiveAssessment()
                        )
                        return [
                            n.evidence
                            for n in notices
                            if n.object_id == session and n.reason == "RECORDING_ARCHIVE"
                        ]

                assert await scan_archives() == ["missing"]
                attempted: set[UUID] = set()
                with patch("finintel.recording.flv_retry.recording_protected", return_value=True):
                    await retry_closed_flv(database, tmp_path, attempted)
                assert not attempted
                assert not (await playback_index(database, session)).items
                # 全套临时库还可能保有别的测试创建的直播。此时必须让行，
                # 使用原有指定运行的整批预检路径完成本测试的对账验证。
                from finintel.recording.reclaim_status import recording_protected

                async with database.session() as db:
                    busy = await recording_protected(db)
                if not busy:
                    # 瞬时超时不得登记任何前缀。到期时必须重新完整核验。
                    retries: dict[UUID, tuple[int, float]] = {}
                    with (
                        patch("finintel.recording.flv_retry.time") as timer,
                        patch(
                            "finintel.recording.reconcile.verify_closed_videos",
                            side_effect=subprocess.TimeoutExpired("probe", 1),
                        ) as probe,
                    ):
                        timer.monotonic.return_value = 0
                        await retry_closed_flv(database, tmp_path, attempted, retries)
                        await retry_closed_flv(database, tmp_path, attempted, retries)
                        assert retries == {ticket.run_id: (1, 60)}
                        assert not attempted
                        probe.assert_called_once()
                    assert not (await playback_index(database, session)).items
                    # 子进程尚持原文件锁时不消耗独立核验机会。
                    with _claim(tmp_path, creator):
                        await retry_closed_flv(database, tmp_path, attempted)
                    assert not attempted
                    assert not (await playback_index(database, session)).items
                    # 开始核验后另一账号开播，必须在读取下一个批次前让行，且不消耗重试。
                    with (
                        patch(
                            "finintel.recording.flv_retry.recording_protected",
                            side_effect=[False, True],
                        ),
                        patch(
                            "finintel.recording.reconcile.verify_closed_videos",
                            side_effect=AssertionError,
                        ),
                    ):
                        await retry_closed_flv(database, tmp_path, attempted)
                    assert not attempted
                    assert not (await playback_index(database, session)).items
                with patch(
                    "finintel.recording.reconcile.recover_input", side_effect=AssertionError
                ):
                    await retry_closed_flv(database, tmp_path, attempted)
                    if busy:
                        assert not attempted
                        assert not (await playback_index(database, session)).items
                        if damaged:
                            # 共享测试库正忙，只验证让行。空闲分支在独立库执行。
                            assert all(p.read_bytes() == raw for p, raw in originals.items())
                            return
                        await recover_real_prefix(
                            database,
                            tmp_path,
                            session,
                            ticket.run_id,
                            expected_closed_videos=expected,
                        )
                    else:
                        assert attempted == {ticket.run_id}
                        assert await scan_archives() == (["partial"] if damaged else [])
                async with database.session() as db:
                    row = (await db.execute(detail_query(session))).mappings().one()
                    view = _session_view(row)
                    assert view.recording_state == ("INTERRUPTED" if damaged else "RECOVERED")
                    assert view.recording_validation_state == "PARTIAL"
                preview = await cleanup_preview(database, tmp_path, session)
                assert preview.blocks
                assert preview.releasable_bytes == 0
                assert not preview.groups
            else:
                await recover_real_prefix(
                    database,
                    tmp_path,
                    session,
                    ticket.run_id,
                    expired=expired,
                    expected_closed_videos=expected,
                )
            index = await playback_index(database, session)
            if damaged:
                assert expected
                assert len(index.items) == 7
                assert [i.end_ms for i in index.items] == [v.end_ms for v in expected[0][:-1]]
                await retry_closed_flv(database, tmp_path, set())
                assert (await playback_index(database, session)).items == index.items
                async with database.session() as db:
                    run = await db.get(RecordingRun, ticket.run_id)
                    assert run
                    assert verify_tail(tmp_path, run).videos == expected[0][:-1]
                    assert run.process_info["tail_unverified"]
                    assert "independent_video_recovery" not in run.process_info
                    proof = run.process_info["verified_prefix_recovery"]
                    assert proof["count"] == 7
                    assert proof["end_ms"] == index.items[-1].end_ms
                    updates = (
                        await db.scalars(
                            select(DomainEvent).where(
                                DomainEvent.object_id == session,
                                DomainEvent.topic == EventTopic.LIVE_RECORDING_UPDATED.value,
                                DomainEvent.payload["session_state"].astext == "CLOSED",
                            )
                        )
                    ).all()
                    assert len(updates) == 1
                    assert updates[0].payload["recorded_ms"] == index.items[-1].end_ms
                    assert proof["after_end"]["event_id"] == updates[0].event_id
                    logs = (
                        await db.scalars(
                            select(AuditLog).where(
                                AuditLog.object_id == session,
                                AuditLog.operation == "recording.verified_prefix_recovery",
                            )
                        )
                    ).all()
                    assert len(logs) == 1
                    assert logs[0].changes == {
                        "run": str(ticket.run_id),
                        **proof,
                    }
                assert all(p.read_bytes() == raw for p, raw in originals.items())
                return
            end = 32064 if closed else 12064
            assert len(index.items) == (8 if closed else 1)
            assert all(item.kind == "VIDEO" for item in index.items)
            assert index.items[-1].end_ms == end
            await recover_real_prefix(
                database, tmp_path, session, ticket.run_id, expected_closed_videos=expected
            )
            async with database.session() as db:
                run = await db.get(RecordingRun, ticket.run_id)
                assert run
                assert run.state == "INTERRUPTED"
                assert run.process_info["media_validation_state"] == "PARTIAL"
                assert verify_tail(tmp_path, run).videos[-1].end_ms == end
                audits = (
                    await db.scalars(
                        select(AuditLog).where(
                            AuditLog.object_id == session,
                            AuditLog.operation == "recording.independent_video_recovery",
                        )
                    )
                ).all()
                assert len(audits) == 1
                proof = run.process_info["independent_video_recovery"]
                assert audits[0].changes == {"run": str(ticket.run_id), **proof}
                if closed:
                    events = list(
                        await db.scalars(
                            select(DomainEvent)
                            .where(
                                DomainEvent.object_id == session,
                                DomainEvent.payload["session_state"].astext == "CLOSED",
                            )
                            .order_by(DomainEvent.event_id)
                        )
                    )
                    assert [(e.topic, e.payload["recorded_ms"]) for e in events] == [
                        (EventTopic.LIVE_ENDED.value, 0),
                        (EventTopic.LIVE_RECORDING_UPDATED.value, end),
                    ]
                    assert proof["after_end"] == {"event_id": events[1].event_id, "added_ms": end}
                else:
                    assert "after_end" not in proof
            if closed:
                assert await audit(database, tmp_path, session) == 0
            assert all(p.read_bytes() == raw for p, raw in originals.items())
        finally:
            await database.dispose()

    asyncio.run(exercise())
