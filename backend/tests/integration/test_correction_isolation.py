"""临时 PG 上的双场校对、证据隔离与重复派发。只使用合成媒体与 HTTP 替身。"""

import asyncio
import json
import multiprocessing
import os
from dataclasses import replace
from datetime import UTC, datetime
from multiprocessing.synchronize import Barrier
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from live_fixture import chat_tariff, create_live, seed_system_budget
from pydantic import SecretStr
from sqlalchemy import select
from test_asr_persistence import fixture

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS, AIStack
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    Document,
    RecordingRun,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_media import seal_audio
from finintel.live_policy import enable_standard_processing
from finintel.live_reprocess import LiveReprocessRequest, prepare
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import RerunNotAllowed
from finintel.runtime.worker import RuntimeWorkerApp
from finintel.transcription import AudioSegment
from finintel.transcription.candidates import load_seed
from finintel.transcription.persistence import enqueue_asr
from finintel.transcription.real_correction import KIND, _neighbors, scan_real_correction, task_id

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]
PILOT = CorrectionPilot(
    session_id="account",
    limit_cny="1",
    max_calls=1,
    price_version="correction-fixture",
    input_per_million="2",
    output_per_million="8",
)
SEED = load_seed(ROOT / "config/ai/correction-glossary.yaml")


