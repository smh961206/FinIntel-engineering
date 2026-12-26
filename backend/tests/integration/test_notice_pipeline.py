"""M1-09 只读巡检的临时 PG17 验收，全部记录在隔离事务中回滚。"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.providers import ProviderRegistry
from finintel.db.models import (
    AgentRun,
    BudgetPeriod,
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    NoticeObservation,
    Notification,
    Outbox,
    PlatformAccount,
    RecordingRun,
    Setting,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_policy import STAGES, Stage, enable_standard_processing
from finintel.notice_pipeline import pipeline_signals, running_grace
from finintel.notices import sync_notices
from finintel.pipeline_observation import REGISTRY, PipelineObserver, ScanPage, observe_submission
from finintel.recording.recovery import recover_page
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import ClaimedAttempt, HeartbeatResult, TaskDraft, TaskRuntime
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome, TaskWorker

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


@asynccontextmanager
async def _fixture() -> AsyncIterator[tuple[Database, AsyncSession, LiveSession, datetime]]:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        async with database.engine.connect() as connection:
            await connection.begin()
            database.session_factory = async_sessionmaker(
                connection,
                expire_on_commit=False,
                autoflush=False,
                join_transaction_mode="create_savepoint",
            )
            _, _, sid = await create_live(database)
            async with database.session() as db:
                await enable_standard_processing(db)
                now = datetime.now(UTC) + timedelta(seconds=1)
                live = await db.get(LiveSession, sid)
                assert live
                live.ended_at = now
                live.state = "CLOSED"
                live.platform_state = "OFFLINE"
                await db.flush()
                yield database, db, live, now
    finally:
        await database.dispose()


async def _inputs(
    db: AsyncSession, live: LiveSession, now: datetime
) -> tuple[RecordingRun, MediaArtifact, TranscriptSegment, DocumentVersion]:
    run = RecordingRun(
        session_id=live.id, run_no=1, fence=1, state="STOPPED", started_at=now, ended_at=now
    )
    blob = MediaBlob(
        sha256=uuid4().hex * 2,
        relative_path=uuid4().hex,
        size_bytes=1,
        mime_type="audio/wav",
        state="ready",
        sealed_at=now,
    )
    raw = Document(kind="raw_asr", content_id=live.content_id)
    db.add_all([run, blob, raw])
    await db.flush()
    artifact = MediaArtifact(
        content_id=live.content_id,
        blob_id=blob.id,
        kind="audio",
        part_no=1,
        duration_ms=1000,
        retention_class="seven_days",
    )
    version = DocumentVersion(
        document_id=raw.id,
        revision=1,
        origin="source",
        body="测试",
        schema_version="1",
        input_hash="1" * 64,
    )
    db.add_all([artifact, version])
    await db.flush()
    raw.current_version_id = version.id
    line = TranscriptSegment(
        content_id=live.content_id,
        raw_document_id=raw.id,
        sequence_no=1,
        start_ms=1000,
        end_ms=2000,
        precision="SEGMENT",
    )
    db.add_all(
        [
            line,
            MediaSegment(
                run_id=run.id,
                artifact_id=artifact.id,
                track="audio",
                sequence_no=0,
                start_ms=0,
                end_ms=1000,
                precision="PTS",
            ),
        ]
    )
    await db.flush()
    return run, artifact, line, version


def test_candidates_need_two_matching_scans_and_stop_on_same_task_or_deleted_run() -> None:
    asyncio.run(_candidates())


async def _candidates() -> None:
    async with _fixture() as (database, db, live, now):
        run, artifact, line, raw = await _inputs(db, live, now)
        observer = PipelineObserver(dict.fromkeys(STAGES.values(), 1), now)
        drafts: dict[Stage, TaskDraft] = {}
        for kind, stage in STAGES.items():
            drafts[stage] = TaskDraft(
                task_id=uuid4(),
                kind=kind,
                queue="batch_analysis",
                workflow_key="fixture",
                workflow_version="1",
                scope_key=str(uuid4()),
                node_id=stage,
                config_signature="fixture",
                content_id=live.content_id,
                semantic_inputs={
                    "audio": {"run_id": str(run.id)},
                    "segment_id": str(line.id),
                    "raw_version_id": str(raw.id),
                    "digest": "a" * 64,
                    "base": None,
                },
                hold_artifact_id=artifact.id if stage == "asr" else None,
            )

        async def scan(when: datetime) -> None:
            for stage, draft in drafts.items():
                page = ScanPage(stage, live.id)
                with (
                    pytest.raises(OSError, match="模拟建单失败"),
                    page.tracking(),
                    observe_submission(draft),
                ):
                    raise OSError("模拟建单失败")
                observer.observe(page, when, complete=True)
                observer.success(stage, when)
            await observer.flush(database, when)

        async def missing(when: datetime) -> set[str]:
            return {
                signal.key
                for signal in await pipeline_signals(db, when)
                if signal.reason == "PIPELINE_TASK_MISSING" and signal.object_id == live.id
            }

        later = now + timedelta(seconds=90)
        await scan(now)
        assert not await missing(later)
        await scan(later)
        keys = await missing(later)
        assert len(keys) == 5
        assert keys == await missing(later)
        restarted_at = later + timedelta(seconds=1)
        restarted = PipelineObserver(observer.periods, restarted_at)
        await restarted.flush(database, restarted_at)
        assert restarted.registered
        assert keys == await missing(restarted_at)
        # 旧 Worker 的迟到成功心跳不能覆盖已交接的新进程或清空证据。
        stale = restarted_at + timedelta(seconds=1)
        for stage in drafts:
            observer.observe(ScanPage(stage, live.id), stale, complete=True)
        await observer.flush(database, stale)
        assert keys == await missing(stale)
        assert (
            await db.scalar(
                select(func.count()).select_from(Task).where(Task.content_id == live.content_id)
            )
            == 0
        )
        marker = Setting(
            key=f"history.deleted.live.{live.id}",
            value={"delete_recording_files": True, "recording_run_directories": [run.id.hex]},
        )
        db.add(marker)
        await db.flush()
        assert not await missing(later)
        db.add(
            RecordingRun(
                session_id=live.id,
                run_no=2,
                fence=2,
                state="STOPPED",
                started_at=later,
                ended_at=later,
            )
        )
        await db.flush()
        # 接回仅恢复本场的其他候选，旧运行的转写不可再提示。
        assert await missing(stale) == {key for key in keys if ".asr." not in key}
        marker.value = {"hidden": True}
        for draft in drafts.values():
            db.add(
                Task(
                    id=draft.task_id,
                    kind=draft.kind,
                    content_id=live.content_id,
                    state="QUEUED",
                    idempotency_key=draft.idempotency_key(),
                    available_at=later,
                )
            )
        await db.flush()
        assert not await missing(later)
        marker.value = {
            "delete_recording_files": True,
            "recording_run_directories": [
                row.hex
                for row in await db.scalars(
                    select(RecordingRun.id).where(RecordingRun.session_id == live.id)
                )
            ],
        }
        await db.flush()
        await restarted.discard_ineligible(database, stale)
        assert not any(key.endswith(str(live.id)) for key in restarted.rounds)
        await restarted.flush(database, stale)
        assert (
            await db.scalar(
                select(Outbox.id).where(
                    Outbox.payload["task_id"].astext.in_([str(d.task_id) for d in drafts.values()])
                )
            )
            is None
        )


def test_unknown_cost_survives_failed_history_and_pauses_do_not_hide_billing() -> None:
    asyncio.run(_billing_and_progress())


def test_audio_input_requires_repeated_failures_of_the_current_authorized_manifest(
    tmp_path: Path,
) -> None:
    asyncio.run(_audio_recovery(tmp_path))


async def _audio_recovery(root: Path) -> None:
    async with _fixture() as (database, db, live, now):
        run, _, _, _ = await _inputs(db, live, now)
        digest = "b" * 64
        run.process_info = {
            "audio_batches": 1,
            "manifest": "manifest.json",
            "manifest_sha256": digest,
            "continuous": True,
            "synthetic": False,
        }
        await db.flush()
        runtime = MagicMock(spec=TaskRuntime)
        runtime.database = database
        providers = MagicMock(spec=ProviderRegistry)
        providers.registration.return_value.provider = MagicMock(spec=DeepSeekASRProvider)
        worker = PipelineObserver({"asr": 1}, now)
        cache: dict[UUID, str] = {}

        async def poll(at: datetime) -> None:
            page = ScanPage("asr", live.id)
            with page.tracking():
                await recover_page(
                    runtime,
                    providers,
                    root,
                    real_sessions=(live.id,),
                    completed_manifests=cache,
                )
            worker.observe(page, at, complete=True)
            worker.success("asr", at)
            await worker.flush(database, at)
            assert worker.registered

        async def failures(at: datetime) -> set[str]:
            results = [s for s in await pipeline_signals(db, at) if s.object_id == live.id]
            assert all(s.reason == "PIPELINE_AUDIO_INPUT_FAILED" for s in results)
            return {s.key for s in results}

        later = now + timedelta(seconds=90)
        await poll(now)
        assert not await failures(later)
        await poll(later)
        keys = await failures(later)
        assert len(keys) == 1
        # 旧的成功标记不能代替本进程重启后的实际复核。
        run.process_info = {
            **run.process_info,
            "audio_dispatch_complete": True,
            "audio_dispatch_sha256": digest,
        }
        await db.flush()
        worker = PipelineObserver({"asr": 1}, later + timedelta(seconds=1))
        await worker.flush(database, worker.started)
        assert await failures(worker.started) == keys
        account = await db.get(PlatformAccount, live.account_id)
        assert account
        account.live_enabled = False
        await db.flush()
        assert not await failures(worker.started)
        account.live_enabled = True
        run.process_info = {**run.process_info, "manifest_sha256": "d" * 64}
        await db.flush()
        assert not await failures(worker.started)
        again = later + timedelta(seconds=2)
        await poll(again)
        assert not await failures(again)
        again += timedelta(seconds=90)
        await poll(again)
        second = await failures(again)
        assert len(second) == 1
        assert keys.isdisjoint(second)
        cache[run.id] = "d" * 64
        await poll(again + timedelta(seconds=1))
        assert await failures(again + timedelta(seconds=1)) == second
        run.process_info = {**run.process_info, "audio_dispatch_sha256": cache[run.id]}
        await db.flush()
        await poll(again + timedelta(seconds=2))
        assert not await failures(again + timedelta(seconds=2))
        cache.clear()
        await poll(again + timedelta(seconds=3))
        end = again + timedelta(seconds=93)
        await poll(end)
        assert await failures(end) == second
        db.add(
            Setting(
                key=f"history.deleted.live.{live.id}",
                value={"delete_recording_files": True, "recording_run_directories": [run.id.hex]},
            )
        )
        db.add(
            RecordingRun(
                session_id=live.id, run_no=2, fence=2, state="STOPPED", started_at=end, ended_at=end
            )
        )
        await db.flush()
        assert not await failures(end)
        runtime.create_task.assert_not_called()


def test_scan_interruption_survives_restart_until_real_success_or_scope_exit() -> None:
    asyncio.run(_restart())


async def _restart() -> None:
    async with _fixture() as (database, db, _, now):
        # 旧版登记没有 enabled 字段，校对从启动后始终未成功，总结成功过一次。
        initial = PipelineObserver({"summary": 30, "correction": 1}, now)
        last = now + timedelta(seconds=20)
        initial.success("summary", last)
        await initial.flush(database, last)

        async def inspect(at: datetime) -> dict[str, str]:
            results = [
                s for s in await pipeline_signals(db, at) if s.reason == "PIPELINE_SCAN_STALLED"
            ]
            await sync_notices(db, results, at, prefix="pipeline.scan.")
            return {s.key: s.evidence for s in results}

        outage = last + timedelta(seconds=91)
        original = await inspect(outage)
        assert set(original) == {"pipeline.scan.summary", "pipeline.scan.correction"}
        for delay in (1, 60, 120):
            at = outage + timedelta(seconds=delay)
            worker = PipelineObserver(initial.periods, at)
            await worker.flush(database, at)
            assert worker.registered
            assert await inspect(at) == original
        stale = at + timedelta(seconds=1)
        initial.success("summary", stale)
        await initial.flush(database, stale)
        # 即使启动时间相同，另一进程的成功也不能覆盖当前代。
        rival = PipelineObserver(initial.periods, at)
        rival.success("summary", stale)
        await rival.flush(database, stale)
        saved = await db.get(NoticeObservation, REGISTRY, populate_existing=True)
        assert saved
        assert saved.data["worker"] == worker.worker
        assert saved.data["scans"] == {"summary": last.isoformat()}
        assert await inspect(stale) == original
        active = list(
            await db.scalars(
                select(Notification).where(
                    Notification.incident_key.in_(original.keys()),
                    Notification.resolved_at.is_(None),
                )
            )
        )
        assert len(active) == 2
        assert all(row.occurrences == 1 for row in active)
        healthy = stale + timedelta(seconds=1)
        worker.success("summary", healthy)
        await worker.flush(database, healthy)
        assert set(await inspect(healthy)) == {"pipeline.scan.correction"}
        reconfigured = PipelineObserver({"correction": 5}, healthy + timedelta(seconds=1))
        await reconfigured.flush(database, reconfigured.started)
        assert not await inspect(reconfigured.started)
        assert all(row.resolved_at for row in active)


def test_no_deadline_needs_progress_in_current_attempt_not_a_renewed_lease() -> None:
    asyncio.run(_long_task())


def test_blocked_handler_keeps_real_lease_without_hiding_progress_or_dispatching_twice() -> None:
    asyncio.run(_blocked_handler())


async def _blocked_handler() -> None:
    async with _fixture() as (database, db, live, _):
        # 临时库共用一个回滚连接。只控制心跳时机，领取、续租和完成都走真实事务。
        tick = asyncio.Semaphore(0)
        renewed = asyncio.Semaphore(0)
        entered = asyncio.Event()
        release = asyncio.Event()
        calls: list[UUID] = []

        class ControlledRuntime(TaskRuntime):
            async def heartbeat(
                self, claim: ClaimedAttempt, *, lease_seconds: float | None = None
            ) -> HeartbeatResult:
                await tick.acquire()
                result = await super().heartbeat(claim, lease_seconds=lease_seconds)
                if result.valid:
                    renewed.release()
                return result

        class Blocked:
            async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
                calls.append(context.claim.attempt_id)
                entered.set()
                await release.wait()
                context.lease.check()
                return ExecutionOutcome(TaskState.SUCCESS, {})

        limits = load_runtime_config().queues.limits.model_copy(
            update={"lease_timeout_seconds": 600.0}
        )
        runtime = ControlledRuntime(database, limits=limits)
        draft = TaskDraft(
            kind="live.summary",
            content_id=live.content_id,
            queue="batch_analysis",
            handler="blocked",
            workflow_key="fixture",
            workflow_version="1",
            scope_key=str(live.id),
            node_id="PT-010",
            semantic_inputs={"code": "PT-010"},
            config_signature="fixture",
        )
        task = (await runtime.create_task(draft)).task
        worker = TaskWorker(
            runtime,
            limits=limits,
            handlers={"blocked": Blocked()},
            heartbeat_seconds=0.01,
        )
        work = asyncio.create_task(
            worker.execute(
                task_id=task.id,
                dispatch_generation=task.dispatch_generation,
                worker_id="test",
            )
        )
        try:
            await asyncio.wait_for(entered.wait(), timeout=5)
            updated = await db.scalar(select(Task.updated_at).where(Task.id == task.id))
            attempt = await db.get(TaskAttempt, calls[0])
            assert attempt
            assert attempt.started_at
            at = attempt.started_at + running_grace("summary")
            for _ in range(3):
                old = attempt.heartbeat_at
                tick.release()
                await asyncio.wait_for(renewed.acquire(), timeout=5)
                await db.refresh(attempt)
                assert old is not None
                assert attempt.heartbeat_at is not None
                assert attempt.heartbeat_at > old
                assert attempt.lease_expires_at is not None
                assert attempt.lease_expires_at > at
                assert await db.scalar(select(Task.updated_at).where(Task.id == task.id)) == updated
                alarms = [s for s in await pipeline_signals(db, at) if s.object_id == task.id]
                assert [s.reason for s in alarms] == ["PIPELINE_TASK_STALLED"]
                assert not work.done()
            assert calls == [attempt.id]
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(TaskAttempt)
                    .where(TaskAttempt.task_id == task.id)
                )
                == 1
            )
            assert (
                await db.scalar(
                    select(func.count())
                    .select_from(Outbox)
                    .where(
                        Outbox.topic == "task.dispatch",
                        Outbox.payload["task_id"].astext == str(task.id),
                    )
                )
                == 1
            )
        finally:
            release.set()
            result = await asyncio.wait_for(work, timeout=5)
        assert result == "completed:SUCCESS"
        assert not [s for s in await pipeline_signals(db, at) if s.object_id == task.id]


async def _long_task() -> None:
    async with _fixture() as (_, db, live, now):
        run, _, _, _ = await _inputs(db, live, now)
        jobs = {
            stage: Task(
                kind=kind,
                content_id=live.content_id,
                state="RUNNING",
                idempotency_key=str(uuid4()),
                updated_at=now,
                input_manifest={"semantic_inputs": {"audio": {"run_id": str(run.id)}}}
                if stage == "asr"
                else {},
            )
            for kind, stage in STAGES.items()
        }
        db.add_all(jobs.values())
        await db.flush()
        attempts = {
            stage: TaskAttempt(
                task_id=task.id,
                attempt_no=1,
                fence=1,
                state="RUNNING",
                started_at=now - running_grace(stage),
                heartbeat_at=now,
                lease_expires_at=now + timedelta(seconds=1000),
            )
            for stage, task in jobs.items()
        }
        db.add_all(attempts.values())
        await db.flush()

        async def stalled(at: datetime) -> set[str]:
            ids = {task.id: name for name, task in jobs.items()}
            return {
                ids[s.object_id]
                for s in await pipeline_signals(db, at)
                if s.object_id is not None
                and s.object_id in ids
                and s.reason == "PIPELINE_TASK_STALLED"
            }

        assert not await stalled(now - timedelta(seconds=1))
        assert await stalled(now) == set(jobs)
        jobs["reading"].control = "pause_requested"
        jobs["correction"].progress = Decimal("0.5")
        jobs["timeline"].deadline_at = now + timedelta(minutes=10)
        db.add(
            AgentRun(
                task_attempt_id=attempts["summary"].id,
                agent_kind="PT-010",
                input_manifest={},
                model_snapshot={"timeout_seconds": 600.0},
                created_at=attempts["summary"].started_at,
                state="RUNNING",
            )
        )
        await db.flush()
        assert await stalled(now) == {"asr"}
        db.add(
            AgentRun(
                task_attempt_id=attempts["asr"].id,
                agent_kind="ASR",
                input_manifest={},
                model_snapshot={},
                created_at=now - timedelta(seconds=90),
                finished_at=now,
                state="SUCCEEDED",
            )
        )
        await db.flush()
        assert not await stalled(now)
        later = now + running_grace("asr")
        assert await stalled(later) == {"asr", "correction"}
        db.add(
            Setting(
                key=f"history.deleted.live.{live.id}",
                value={"delete_recording_files": True, "recording_run_directories": [run.id.hex]},
            )
        )
        db.add(
            RecordingRun(
                session_id=live.id,
                run_no=2,
                fence=2,
                state="STOPPED",
                started_at=later,
                ended_at=later,
            )
        )
        await db.flush()
        assert await stalled(later) == {"correction"}


async def _billing_and_progress() -> None:
    async with _fixture() as (_, db, live, now):
        old = now - timedelta(minutes=5)

        def task(kind: str, state: str, control: str = "none") -> Task:
            return Task(
                kind=kind,
                content_id=live.content_id,
                state=state,
                control=control,
                available_at=old,
                updated_at=old,
                idempotency_key=str(uuid4()),
            )

        failed = task("live.summary", "FAILED")
        paused = task("live_segment.asr", "WAITING_DEPENDENCY", "paused")
        auth = task("live_segment.correct", "WAITING_AUTH")
        waiting = task("transcript.reading_layout", "WAITING_BUDGET")
        retry = task("live.topics", "RETRY_WAITING")
        retry.available_at = now + timedelta(seconds=30)
        stalled = task("live.summary", "QUEUED")
        running = task("live_segment.asr", "RUNNING")
        db.add_all([failed, paused, auth, waiting, retry, stalled, running])
        periods = [
            BudgetPeriod(
                kind=kind,
                period_start=old,
                period_end=now,
                currency="CNY",
                limit_amount=Decimal("10"),
            )
            for kind in ("day", "month")
        ]
        db.add_all(periods)
        await db.flush()
        attempt = TaskAttempt(
            task_id=failed.id, attempt_no=1, fence=1, state="FAILED", ended_at=now
        )
        active = TaskAttempt(
            task_id=running.id,
            attempt_no=1,
            fence=1,
            state="RUNNING",
            heartbeat_at=now,
            lease_expires_at=now + timedelta(seconds=30),
        )
        db.add_all([attempt, active])
        await db.flush()
        runs = [
            AgentRun(
                task_attempt_id=a.id,
                agent_kind="PT-010",
                model_snapshot={},
                input_manifest={},
                state=state,
            )
            for a, state in ((attempt, "UNKNOWN_EXTERNAL"), (active, "RUNNING"))
        ]
        db.add_all(runs)
        await db.flush()

        def reserve(state: str, run: AgentRun) -> UsageReservation:
            return UsageReservation(
                request_key=str(uuid4()),
                state=state,
                agent_run_id=run.id,
                estimated_amount=Decimal("0.01"),
                day_budget_id=periods[0].id,
                month_budget_id=periods[1].id,
            )

        unknown = reserve("unknown", runs[0])
        pending = reserve("submitted", runs[1])
        reconciled = [reserve("settled", runs[0]) for _ in range(49)]
        db.add_all([unknown, pending, *reconciled])
        await db.flush()

        def ledger(reservation: UsageReservation) -> UsageLedger:
            return UsageLedger(
                reservation_id=reservation.id,
                entry_key=str(uuid4()),
                provider="fixture",
                native_amount=Decimal("0.01"),
                native_currency="CNY",
                budget_amount=Decimal("0.01"),
                budget_currency="CNY",
                fx_rate=Decimal("1"),
                pricing_snapshot={},
                usage={"manual_reconciliation": True, "real_supplier_spend": True},
                quality="reconciled",
            )

        db.add_all([ledger(row) for row in reconciled])
        await db.flush()
        selected = {t.id for t in (failed, paused, auth, waiting, retry, stalled, running)}

        async def reasons(when: datetime) -> list[str]:
            return sorted(
                s.reason for s in await pipeline_signals(db, when) if s.object_id in selected
            )

        assert await reasons(now) == [
            "BILLING_UNKNOWN",
            "PIPELINE_TASK_STALLED",
            "PIPELINE_WAITING_AUTH",
            "PIPELINE_WAITING_BUDGET",
        ]
        later = now + timedelta(seconds=31)
        assert await reasons(later) == [
            "BILLING_UNKNOWN",
            "BILLING_UNSETTLED",
            "PIPELINE_LEASE_EXPIRED",
            "PIPELINE_TASK_STALLED",
            "PIPELINE_WAITING_AUTH",
            "PIPELINE_WAITING_BUDGET",
        ]
        db.add(
            Setting(
                key=f"history.deleted.live.{live.id}",
                value={"delete_recording_files": True, "recording_run_directories": []},
            )
        )
        await db.flush()
        assert await reasons(now) == ["BILLING_UNKNOWN"]
        assert unknown.state == "unknown"
        unknown.state = "settled"
        db.add(ledger(unknown))
        await db.flush()
        assert await reasons(now) == []
