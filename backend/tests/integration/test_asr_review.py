"""只读核查跨页、安全输出、状态分类与原始凭据保留。"""

import asyncio
import os
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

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
    MediaHold,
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
from finintel.transcription.persistence import ASRHandler, enqueue_asr
from finintel.transcription.review import review_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_asr_review(tmp_path: Path) -> None:
    asyncio.run(_run(tmp_path))


async def _run(root: Path) -> None:
    db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        for limit in (0, 101):
            with pytest.raises(ValueError, match="分页"):
                await review_asr(db, limit=limit)
        await _check(db, root, False)
        await _check(db, root, True)
    finally:
        await db.dispose()


async def _check(database: Database, root: Path, unknown: bool) -> None:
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
            FakeProviderSettings(currency="XTS", fault="unknown_after_send" if unknown else None)
        ),
    )
    handler = ASRHandler(providers, budgets)
    worker = TaskWorker(runtime, limits=cfg.queues.limits, handlers={"live_asr": handler})
    manager = RecoveryManager(
        database,
        runtime,
        ProcrastinateGateway(os.environ["M004_APP_SYNC_DSN"]),
        dispatch_reconcile_seconds=1,
    )
    task = (
        await enqueue_asr(runtime, providers, artifact_id=artifact, audio=audio, sequence_no=0)
    ).task

    async def inspect() -> tuple[str, ...]:
        before = (await runtime.get_task(task.id)).task
        cursor = None
        found = []
        while True:
            page = await review_asr(database, after=cursor, limit=3)
            for item in page.items:
                assert set(item.model_dump()) == {"task_id", "state", "issues"}
                if item.task_id == task.id:
                    found.append(item.issues)
            if not page.next_cursor:
                break
            assert not cursor or page.next_cursor > cursor
            cursor = page.next_cursor
        after = (await runtime.get_task(task.id)).task
        assert after.result_manifest == before.result_manifest
        assert after.revision == before.revision
        assert after.state == before.state
        assert len(found) <= 1
        return found[0] if found else ()

    assert not await inspect()
    if unknown:
        await worker.execute(task_id=task.id, dispatch_generation=1, worker_id="unknown")
        assert await inspect() == ("UNKNOWN_COST",)
        return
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
    assert await inspect() == ("REPLAY_READY",)
    async with database.session_factory.begin() as db:
        saved = await db.get(Task, task.id)
        assert saved
        data = dict(saved.result_manifest)
        data["asr_response_v1"] = {**data["asr_response_v1"], "fence": 999}
        saved.result_manifest = data
    assert await inspect() == ("CHECKPOINT_INVALID",)
    async with database.session_factory.begin() as db:
        saved = await db.get(Task, task.id)
        assert saved
        saved.result_manifest = {
            k: v for k, v in saved.result_manifest.items() if k != "asr_response_v1"
        }
        hold = (await db.scalars(select(MediaHold).where(MediaHold.task_id == task.id))).one()
        hold.released_at = datetime.now(UTC)
    assert set(await inspect()) == {"HOLD_MISSING", "CHECKPOINT_MISSING"}
