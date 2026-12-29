"""M1-14 持续到件与混合费用中断。短窗与独立长窗只用全新 PG17 数据卷。"""

from __future__ import annotations

import asyncio
import multiprocessing
import os
import tempfile
from collections import Counter
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
import test_worker_backlog_pg as backlog
from live_fixture import create_live
from sqlalchemy import func, select, text
from test_asr_persistence import fixture
from test_runtime_integration import draft
from test_worker_catchup_pg import _isolated_database, _pending, _runtime
from test_worker_resume import ROOT, Piece, SessionQueue, _drain, _enqueue, _interrupt, _verify

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistry,
    register_fake_provider,
)
from finintel.db.models import (
    DocumentVersion,
    RecordingRun,
    TaskAttempt,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import _QueueWorker
from finintel.entrypoints.worker_control import WorkerControl, request
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import TaskControlRevoked
from finintel.runtime.queue import OutboxDispatcher
from finintel.runtime.recovery import RecoveryManager, RecoveryReport
from finintel.runtime.worker import (
    ExecutionContext,
    ExecutionOutcome,
    FakeTaskHandler,
    build_runtime_worker,
)
from finintel.transcription import AudioSegment
from finintel.transcription.checkpoint import KEY
from finintel.transcription.persistence import ASRHandler

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.getenv("M004_APP_SYNC_DSN") and os.getenv("M004_APP_ASYNC_DSN")),
        reason="需要独立 PG17",
    ),
]
batch = backlog.batch


def _check_target() -> None:
    backlog._check_fixture_dsn()
    expected = os.environ["M004_APP_SYNC_DSN"].replace("postgresql:", "postgresql+psycopg:")
    if os.environ["M004_APP_ASYNC_DSN"] != expected:
        pytest.fail("队列与业务临时库不一致", pytrace=False)


async def _publish(database: Database, queue: SessionQueue) -> None:
    dispatcher = OutboxDispatcher(database, queue)
    while True:
        report = await dispatcher.dispatch_once()
        assert report.failed == 0
        if not report.claimed:
            return


def test_three_waves_complete_old_and_new(batch: backlog.Batch) -> None:
    _check_target()
    asyncio.run(_waves(batch, arrivals=2))


def test_overload_preserves_progress_and_drains_after_input_stops(batch: backlog.Batch) -> None:
    """三轮到达量超过每轮释放上限。逐批核对存量、新到、净积压和最终派发代次。"""
    _check_target()
    asyncio.run(_waves(batch, arrivals=6))


