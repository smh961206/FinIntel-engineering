"""离线合成 WAV。替代识别成功前后分别检查终态保护。"""

import asyncio
import os
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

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
from finintel.db.models import MediaHold, RecordingRun
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import ClaimedAttempt, TaskDraft, TaskRuntime
from finintel.runtime.worker import TaskWorker
from finintel.transcription import AudioSegment
from finintel.transcription.holds import release_terminal_holds
from finintel.transcription.persistence import ASRHandler, enqueue_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.environ.get("M004_APP_ASYNC_DSN"), reason="未配置临时 PG17"),
]


def test_terminal_holds(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path))


async def _scenario(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        await _verify(database, root)
    finally:
        await database.dispose()


async def _verify(database: Database, root: Path) -> None:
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
    register_fake_provider(providers, provider=FakeProvider(FakeProviderSettings(currency="XTS")))
    budgets = BudgetService(database, BudgetLimits(Decimal(100), Decimal(100), "XTS"))
    worker = TaskWorker(
        runtime, limits=cfg.queues.limits, handlers={"live_asr": ASRHandler(providers, budgets)}
    )
    first = (
        await enqueue_asr(runtime, providers, artifact_id=artifact, audio=audio, sequence_no=0)
    ).task
    await runtime.request_cancel(first.id, reason="测试终止")

    async def alternate(generation: int, sequence: int = 0) -> UUID:
        spec = dict(first.input_manifest["semantic_inputs"])
        spec["sequence_no"] = sequence
        draft = TaskDraft(
            kind=first.kind,
            queue="realtime_asr",
            workflow_key="live_segment",
            workflow_version=cfg.dags.version,
            scope_key=f"{content}:1:{sequence}",
            node_id="asr",
            semantic_inputs=spec,
            config_signature=str(spec["signature"]),
            content_id=content,
            handler="live_asr",
            hold_artifact_id=artifact,
            external_side_effects=True,
            rerun_generation=generation,
        )
        return (await runtime.create_task(draft)).task.id

    async def failed(generation: int, effect: str, retryable: bool = False) -> UUID:
        task_id = await alternate(generation)
        claim = await runtime.claim(task_id=task_id, dispatch_generation=1, worker_id="fixture")
        assert isinstance(claim, ClaimedAttempt)
        await runtime.fail_attempt(
            claim, code="TEST", reason="模拟失败", retryable=retryable, side_effect_state=effect
        )
        return task_id

    never_sent = await failed(1, "not_sent")
    unknown = await failed(2, "unknown")
    retry = await failed(3, "not_sent", True)
    different = await alternate(4, 1)
    await runtime.request_cancel(different, reason="其他序号")
    async with database.session_factory.begin() as db:
        db.add(MediaHold(task_id=first.id, artifact_id=artifact, reason="backup"))

    async def sweep() -> int:
        cursor = None
        count = 0
        while True:
            changed, cursor = await release_terminal_holds(database, after=cursor, limit=1)
            count += changed
            if cursor is None:
                return count

    assert await sweep() == 0
    winner = await alternate(5)
    assert (
        await worker.execute(task_id=winner, dispatch_generation=1, worker_id="fixture")
        == "completed:SUCCESS"
    )
    assert sum(await asyncio.gather(sweep(), sweep())) == 2
    assert await sweep() == 0
    async with database.session() as db:
        rows = (await db.scalars(select(MediaHold).where(MediaHold.artifact_id == artifact))).all()
        assert {h.task_id for h in rows if h.released_at is not None} == {
            first.id,
            never_sent,
            winner,
        }
        assert {h.task_id for h in rows if h.released_at is None} == {
            first.id,
            unknown,
            retry,
            different,
        }
