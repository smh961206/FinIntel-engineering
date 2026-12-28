"""M1-14 / AT-004：独立 PG17 中断续接。仅合成 WAV 和 Fake ASR，使用真实队列。"""

import asyncio
import os
from collections import Counter
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import pytest
from live_fixture import create_live
from sqlalchemy import Nullable, func, select
from test_asr_persistence import fixture

from finintel.ai.budget import BudgetLimits, BudgetService
from finintel.ai.models import ASRRequest, ASRResponse
from finintel.ai.providers import (
    FakeProvider,
    FakeProviderSettings,
    ProviderRegistry,
    register_fake_provider,
)
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    DomainEvent,
    MediaHold,
    Outbox,
    RecordingRun,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.live_media import seal_audio
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import StaleDispatchGeneration, TaskControlRevoked
from finintel.runtime.models import EventTopic
from finintel.runtime.queue import OutboxDispatcher, ProcrastinateGateway, QueueDeferResult
from finintel.runtime.recovery import RecoveryManager
from finintel.runtime.service import UNKNOWN_SIDE_EFFECT_REASON, ClaimedAttempt, TaskRuntime
from finintel.runtime.worker import (
    ExecutionContext,
    ExecutionOutcome,
    LeaseGuard,
    RuntimeWorkerApp,
    build_runtime_worker,
)
from finintel.transcription import AudioSegment
from finintel.transcription.checkpoint import KEY
from finintel.transcription.persistence import ASRHandler, enqueue_asr

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(
        not (os.getenv("M004_APP_ASYNC_DSN") and os.getenv("M004_APP_SYNC_DSN")),
        reason="需要已迁移并初始化队列的临时 PG17",
    ),
]


@dataclass(frozen=True)
class Piece:
    task: UUID
    artifact: UUID
    audio: AudioSegment


class SessionQueue(ProcrastinateGateway):
    """仅为本用例的任务隔离物理队列，避免消费其他用例遗留的消息。"""

    def __init__(self, dsn: str, source: str = "realtime_asr") -> None:
        super().__init__(dsn)
        self.source = source
        self.name = f"resume_{uuid4().hex}"
        self.ids: set[UUID] = set()

    async def defer(
        self, *, task_id: UUID, dispatch_generation: int, queue: str, priority: int
    ) -> QueueDeferResult:
        if task_id in self.ids:
            assert queue == self.source
            queue = self.name
        return await super().defer(
            task_id=task_id, dispatch_generation=dispatch_generation, queue=queue, priority=priority
        )


async def _enqueue(
    runtime: TaskRuntime, providers: ProviderRegistry, artifact: UUID, audio: AudioSegment
) -> UUID:
    view = await enqueue_asr(
        runtime, providers, artifact_id=artifact, audio=audio, sequence_no=audio.seq
    )
    return view.task.id


async def _interrupt(
    old: TaskRuntime, old_handler: ASRHandler, task_id: UUID, cut: str
) -> tuple[ClaimedAttempt, ExecutionOutcome | None]:
    # 手动领取以固定中断位置，不启动自动续租。
    claim = await old.claim(task_id=task_id, dispatch_generation=1, worker_id="lost")
    assert isinstance(claim, ClaimedAttempt)
    guard = LeaseGuard(old, claim, heartbeat_seconds=1, lease_seconds=30)
    context = ExecutionContext(claim, "live_segment.asr", claim.input_manifest, guard, old)
    outcome = None
    if cut == "before_publish":
        outcome = await old_handler.execute(context)
        assert outcome.publish is not None
    elif cut == "before_settle":
        # 响应已写入，预留仍是 submitted。单独一份响应不足以证明费用已结算。
        with (
            patch.object(old_handler.budgets, "settle", side_effect=asyncio.CancelledError),
            pytest.raises(asyncio.CancelledError),
        ):
            await old_handler.execute(context)
    return claim, outcome