async def _waves(batch: backlog.Batch, *, arrivals: int, long_window: bool = False) -> None:
    # 长窗仅通过独立入口运行。每半窗各十轮，避开起点、中点和终点。
    waves = 20 if long_window else 3
    initial = waves * 2 + 2
    dsn = os.environ["M004_APP_SYNC_DSN"]
    async with _isolated_database(window_seconds=720 if long_window else 15) as database:
        queue = SessionQueue(dsn, source="batch_analysis")
        worker = build_runtime_worker(
            database=database, queue_database_url=dsn, config=load_runtime_config(ROOT)
        )
        scheduler = _runtime(database)

        async def arrive(count: int, priority: int) -> set[UUID]:
            async with database.session_factory.begin() as db:
                now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
                jobs = [_pending(now, priority=priority) for _ in range(count)]
                db.add_all(jobs)
            keys = {job.id for job in jobs}
            queue.ids.update(keys)
            batch.ids.extend(keys)
            return keys

        original = await arrive(initial, 0)
        base = batch.observe()
        assert {t.id for t in base.tasks} == {str(key) for key in original}
        loop = asyncio.get_running_loop()
        start = loop.time()
        for wave in range(1, waves + 1):
            if long_window:
                await asyncio.sleep(start + (wave - 0.5) * 30 - loop.time())
            incoming = await arrive(arrivals, 95)
            if wave == 3:
                scheduler = _runtime(database)  # 丢弃扫描游标
            assert await scheduler.release_waiting_tasks(limit=4) == 4
            await _publish(database, queue)
            await _drain(worker, queue)
            snap = batch.observe(base)
            result = batch.script.report(snap, base)
            assert result["exit_code"] == 2
            assert result["old"]["success"] == 2 * wave
            assert result["new"]["success"] == 2 * wave
            assert result["new"]["unfinished"] == (arrivals - 2) * wave
            stage = result["stages"]["other"]
            assert stage["backlog_delta"] == (arrivals - 4) * wave
            assert stage["completed"] == 4 * wave
            # 每轮都有两件当轮新任务成功，不能用较早到达的任务冒充本轮推进。
            completed = {t.id for t in snap.tasks if t.state == "SUCCESS"}
            assert len({str(key) for key in incoming} & completed) == 2

        if long_window:
            # 不修改 PG 采样时间或脚本阈值，最后两件期初任务在完整窗口内未被调度。
            assert result["elapsed_s"] < 600
            await asyncio.sleep(start + 601 - loop.time())
            observed = batch.script.report(batch.observe(base), base)
            assert observed["watch_window_s"] == 600
            assert observed["elapsed_s"] >= 600
            assert observed["exit_code"] == 3
            assert observed["alerts"] == ["stalled_tasks", "sustained_backlog_growth"]
            assert observed["old"]["unfinished"] == observed["old"]["due_waiting"] == 2
            assert observed["old"]["oldest_due"]["due_wait_s"] >= 600
            assert observed["new"]["unfinished"] == observed["new"]["due_waiting"] == 80
            assert observed["new"]["future_waiting"] == 0
            assert observed["stages"]["other"]["backlog_delta"] == 40

        # 停止注入后仍按原限额收尾。核验范围完成不能代替队列清空。
        remaining = initial + waves * (arrivals - 4)
        while remaining:
            released = min(remaining, 4)
            assert await scheduler.release_waiting_tasks(limit=4) == released
            await _publish(database, queue)
            await _drain(worker, queue)
            remaining -= released
            result = batch.script.report(batch.observe(base), base)
            assert result["old"]["success"] == initial
            assert result["new"]["unfinished"] == remaining
            assert result["stages"]["other"]["backlog_delta"] == remaining - initial
            if not long_window or remaining == 0:
                assert result["exit_code"] == 0
            else:
                assert set(result["alerts"]) <= {"stalled_tasks", "sustained_backlog_growth"}
        assert result["new"]["success"] == waves * arrivals
        assert not await scheduler.release_waiting_tasks(limit=4)
        async with database.session() as db:
            rows = await db.execute(
                select(
                    TaskAttempt.task_id, TaskAttempt.state, TaskAttempt.dispatch_generation
                ).where(TaskAttempt.task_id.in_(queue.ids))
            )
            assert Counter(rows) == Counter((key, "SUCCEEDED", 1) for key in queue.ids)
            assert len(queue.ids) == initial + waves * arrivals


def _handler(database: Database) -> tuple[ProviderRegistry, FakeProvider, ASRHandler]:
    providers = ProviderRegistry()
    fake = register_fake_provider(
        providers, provider=FakeProvider(FakeProviderSettings(currency="XTS"))
    )
    limits = BudgetLimits(Decimal(100), Decimal(100), "XTS")
    return providers, fake, ASRHandler(providers, BudgetService(database, limits))


def _lost_worker(settled: UUID, submitted: UUID) -> None:
    async def run() -> None:
        _check_target()
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        _, fake, handler = _handler(database)
        runtime = _runtime(database)
        with patch.object(fake, "transcribe", wraps=fake.transcribe) as sent:
            await _interrupt(runtime, handler, settled, "before_publish")
            await _interrupt(runtime, handler, submitted, "before_settle")
            assert sent.await_count == 2
            os._exit(41)  # 不执行应用清理，不向新进程传递任何响应或断点

    asyncio.run(run())


def test_process_exit_preserves_mixed_asr_costs(tmp_path: Path, batch: backlog.Batch) -> None:
    _check_target()
    asyncio.run(_mixed_costs(tmp_path, batch))