async def _app(
    database: Database, root: Path, texts: list[str], calls: list[str]
) -> tuple[RuntimeWorkerApp, AIStack]:
    def asr(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200, json={"request_id": str(uuid4()), "text": texts.pop(0), "duration_ms": 1}
        )

    def chat(req: httpx.Request) -> httpx.Response:
        data = json.loads(json.loads(req.content)["messages"][-1]["content"].split("\n", 1)[1])[
            "payload"
        ]
        raw = data["segments"][0]["raw_text"]
        calls.append(raw)
        side = "next" if raw.endswith("甲") else "previous"
        assert data["context"] == {side: raw[:-1] + ("乙" if side == "next" else "甲")}
        result = {"decision": "final", "output": {"segment_ref": "s01", "proposals": []}}
        return httpx.Response(
            200,
            json={
                "id": str(uuid4()),
                "model": "deepseek-flash",
                "choices": [{"message": {"content": json.dumps(result)}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    key = SecretStr("fixture")
    return await build_application_worker(
        database=database,
        queue_database_url=os.environ["M004_APP_SYNC_DSN"],
        config=load_runtime_config(ROOT),
        config_dir=ROOT / "config",
        budget_limits=FAKE_BUDGET_LIMITS,
        real_asr=DeepSeekASRProvider(
            root,
            key,
            rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
            price_version="fixture",
            transport=httpx.MockTransport(asr),
        ),
        account_mode=True,
        real_correction=DeepSeekCorrectionProvider(
            key, PILOT, transport=httpx.MockTransport(chat), tariff=chat_tariff()
        ),
        real_reading=DeepSeekCorrectionProvider(
            key,
            ReadingLayoutPilot.model_validate(PILOT.model_dump()),
            transport=httpx.MockTransport(chat),
            tariff=chat_tariff(),
        ),
    )


async def _prepare(
    database: Database, root: Path
) -> tuple[RuntimeWorkerApp, list[UUID], list[UUID], list[UUID]]:
    await seed_system_budget(database)
    async with database.session_factory.begin() as db:
        await enable_standard_processing(db)
    texts = ["春甲", "春乙", "秋甲", "秋乙"]
    app, stack = await _app(database, root, texts, [])
    sessions: list[UUID] = []
    contents: list[UUID] = []
    anchors: list[UUID] = []
    for _ in range(2):
        _, cid, sid = await create_live(database)
        contents.append(cid)
        sessions.append(sid)
        run = uuid4()
        async with database.session_factory.begin() as db:
            db.add(
                RecordingRun(
                    id=run,
                    session_id=sid,
                    run_no=1,
                    fence=1,
                    state="RECORDING",
                    started_at=datetime.now(UTC),
                )
            )
        for seq in range(2):
            sealed = replace(fixture(run), seq=seq, start_ms=seq)
            artifact = await seal_audio(database, root, sealed)
            audio = AudioSegment.from_wav(
                sealed.wav, run_id=run, seq=seq, start_ms=seq, sample_count=16
            )
            task = (
                await enqueue_asr(
                    app.runtime, stack.providers, artifact_id=artifact, audio=audio, sequence_no=seq
                )
            ).task
            assert (
                await app.task_worker.execute(
                    task_id=task.id, dispatch_generation=1, worker_id="asr-fixture"
                )
                == "completed:SUCCESS"
            )
            result = (await app.runtime.get_task(task.id)).task.result_manifest
            anchors.append(UUID(result["anchor_id"]))
    assert not texts
    return app, sessions, contents, anchors


@pytest.mark.parametrize("case", ["neighbor", "duplicate", "task", "manual", "same-part"])
def test_isolation(tmp_path: Path, case: str) -> None:
    asyncio.run(_isolation(tmp_path, case))


async def _isolation(root: Path, case: str) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        app, sessions, contents, anchors = await _prepare(database, root)
        async with database.session_factory.begin() as db:
            first, second = (
                await db.scalars(
                    select(TranscriptSegment)
                    .where(TranscriptSegment.content_id == contents[0])
                    .order_by(TranscriptSegment.sequence_no)
                )
            ).all()
            assert (await _neighbors(db, first))["next"][1] == "春乙"
            if case == "neighbor":
                doc = await db.get(Document, second.raw_document_id)
                assert doc
                doc.content_id = contents[1]
                await db.flush()
                assert await _neighbors(db, first) == {}
            if case == "manual":
                request = LiveReprocessRequest(stage="asr", sequence=0)
                await prepare(db, sessions[0], request)
                doc = await db.get(Document, first.raw_document_id)
                assert doc
                doc.content_id = contents[1]
                await db.flush()
                with pytest.raises(RerunNotAllowed):
                    await prepare(db, sessions[0], request)
                return
            if case in ("duplicate", "same-part"):
                a = await db.get(SourceAnchor, anchors[0])
                assert a
                for _ in range(10):
                    db.add(
                        SourceAnchor(
                            source_version_id=a.source_version_id,
                            part_no=2 if case == "duplicate" else 1,
                            artifact_id=a.artifact_id,
                            start_ms=a.start_ms,
                            end_ms=a.end_ms,
                            precision=a.precision,
                            quote_text=a.quote_text,
                        )
                    )
        cursor = await scan_real_correction(
            app.runtime,
            PILOT.model_copy(update={"session_id": sessions[0]}),
            SEED,
            account_mode=True,
        )
        async with database.session_factory.begin() as db:
            tasks = (
                await db.scalars(
                    select(Task).where(Task.kind == KIND, Task.content_id == contents[0])
                )
            ).all()
            expected = anchors[:1] if case == "neighbor" else anchors[:2]
            assert {t.input_manifest["semantic_inputs"]["anchor_id"] for t in tasks} == set(
                map(str, expected)
            )
            assert cursor is None
            if case == "neighbor":
                assert tasks[0].input_manifest["semantic_inputs"]["neighbor_versions"] == {}
            if case == "task":
                tasks[0].content_id = contents[1]
        if case == "task":
            calls: list[str] = []
            app, _ = await _app(database, root, [], calls)
            await app.task_worker.execute(
                task_id=tasks[0].id, dispatch_generation=1, worker_id="wrong-content"
            )
            assert calls == []
            assert (await app.runtime.get_task(tasks[0].id)).task.state == "FAILED"
    finally:
        await database.dispose()


def _contend(root: Path, sessions: list[UUID], ids: list[UUID], gate: Barrier, index: int) -> None:
    """独立进程各自建立数据库连接和 HTTP 替身，同步扫描和每次重复派发。"""

    async def run() -> None:
        db = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            calls: list[str] = []
            app, _ = await _app(db, root, [], calls)
            for session in sessions:
                gate.wait(20)
                await scan_real_correction(
                    app.runtime,
                    PILOT.model_copy(update={"session_id": session}),
                    SEED,
                    account_mode=True,
                )
            results = []
            for key in ids:
                gate.wait(20)
                results.append(
                    await app.task_worker.execute(
                        task_id=key, dispatch_generation=1, worker_id=f"isolated-{index}"
                    )
                )
            (root / f"receipt-{index}.json").write_text(json.dumps([calls, results]))
        finally:
            await db.dispose()

    asyncio.run(run())


def test_two_workers_same_corrections(tmp_path: Path) -> None:
    asyncio.run(_workers(tmp_path))


async def _workers(root: Path) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, sessions, contents, anchors = await _prepare(database, root)
        async with database.session() as db:
            rows = await db.execute(
                select(SourceAnchor.id, SourceAnchor.source_version_id).where(
                    SourceAnchor.id.in_(anchors)
                )
            )
            raw = {anchor: version for anchor, version in rows}
        ids = [task_id(raw[a]) for a in anchors]
        ctx = multiprocessing.get_context("spawn")
        gate = ctx.Barrier(2)
        children = [
            ctx.Process(target=_contend, args=(root, sessions, ids, gate, i)) for i in range(2)
        ]
        try:
            for child in children:
                child.start()
            for child in children:
                await asyncio.to_thread(child.join, 55)
                assert child.exitcode == 0
        finally:
            for child in children:
                if child.is_alive():
                    child.kill()
                    child.join()
                child.close()
        receipts = [json.loads((root / f"receipt-{i}.json").read_text()) for i in range(2)]
        assert sorted(text for calls, _ in receipts for text in calls) == sorted(
            ["春甲", "春乙", "秋甲", "秋乙"]
        )
        for results in zip(receipts[0][1], receipts[1][1], strict=True):
            assert results.count("completed:SUCCESS") == 1
            assert sum(r.startswith("noop:") for r in results) == 1
        async with database.session() as db:
            jobs = (
                await db.scalars(
                    select(Task).where(Task.content_id.in_(contents), Task.kind == KIND)
                )
            ).all()
            assert {job.id for job in jobs} == set(ids)
            for job in jobs:
                index = ids.index(job.id)
                assert job.state == "SUCCESS"
                assert job.content_id == contents[index // 2]
                assert job.input_manifest["semantic_inputs"]["session_id"] == str(
                    sessions[index // 2]
                )
                version = UUID(job.result_manifest["result_version_ids"][0])
                refs = (
                    await db.execute(
                        select(VersionInput.role, VersionInput.input_version_id).where(
                            VersionInput.version_id == version
                        )
                    )
                ).all()
                assert set(refs) == {
                    ("raw_asr", raw[anchors[index]]),
                    ("correction_context", raw[anchors[index ^ 1]]),
                }
            attempts = (
                await db.scalars(select(TaskAttempt.task_id).where(TaskAttempt.task_id.in_(ids)))
            ).all()
            assert sorted(attempts) == sorted(ids)
            bills = (
                await db.scalars(
                    select(TaskAttempt.task_id)
                    .join(AgentRun, AgentRun.task_attempt_id == TaskAttempt.id)
                    .join(UsageReservation, UsageReservation.agent_run_id == AgentRun.id)
                    .join(UsageLedger, UsageLedger.reservation_id == UsageReservation.id)
                    .where(TaskAttempt.task_id.in_(ids), UsageReservation.state == "settled")
                )
            ).all()
            assert sorted(bills) == sorted(ids)
    finally:
        await database.dispose()