async def _expire(database: Database, claim: ClaimedAttempt) -> None:
    async with database.session_factory.begin() as db:
        attempt = await db.get(TaskAttempt, claim.attempt_id)
        assert attempt
        assert attempt.state == "RUNNING"
        now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
        attempt.lease_expires_at = now - timedelta(seconds=1)


async def _drain(worker: RuntimeWorkerApp, queue: SessionQueue) -> None:
    async with worker.app.open_async():
        await worker.app.run_worker_async(
            queues=[queue.name],
            concurrency=2,
            wait=False,
            listen_notify=False,
            install_signal_handlers=False,
            fetch_job_polling_interval=0.1,
        )


@pytest.mark.parametrize("cut", ["claimed", "before_settle", "before_publish"])
def test_worker_resume(tmp_path: Path, cut: str) -> None:
    async def run() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            async with asyncio.timeout(60):
                await _scenario(database, tmp_path, cut)
        finally:
            await database.dispose()

    asyncio.run(run())


async def _scenario(database: Database, root: Path, cut: str) -> None:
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

    cfg = load_runtime_config(ROOT)
    dsn = os.environ["M004_APP_SYNC_DSN"]
    queue = SessionQueue(dsn)
    dispatcher = OutboxDispatcher(database, queue)
    providers = ProviderRegistry()
    fake = register_fake_provider(
        providers, provider=FakeProvider(FakeProviderSettings(currency="XTS"))
    )
    limits = BudgetLimits(Decimal(100), Decimal(100), "XTS")
    old_handler = ASRHandler(providers, BudgetService(database, limits))
    prior = build_runtime_worker(
        database=database, queue_database_url=dsn, config=cfg, handlers={"live_asr": old_handler}
    )
    old = prior.runtime
    pieces: list[Piece] = []

    async def arrive() -> None:
        # 每片 16 个样本，恰为 1 ms。使用不同的合成内容，防止串片也能通过。
        seq = len(pieces)
        sealed = replace(fixture(uuid4()), run_id=run_id, seq=seq, start_ms=seq)
        artifact = await seal_audio(database, root, sealed)
        audio = AudioSegment.from_wav(
            sealed.wav, run_id=run_id, seq=seq, start_ms=seq, sample_count=sealed.sample_count
        )
        task_id = await _enqueue(old, providers, artifact, audio)
        queue.ids.add(task_id)
        pieces.append(Piece(task_id, artifact, audio))

    async def dispatch() -> None:
        while True:
            report = await dispatcher.dispatch_once()
            assert report.failed == 0
            if not report.claimed:
                return

    # 旧 Worker 已发布 0，领取 1。保留原队列消息，验证再次收到旧代次不会重做。
    await arrive()
    await arrive()
    await dispatch()
    first, interrupted = pieces
    async with database.session() as db:
        active = await db.scalars(
            select(Task.id).where(
                Task.id.in_([first.task, interrupted.task]),
                Task.dispatch_generation == 1,
                queue.live_dispatch_clause(
                    stalled_seconds=max(3.0, old.limits.heartbeat_seconds * 3)
                ),
            )
        )
        assert sorted(active) == sorted([first.task, interrupted.task])
    with patch.object(fake, "transcribe", wraps=fake.transcribe) as sent:
        assert (
            await prior.task_worker.execute(
                task_id=first.task, dispatch_generation=1, worker_id="old"
            )
            == "completed:SUCCESS"
        )
        original = (await old.get_task(first.task)).task.result_manifest
        claim, outcome = await _interrupt(old, old_handler, interrupted.task, cut)
        checkpoint = (await old.get_task(interrupted.task)).task.result_manifest.get(KEY)
        assert (checkpoint is None) == (cut == "claimed")
        assert sent.await_count == (1 if cut == "claimed" else 2)

    # 没有消费进程时，采集侧仍可封存、建单并提交 Outbox。
    await arrive()
    await arrive()
    async with database.session() as db:
        pending = await db.scalars(
            select(Outbox.payload["task_id"].astext).where(
                Outbox.published_at.is_(None),
                Outbox.payload["task_id"].astext.in_([str(p.task) for p in pieces]),
            )
        )
        assert sorted(pending) == sorted(str(p.task) for p in pieces[2:])
    await _expire(database, claim)
    worker = build_runtime_worker(
        database=database,
        queue_database_url=dsn,
        config=cfg,
        handlers={"live_asr": ASRHandler(providers, BudgetService(database, limits))},
    )
    runtime = worker.runtime
    recovery = RecoveryManager(database, runtime, queue, dispatch_reconcile_seconds=60)
    await recovery.startup_recovery()
    await recovery.startup_recovery()
    assert not (await old.heartbeat(claim)).valid
    unknown = cut == "before_settle"
    resumed = (await runtime.get_task(interrupted.task)).task
    if unknown:
        assert (resumed.state, resumed.control_reason) == (
            "RETRY_WAITING",
            UNKNOWN_SIDE_EFFECT_REASON,
        )
        with pytest.raises(TaskControlRevoked):
            await runtime.retry_now(interrupted.task)
    else:
        assert (resumed.state, resumed.dispatch_generation) == ("QUEUED", 2)
    # 先核对恢复结果，再模拟重复提交。不能靠重新建单修复遗失的 Task。
    for piece in pieces:
        assert await _enqueue(runtime, providers, piece.artifact, piece.audio) == piece.task
    await dispatch()

    async def submit_new() -> None:
        await arrive()
        await dispatch()

    calls = await _consume_with_backlog(worker, queue, fake, pieces, submit_new)
    assert calls == Counter([2, 3, 4] + ([1] if cut == "claimed" else []))

    if outcome is not None:
        with pytest.raises(StaleDispatchGeneration):
            await old.complete_attempt(
                claim,
                outcome_state=outcome.state,
                result_manifest=outcome.result_manifest,
                publish=outcome.publish,
            )
        final = (await runtime.get_task(interrupted.task)).task.result_manifest
        assert final["replayed"] is True
        async with database.session() as db:
            version = await db.get(DocumentVersion, UUID(final["raw_version_id"]))
            assert checkpoint
            assert version
            assert version.payload == checkpoint["response"]
            assert str(version.agent_run_id) == checkpoint["run_id"]

    assert (await runtime.get_task(first.task)).task.result_manifest == original
    await _verify(database, content, pieces, unknown)