async def _mixed_costs(root: Path, batch: backlog.Batch) -> None:
    dsn = os.environ["M004_APP_SYNC_DSN"]
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        async with asyncio.timeout(45):
            async with database.session() as db:
                assert await db.scalar(text("SHOW fsync")) == "on"
                assert await db.scalar(text("SHOW synchronous_commit")) == "on"
            _, content, session = await create_live(database)
            run_id = uuid4()
            async with database.session_factory.begin() as db:
                db.add(
                    RecordingRun(
                        id=run_id,
                        session_id=session,
                        run_no=1,
                        fence=1,
                        state="RECORDING",
                        started_at=datetime.now(UTC),
                    )
                )
            queue = SessionQueue(dsn)
            providers, fake, handler = _handler(database)
            worker = build_runtime_worker(
                database=database,
                queue_database_url=dsn,
                config=load_runtime_config(ROOT),
                handlers={"live_asr": handler},
            )
            pieces = []
            for seq in range(2):
                sealed = replace(fixture(uuid4()), run_id=run_id, seq=seq, start_ms=seq)
                artifact = await seal_audio(database, root, sealed)
                audio = AudioSegment.from_wav(
                    sealed.wav,
                    run_id=run_id,
                    seq=seq,
                    start_ms=seq,
                    sample_count=sealed.sample_count,
                )
                key = await _enqueue(worker.runtime, providers, artifact, audio)
                queue.ids.add(key)
                batch.ids.append(key)
                pieces.append(Piece(key, artifact, audio))
            await _publish(database, queue)
            settled, submitted = pieces
            process = multiprocessing.get_context("spawn").Process(
                target=_lost_worker, args=(settled.task, submitted.task)
            )
            process.start()
            try:
                await asyncio.to_thread(process.join, 20)
                assert process.exitcode == 41
            finally:
                if process.is_alive():
                    process.kill()
                    process.join()
                process.close()

            base = batch.observe()
            assert len(base.tasks) == 2
            assert all(t.state == "RUNNING" for t in base.tasks)
            assert sum(t.submitted for t in base.tasks) == 1
            checkpoint = (await worker.runtime.get_task(settled.task)).task.result_manifest[KEY]
            async with database.session_factory.begin() as db:
                ledger = (
                    await db.execute(
                        select(UsageLedger.id)
                        .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
                        .where(UsageReservation.agent_run_id == UUID(checkpoint["run_id"]))
                    )
                ).scalar_one()
                now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
                attempts = (
                    await db.scalars(select(TaskAttempt).where(TaskAttempt.task_id.in_(queue.ids)))
                ).all()
                assert len(attempts) == 2
                for attempt in attempts:
                    attempt.lease_expires_at = now - timedelta(seconds=1)
            recovery = RecoveryManager(
                database, worker.runtime, queue, dispatch_reconcile_seconds=60
            )
            with patch.object(fake, "transcribe", wraps=fake.transcribe) as sent:
                first = await recovery.startup_recovery()
                assert (
                    first.expired_leases,
                    first.safe_retries,
                    first.unknown_side_effect_holds,
                ) == (2, 1, 1)
                await _publish(database, queue)
                await _drain(worker, queue)
                assert await recovery.startup_recovery() == RecoveryReport()
                with pytest.raises(TaskControlRevoked):
                    await worker.runtime.retry_now(submitted.task)
                sent.assert_not_awaited()

            final = (await worker.runtime.get_task(settled.task)).task.result_manifest
            assert final["replayed"] is True
            assert final["ledger_id"] == str(ledger)
            async with database.session() as db:
                version = await db.get(DocumentVersion, UUID(final["raw_version_id"]))
                assert version
                assert version.payload == checkpoint["response"]
                assert str(version.agent_run_id) == checkpoint["run_id"]
            result = batch.script.report(batch.observe(base), base)
            assert result["exit_code"] == 3
            assert result["old"]["success"] == 1
            assert result["old"]["reconciliation_required"] == 1
            assert result["old"]["reservations"]["unknown"] == 1
            await _verify(database, content, pieces, unknown=True, lost=frozenset({0, 1}))
    finally:
        await database.dispose()


