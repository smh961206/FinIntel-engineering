"""检查证据归属，伪造的响应引用不得改变关联结果。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import func, select
from test_asr_persistence import fixture

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistry,
    register_fake_provider,
)
from finintel.db.models import (
    RecordingRun,
    Task,
    TaskAttempt,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import ProcrastinateGateway
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import ClaimedAttempt, TaskRuntime
from finintel.runtime.worker import ExecutionContext, LeaseGuard, TaskWorker
from finintel.transcription import AudioSegment
from finintel.transcription.evidence import inspect_asr
from finintel.transcription.persistence import ASRHandler, enqueue_asr
from finintel.transcription.reschedule import reschedule_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_asr_evidence(tmp_path: Path) -> None:
    asyncio.run(_run(tmp_path))


async def _run(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        with pytest.raises(ValueError, match="核查范围"):
            await inspect_asr(database, uuid4())
        first = await _seed(database, root)
        second = await _seed(database, root)
        evidence = await inspect_asr(database, first)
        other = await inspect_asr(database, second)
        assert evidence.checkpoint == "VERIFIED"
        assert evidence.issues == ("REPLAY_READY",)
        (attempt,) = evidence.attempts
        assert attempt.state == "LOST"
        assert attempt.ledger_quality == "reported"
        assert attempt.reservation_state == "settled"
        assert not evidence.holds[0].released
        assert attempt.ledger_id != other.attempts[0].ledger_id
        assert evidence.holds[0].artifact_id != other.holds[0].artifact_id
        async with database.session_factory.begin() as db:
            target = await db.get(Task, first)
            source = await db.get(Task, second)
            assert target
            assert source
            target.result_manifest = dict(source.result_manifest)
        changed = await inspect_asr(database, first)
        assert changed.checkpoint == "INVALID"
        assert changed.attempts == evidence.attempts
        assert changed.holds == evidence.holds
        payload = changed.model_dump_json()
        assert str(other.attempts[0].attempt_id) not in payload
        assert "response" not in payload
        assert str(root) not in payload
    finally:
        await database.dispose()


def test_resend_evidence(tmp_path: Path) -> None:
    asyncio.run(_check_resend(tmp_path))


async def _check_resend(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        first = await _seed(database, root, resend=True)
        second = await _seed(database, root, resend=True)
        own = await inspect_asr(database, first)
        other = await inspect_asr(database, second)
        assert own.resend_ledger_id
        assert other.resend_ledger_id
        async with database.session_factory.begin() as db:
            task = await db.get(Task, first)
            assert task
            original = dict(task.result_manifest)
            task.result_manifest = {**original, "asr_resend_ledger_id": str(other.resend_ledger_id)}
        invalid = await inspect_asr(database, first)
        assert invalid.issues == ("RESEND_LEDGER_INVALID",)
        assert invalid.resend_ledger_id is None
        assert invalid.attempts == own.attempts
        assert str(other.resend_ledger_id) not in invalid.model_dump_json()
        async with database.session_factory.begin() as db:
            task = await db.get(Task, first)
            assert task
            task.result_manifest = original
        assert await inspect_asr(database, first) == own
    finally:
        await database.dispose()


async def _seed(database: Database, root: Path, *, resend: bool = False) -> UUID:
    _, _, session = await create_live(database)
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
    sealed = fixture(run_id)
    artifact = await seal_audio(database, root, sealed)
    audio = AudioSegment.from_wav(sealed.wav, run_id=run_id, seq=0, start_ms=0, sample_count=16)
    cfg = load_runtime_config(ROOT)
    runtime = TaskRuntime(database, limits=cfg.queues.limits, config=cfg)
    budgets = BudgetService(database, BudgetLimits(Decimal(100), Decimal(100), "XTS"))
    providers = ProviderRegistry()
    register_fake_provider(
        providers,
        provider=FakeProvider(
            FakeProviderSettings(currency="XTS", fault="unknown_after_send" if resend else None)
        ),
    )
    handler = ASRHandler(providers, budgets)
    manager = RecoveryManager(
        database,
        runtime,
        ProcrastinateGateway(os.environ["M004_APP_SYNC_DSN"]),
        dispatch_reconcile_seconds=1,
    )
    task = (
        await enqueue_asr(runtime, providers, artifact_id=artifact, audio=audio, sequence_no=0)
    ).task

    queued = await inspect_asr(database, task.id)
    assert queued.attempts == ()
    assert queued.checkpoint == "ABSENT"
    if resend:
        worker = TaskWorker(runtime, limits=cfg.queues.limits, handlers={"live_asr": handler})
        await worker.execute(task_id=task.id, dispatch_generation=1, worker_id="unknown")
        before = await inspect_asr(database, task.id)
        assert before.issues == ("UNKNOWN_COST",)
        assert before.resend_ledger_id is None
        reservation = before.attempts[0].reservation_id
        assert reservation
        ledger = await budgets.reconcile_unknown(
            reservation,
            actual_amount=Decimal("0.01"),
            provider="fake",
            provider_request_id=str(uuid4()),
            pricing_snapshot={},
            usage={},
            simulated=True,
        )
        settled = await inspect_asr(database, task.id)
        assert settled.issues == ("RESEND_REVIEW",)
        assert settled.resend_ledger_id is None
        assert settled.attempts[0].ledger_id == ledger.id
        assert settled.attempts[0].attempt_id == before.attempts[0].attempt_id
        current = (await runtime.get_task(task.id)).task
        await reschedule_asr(
            runtime,
            providers,
            root,
            task_id=task.id,
            revision=current.revision,
            ledger_id=ledger.id,
            approve_resend=True,
        )
        approved = await inspect_asr(database, task.id)
        assert approved.resend_ledger_id == ledger.id
        assert not approved.issues
        assert approved.attempts == settled.attempts
        assert approved.holds == before.holds
        return task.id
    claim = await runtime.claim(task_id=task.id, dispatch_generation=1, worker_id="lost")
    assert isinstance(claim, ClaimedAttempt)

    async def expire(current: ClaimedAttempt) -> None:
        async with database.session_factory.begin() as db:
            attempt = await db.get(TaskAttempt, current.attempt_id)
            assert attempt
            attempt.lease_expires_at = (
                await db.execute(select(func.clock_timestamp()))
            ).scalar_one() - timedelta(seconds=1)
        await manager.recover_expired_leases()

    guard = LeaseGuard(runtime, claim, heartbeat_seconds=1, lease_seconds=30)
    context = ExecutionContext(claim, task.kind, claim.input_manifest, guard, runtime)

    outcome = await handler.execute(context)
    assert outcome.publish
    await expire(claim)
    return task.id