async def _consume_with_backlog(
    worker: RuntimeWorkerApp,
    queue: SessionQueue,
    fake: FakeProvider,
    pieces: list[Piece],
    submit_new: Callable[[], Awaitable[None]],
) -> Counter[int]:
    # 2 和 3 占满两个执行槽后再投递 4。只放行 3，等 4 开始调用后才放行 2。
    # 依靠事件而非休眠证明新任务可以在旧任务完成前得到处理。
    started = [asyncio.Event() for _ in range(5)]
    release = {2: asyncio.Event(), 3: asyncio.Event()}
    transcribe = fake.transcribe
    calls: Counter[int] = Counter()

    async def observe(request: ASRRequest) -> ASRResponse:
        seq = next(p.audio.seq for p in pieces if request.audio_ref == f"artifact:{p.artifact}")
        calls[seq] += 1
        started[seq].set()
        if seq in release:
            await release[seq].wait()
        return await transcribe(request)

    with patch.object(fake, "transcribe", side_effect=observe):
        async with asyncio.TaskGroup() as group:
            group.create_task(_drain(worker, queue))
            try:
                async with asyncio.timeout(20):
                    await started[2].wait()
                    await started[3].wait()
                    await submit_new()
                    release[3].set()
                    await started[4].wait()
                    assert (await worker.runtime.get_task(pieces[2].task)).task.state == "RUNNING"
            finally:
                for event in release.values():
                    event.set()
    return calls