def test_drain_renews_business_lease_and_leaves_next_job() -> None:
    _check_target()
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        asyncio.run(_drain_lease(Path(folder) / "worker.sock"))


async def _drain_lease(path: Path) -> None:
    dsn = os.environ["M004_APP_SYNC_DSN"]
    control = WorkerControl()
    queue = SessionQueue(dsn, source="batch_analysis")
    started = asyncio.Event()
    release = asyncio.Event()

    class HeldJob(FakeTaskHandler):
        async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
            started.set()
            await release.wait()
            return await super().execute(context)

    async with _isolated_database() as database:
        config = load_runtime_config(ROOT)
        limits = config.queues.limits.model_copy(
            update={"lease_timeout_seconds": 2.0, "heartbeat_seconds": 0.25}
        )
        queues = config.queues.model_copy(update={"limits": limits})
        worker = build_runtime_worker(
            database=database,
            queue_database_url=dsn,
            config=config.model_copy(update={"queues": queues}),
            handlers={"fake": HeldJob()},
        )

        def consumer(name: str) -> _QueueWorker:
            return _QueueWorker(
                app=worker.app,
                name=name,
                queues=[queue.name],
                concurrency=1,
                wait=True,
                listen_notify=True,
                install_signal_handlers=False,
                fetch_job_polling_interval=0.1,
                update_heartbeat_interval=0.25,
                stalled_worker_timeout=3,
                shutdown_graceful_timeout=None,
                delete_jobs="never",
            )

        async def submit() -> UUID:
            task = (await worker.runtime.create_task(draft(work_ms=1))).task
            queue.ids.add(task.id)
            await _publish(database, queue)
            return task.id

        async def attempt(key: UUID) -> TaskAttempt:
            async with database.session() as db:
                return (
                    await db.scalars(select(TaskAttempt).where(TaskAttempt.task_id == key))
                ).one()

        owner = uuid4().hex
        first = await submit()
        async with worker.app.open_async(), asyncio.TaskGroup() as group:
            group.create_task(control.serve(consumer, path))
            try:
                await started.wait()
                before = await attempt(first)
                initial = before.lease_expires_at
                assert initial
                assert before.worker_id == control.worker_id
                drain = group.create_task(
                    request(["drain", "--owner", owner, "--timeout", "10"], path)
                )
                while (await request(["status"], path))[1]["state"] != "draining":
                    assert not drain.done()
                    await asyncio.sleep(0.02)
                second = await submit()
                # 按 PG 时钟跨过首次租期。仅在原 Attempt 的心跳也跨过此刻时继续。
                while True:
                    active = await attempt(first)
                    if active.heartbeat_at and active.heartbeat_at > initial:
                        break
                    assert not drain.done()
                    await asyncio.sleep(0.1)
                assert active.id == before.id
                assert active.state == "RUNNING"
                assert active.lease_expires_at
                assert active.lease_expires_at > active.heartbeat_at
                recovery = RecoveryManager(
                    database, worker.runtime, queue, dispatch_reconcile_seconds=60
                )
                assert await recovery.recover_expired_leases(task_id=first) == (0, 0, 0, 0, 0)
                assert not drain.done()
                release.set()
                assert await drain == (
                    True,
                    {"state": "drained", "worker_id": control.worker_id, "owner": owner},
                )
                assert (await attempt(first)).state == "SUCCEEDED"
                assert not (await request(["resume", "--owner", uuid4().hex], path))[0]
                assert (await request(["status"], path))[1]["state"] == "drained"
                assert (await worker.runtime.get_task(second)).task.state == "QUEUED"
                async with database.session() as db:
                    assert (
                        await db.scalar(select(TaskAttempt.id).where(TaskAttempt.task_id == second))
                        is None
                    )
            finally:
                release.set()
                control.terminate()

        successor = build_runtime_worker(database=database, queue_database_url=dsn, config=config)
        await _drain(successor, queue)
        after = await attempt(second)
        assert after.worker_id != control.worker_id
        assert after.state == "SUCCEEDED"
        assert after.dispatch_generation == 1
