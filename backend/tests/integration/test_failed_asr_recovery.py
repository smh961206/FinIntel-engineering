"""未外发失败直播 ASR 的受控重试回归。"""

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import select
from test_asr_persistence import fixture

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistry,
    register_fake_provider,
)
from finintel.db.models import Document, MediaHold, RecordingRun, Task
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import ClaimedAttempt, TaskRuntime
from finintel.runtime.worker import TaskWorker
from finintel.transcription import AudioSegment
from finintel.transcription.failed_asr import retry_failed_asr
from finintel.transcription.holds import release_terminal_holds
from finintel.transcription.persistence import ASRHandler, enqueue_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("M004_APP_ASYNC_DSN"), reason="未配置临时 PG17"),
]


async def _scenario(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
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
        sealed = fixture(run_id)
        artifact = await seal_audio(database, root, sealed)
        audio = AudioSegment.from_wav(sealed.wav, run_id=run_id, seq=0, start_ms=0, sample_count=16)
        cfg = load_runtime_config(ROOT)
        runtime = TaskRuntime(database, limits=cfg.queues.limits, config=cfg)
        providers = ProviderRegistry()
        register_fake_provider(
            providers, provider=FakeProvider(FakeProviderSettings(currency="XTS"))
        )
        budgets = BudgetService(database, BudgetLimits(Decimal(100), Decimal(100), "XTS"))
        worker = TaskWorker(
            runtime,
            limits=cfg.queues.limits,
            handlers={"live_asr": ASRHandler(providers, budgets)},
        )
        failed = (
            await enqueue_asr(runtime, providers, artifact_id=artifact, audio=audio, sequence_no=0)
        ).task
        claim = await runtime.claim(task_id=failed.id, dispatch_generation=1, worker_id="fixture")
        assert isinstance(claim, ClaimedAttempt)
        await runtime.fail_attempt(
            claim,
            code="ASR_INPUT_INVALID",
            reason="音频、任务输入或识别配置不可用",
            retryable=False,
            side_effect_state="not_sent",
        )

        replacement = await retry_failed_asr(runtime, failed.id, "retry-1")
        assert replacement.task.id != failed.id
        assert replacement.task.rerun_of_task_id == failed.id
        assert replacement.task.state == "QUEUED"
        assert replacement.task.input_manifest["failed_asr_retry"]["source_task_id"] == str(
            failed.id
        )
        again = await retry_failed_asr(runtime, failed.id, "retry-2")
        assert again.task.id == replacement.task.id

        async with database.session() as db:
            holds = list(
                await db.scalars(
                    select(MediaHold)
                    .where(MediaHold.artifact_id == artifact)
                    .order_by(MediaHold.id)
                )
            )
            assert len(holds) == 2
            assert {hold.task_id for hold in holds} == {failed.id, replacement.task.id}
            assert all(hold.released_at is None for hold in holds)
            count = await db.scalar(select(Task.id).where(Task.rerun_of_task_id == failed.id))
            assert count == replacement.task.id

        assert (
            await worker.execute(
                task_id=replacement.task.id, dispatch_generation=1, worker_id="fixture"
            )
            == "completed:SUCCESS"
        )
        changed = 0
        cursor = None
        while True:
            released, cursor = await release_terminal_holds(database, after=cursor, limit=1)
            changed += released
            if cursor is None:
                break
        assert changed >= 1
        async with database.session() as db:
            holds = list(
                await db.scalars(select(MediaHold).where(MediaHold.artifact_id == artifact))
            )
            assert all(hold.released_at is not None for hold in holds)
            assert await db.scalar(
                select(Document.id).where(
                    Document.content_id == content, Document.kind == "raw_asr"
                )
            )
            original = await db.get(Task, failed.id)
            assert original
            assert original.state == "FAILED"
    finally:
        await database.dispose()


def test_failed_asr_retry_is_idempotent_and_releases_original_after_success(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path))