async def _verify(
    database: Database,
    content: UUID,
    pieces: list[Piece],
    unknown: bool,
    *,
    lost: frozenset[int] = frozenset({1}),
) -> None:
    expected = [p for p in pieces if not unknown or p.audio.seq != 1]
    async with database.session() as db:
        tasks = (await db.scalars(select(Task).where(Task.content_id == content))).all()
        assert Counter(t.id for t in tasks) == Counter(p.task for p in pieces)
        lines = (
            await db.scalars(
                select(TranscriptSegment)
                .where(TranscriptSegment.content_id == content)
                .order_by(TranscriptSegment.sequence_no)
            )
        ).all()
        assert [(s.sequence_no, s.artifact_id, s.start_ms, s.end_ms) for s in lines] == [
            (p.audio.seq, p.artifact, p.audio.start_ms, p.audio.end_ms) for p in expected
        ]
        versions = (
            await db.scalars(
                select(DocumentVersion)
                .join(Document, Document.id == DocumentVersion.document_id)
                .where(Document.content_id == content, Document.kind == "raw_asr")
            )
        ).all()
        assert Counter(v.document_id for v in versions) == Counter(s.raw_document_id for s in lines)
        events = await db.scalars(
            select(DomainEvent.object_id).where(
                DomainEvent.topic == EventTopic.TRANSCRIPT_SEGMENT_CREATED.value,
                DomainEvent.payload["content_id"].astext == str(content),
            )
        )
        assert Counter(events) == Counter(s.id for s in lines)
        by_seq = {line.sequence_no: line for line in lines}
        by_id = {str(version.id): version for version in versions}
        for task in tasks:
            seq = task.input_manifest["semantic_inputs"]["sequence_no"]
            piece = pieces[seq]
            assert task.id == piece.task
            blocked = unknown and seq == 1
            generations = [1, 2] if seq in lost and not blocked else [1]
            outbox = (
                await db.scalars(
                    select(Outbox).where(Outbox.payload["task_id"].astext == str(task.id))
                )
            ).all()
            assert sorted(o.payload["dispatch_generation"] for o in outbox) == generations
            assert all(o.published_at for o in outbox)
            attempts = (
                await db.scalars(
                    select(TaskAttempt)
                    .where(TaskAttempt.task_id == task.id)
                    .order_by(TaskAttempt.attempt_no)
                )
            ).all()
            assert [a.dispatch_generation for a in attempts] == generations
            if seq in lost:
                assert attempts[0].state == "LOST"
                if not blocked:
                    assert attempts[1].fence > attempts[0].fence
            hold = (await db.scalars(select(MediaHold).where(MediaHold.task_id == task.id))).one()
            assert hold.artifact_id == piece.artifact
            assert (hold.released_at is None) == blocked
            reservation, ledger = (
                await db.execute(
                    select(UsageReservation, Nullable(UsageLedger))
                    .select_from(UsageReservation)
                    .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                    .outerjoin(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
                    .where(TaskAttempt.task_id == task.id)
                )
            ).one()
            if blocked:
                assert task.state == "RETRY_WAITING"
                assert task.dispatch_generation == 1
                assert reservation.state == "unknown"
                assert ledger is None
                assert await TaskRuntime.reconciliation_required(db, task)
                continue
            assert task.state == "SUCCESS"
            assert attempts[-1].state == "SUCCEEDED"
            assert task.result_manifest["published_by_fence"] == attempts[-1].fence
            assert reservation.state == "settled"
            assert ledger is not None
            assert ledger.usage["real_supplier_spend"] is False
            assert (ledger.provider, ledger.native_amount, ledger.native_currency) == (
                "fake",
                Decimal("0.01"),
                "XTS",
            )
            assert str(ledger.id) == task.result_manifest["ledger_id"]
            line = by_seq[seq]
            assert str(line.id) == task.result_manifest["segment_id"]
            version = by_id[task.result_manifest["raw_version_id"]]
            assert line.raw_document_id == version.document_id
            assert version.input_hash == piece.audio.sha256
            assert version.agent_run_id == reservation.agent_run_id
            assert version.payload["provider_request_id"] == ledger.provider_request_id
