"""M1-09 只读巡检的临时 PG17 验收，全部记录在隔离事务中回滚。"""

import asyncio
import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from uuid import uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from finintel.db.models import (
    AgentRun,
    BudgetPeriod,
    Document,
    DocumentVersion,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    Outbox,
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
from finintel.notice_pipeline import pipeline_signals
from finintel.pipeline_observation import PipelineObserver, ScanPage, observe_submission
from finintel.runtime.service import TaskDraft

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
