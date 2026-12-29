"""D09-03/04。仅限 --audio-batches 的隔离 PG17 与本地合成脉冲、HTTP Mock。"""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import struct
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import ROUND_CEILING, Decimal
from itertools import pairwise
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from evaluate_audio_batches import ClosedPiece, replay, resume_trial
from live_fixture import chat_tariff, create_live
from pydantic import SecretStr
from sqlalchemy import select
from test_worker_backlog_pg import _check_fixture_dsn

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import (
    LiveSession,
    RecordingGap,
    RecordingRun,
    Task,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_media import seal_audio
from finintel.recording.audio import AudioSegment, pcm_segment
from finintel.recording.dispatch import _batches
from finintel.recording.speech import divide, pauses, split_points
from finintel.runtime.config import load_runtime_config
from finintel.transcription import AudioSegment as AudioInput
from finintel.transcription.candidates import load_seed
from finintel.transcription.persistence import enqueue_asr
from finintel.transcription.reading_layout_jobs import scan_reading_layouts
from finintel.transcription.reading_query import current_layouts
from finintel.transcription.real_correction import scan_real_correction

ROOT = Path(__file__).resolve().parents[3]
pytestmark = pytest.mark.integration
GAP = (54_000, 55_200)
WORDS = tuple(f"测试{index}。保持原句。" for index in range(11))


def _signal(ms: int, level: int) -> bytes:
    return struct.pack("<hhhh", level, -level, level // 2, -(level // 2)) * (ms * 4)


def _profile(session: UUID, run: UUID, wait: int) -> tuple[list[AudioSegment], list[str], set[int]]:
    # 先送 9 个 6 秒整片，间隔 1.2 秒再送一个整片与 640 ms 尾部。缺口无样本。
    pieces = []
    track = []
    for i in range(11):
        start = i * 6000 + (1200 if i >= 9 else 0)
        end = start + (6000 if i < 10 else 640)
        pieces.append(ClosedPiece(start, end, end))
        high = 3000 + 37 * i
        middle = 0 if i in (1, 4, 9) else 21 if i in (3, 6, 8) else high
        flank = _signal(2000, high)
        track.append(flank + _signal(2000, middle) + flank if i < 10 else _signal(640, high))

    if wait:
        # 第七片与 24 秒上限同时到达。先重放已确认的六片，再补后续输入。
        digests = [hashlib.sha256(pcm).hexdigest() for pcm in track]
        record, before = resume_trial(
            pieces[:6],
            digests[:6],
            session=session,
            run=run,
            fence=1,
            until_ms=42_000,
            steady_wait_ms=wait,
        )
        _, after = resume_trial(
            pieces,
            digests,
            session=session,
            run=run,
            fence=1,
            until_ms=pieces[-1].closed_ms,
            final=True,
            steady_wait_ms=49_000 - wait,
            previous=(record, hashlib.sha256(record).hexdigest()),
        )
        plan = [*before, *after]
        assert plan == replay(
            pieces, until_ms=pieces[-1].closed_ms, final=True, steady_wait_ms=wait
        )
        groups = [(b.first, b.stop) for b in plan]
        assert plan[0].ready_ms == 12_000
        assert plan[-1].ready_ms == pieces[-1].closed_ms
        assert plan[-1].context_from is None
    else:
        groups = _batches([(p.start_ms, p.end_ms, 188, "fixture") for p in pieces])
    chunks: list[AudioSegment] = []
    batch_ends: set[int] = set()
    for first, stop in groups:
        pcm = b"".join(track[first:stop])
        source = pcm_segment(run, len(chunks), pieces[first].start_ms, pcm)
        assert source.end_ms == pieces[stop - 1].end_ms
        cuts = split_points(source.sample_count, pauses(pcm))
        chunks.extend(divide(source, cuts, len(chunks)))
        batch_ends.add(len(chunks))
    assert b"".join(c.wav[44:] for c in chunks) == b"".join(track)
    assert [(a.end_ms, b.start_ms) for a, b in pairwise(chunks) if a.end_ms != b.start_ms] == [GAP]
    # 每片中设置一个确定标记，仅用于 HTTP 替身构造同一份校对输入。
    texts = [
        "".join(
            word
            for p, word in zip(pieces, WORDS, strict=True)
            if c.start_ms <= p.start_ms + 320 < c.end_ms
        )
        for c in chunks
    ]
    assert all(texts)
    assert "".join(texts) == "".join(WORDS)
    return chunks, texts, batch_ends


def _neighbors(chunks: list[AudioSegment], texts: list[str], index: int) -> dict[str, str]:
    result = {}
    if index and chunks[index - 1].end_ms == chunks[index].start_ms:
        result["previous"] = texts[index - 1]
    if index + 1 < len(chunks) and chunks[index].end_ms == chunks[index + 1].start_ms:
        result["next"] = texts[index + 1]
    return result


@pytest.mark.parametrize("streaming", [False, True], ids=["all", "stream"])
@pytest.mark.parametrize(
    ("wait", "starts", "seconds", "layouts"),
    [
        (0, [0, 9880, 21880, 30000, 39880, 55200, 61200], 63, 2),
        (24000, [0, 12000, 21880, 27880, 36000, 39880, 55200], 63, 2),
        (25000, [0, 12000, 21880, 27880, 42000, 55200], 62, 1),
    ],
    ids=["five", "wait24", "wait25"],
)
def test_same_audio_requests(
    tmp_path: Path, wait: int, starts: list[int], seconds: int, layouts: int, streaming: bool
) -> None:
    _check_fixture_dsn()

    async def run() -> None:
        database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
        try:
            _, content, session = await create_live(database)
            chunks, texts, batch_ends = _profile(session, uuid4(), wait)
            assert [c.start_ms for c in chunks] == starts
            assert sum(c.sample_count for c in chunks) == 60_640 * 16
            assert sum((c.sample_count + 15999) // 16000 for c in chunks) == seconds
            await _pipeline(
                database,
                content,
                session,
                tmp_path,
                chunks,
                texts,
                layouts,
                batch_ends if streaming else {len(chunks)},
            )
        finally:
            await database.dispose()

    asyncio.run(run())


@dataclass
class _LocalCalls:
    session: UUID
    chunks: list[AudioSegment]
    texts: list[str]
    calls: Counter[str] = field(default_factory=Counter)
    receipts: dict[str, Decimal] = field(default_factory=dict)
    corrected: dict[str, dict[str, str]] = field(default_factory=dict)

    def asr(self, request: httpx.Request) -> httpx.Response:
        index = self.calls["asr"]
        chunk = self.chunks[index]
        assert chunk.wav in request.content
        self.calls["asr"] += 1
        ref = f"{self.session}-asr-{index}"
        charge = Decimal((chunk.sample_count + 15999) // 16000) * Decimal("0.50") / 3600
        self.receipts[ref] = charge.quantize(Decimal("0.00000001"), rounding=ROUND_CEILING)
        return httpx.Response(
            200,
            json={
                "request_id": ref,
                "text": self.texts[index],
                "duration_ms": chunk.sample_count // 16,
            },
        )

    def chat(self, request: httpx.Request) -> httpx.Response:
        message = json.loads(request.content)["messages"][-1]["content"]
        payload = json.loads(message.split("\n", 1)[1])["payload"]
        if "boundary_refs" in payload:
            stage = "reading"
            refs = [
                c["boundary_ref"]
                for c in payload["candidates"]
                if c["required"] or c["kind"] == "terminal"
            ]
            output = {"sentence_end_refs": refs, "paragraph_end_refs": refs}
        else:
            stage = "correct"
            text = payload["segments"][0]["raw_text"]
            assert text not in self.corrected
            self.corrected[text] = payload["context"]
            output = {"segment_ref": payload["segment_refs"][0], "proposals": []}
        self.calls[stage] += 1
        ref = f"{self.session}-{stage}-{self.calls[stage]}"
        self.receipts[ref] = Decimal("0.0006")  # 临时费率每百万输入 2、输出 8。
        return httpx.Response(
            200,
            json={
                "id": ref,
                "model": "deepseek-flash",
                "choices": [
                    {
                        "message": {"content": json.dumps({"decision": "final", "output": output})},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )


async def _pipeline(
    database: Database,
    content: UUID,
    session: UUID,
    root: Path,
    chunks: list[AudioSegment],
    texts: list[str],
    layouts: int,
    batch_ends: set[int],
) -> None:
    run_id = chunks[0].run_id
    local = _LocalCalls(session, chunks, texts)
    pilot = CorrectionPilot(
        session_id=session,
        limit_cny=Decimal(1),
        max_calls=16,
        price_version="fixture",
        input_per_million=Decimal(2),
        output_per_million=Decimal(8),
    )
    layout = ReadingLayoutPilot.model_validate(pilot.model_dump())
    provider = DeepSeekASRProvider(
        root,
        SecretStr("fixture"),
        rate_per_hour=Decimal("0.50"),
        price_version="fixture",
        transport=httpx.MockTransport(local.asr),
    )
    correction = DeepSeekCorrectionProvider(
        SecretStr("fixture"), pilot, transport=httpx.MockTransport(local.chat), tariff=chat_tariff()
    )
    reading = DeepSeekCorrectionProvider(
        SecretStr("fixture"),
        layout,
        transport=httpx.MockTransport(local.chat),
        tariff=chat_tariff(),
    )
    try:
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
            db.add(
                RecordingGap(
                    session_id=session,
                    start_ms=GAP[0],
                    end_ms=GAP[1],
                    reason="MEDIA_GAP",
                    precision="PTS",
                )
            )
        app, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
            real_asr=provider,
            real_sessions=(session,),
            real_correction=correction,
            real_reading=reading,
        )

        async def execute(task: Task) -> None:
            assert (
                await app.task_worker.execute(
                    task_id=task.id,
                    dispatch_generation=task.dispatch_generation,
                    worker_id="batch-window-fixture",
                )
                == "completed:SUCCESS"
            )

        async def jobs(kind: str) -> list[Task]:
            async with database.session() as db:
                return list(
                    await db.scalars(
                        select(Task).where(Task.content_id == content, Task.kind == kind)
                    )
                )

        seed = load_seed(ROOT / "config/ai/correction-glossary.yaml")
        expected: dict[str, dict[str, str]] = {}

        async def scan(expected_windows: int) -> None:
            assert (
                await scan_reading_layouts(
                    app.runtime, layout, None, correction=pilot, completed_manifests={}
                )
                is None
            )
            windows = await jobs("transcript.reading_layout")
            assert len(windows) == expected_windows
            for task in windows:
                if task.state != "SUCCESS":
                    await execute(task)

        async def process_batch(stop: int) -> None:
            # 增量时只允许使用当时已到的邻文，未来片到达不能使上一批重复付费。
            for i in range(len(expected), stop):
                expected[texts[i]] = _neighbors(chunks[:stop], texts, i)
            assert await scan_real_correction(app.runtime, pilot, seed) is None
            tasks = await jobs("live_segment.correct")
            assert len(tasks) == stop
            for task in tasks:
                if task.state != "SUCCESS":
                    await execute(task)
            assert local.corrected == expected
            await scan((stop - 1) // 6)  # 直播中的完整窗口还需要下一片上下文。

        for chunk in chunks:
            artifact = await seal_audio(database, root, chunk)
            audio = AudioInput.from_wav(
                chunk.wav,
                run_id=run_id,
                seq=chunk.seq,
                start_ms=chunk.start_ms,
                sample_count=chunk.sample_count,
            )
            job = await enqueue_asr(
                app.runtime,
                stack.providers,
                artifact_id=artifact,
                audio=audio,
                sequence_no=chunk.seq,
            )
            await execute(job.task)
            again = await enqueue_asr(
                app.runtime,
                stack.providers,
                artifact_id=artifact,
                audio=audio,
                sequence_no=chunk.seq,
            )
            assert again.task.id == job.task.id
            assert again.task.state == "SUCCESS"
            if chunk.seq + 1 in batch_ends:
                await process_batch(chunk.seq + 1)
        assert len(expected) == len(chunks)
        async with database.session_factory.begin() as db:
            live = await db.get(LiveSession, session)
            run = await db.get(RecordingRun, run_id)
            assert live
            assert run
            live.state, live.platform_state, live.ended_at = "CLOSED", "OFFLINE", datetime.now(UTC)
            run.state, run.ended_at = "STOPPED", live.ended_at

        await scan(layouts)
        await scan_real_correction(app.runtime, pilot, seed)
        await scan(layouts)
        assert local.calls == {"asr": len(chunks), "correct": len(chunks), "reading": layouts}
        for kind, count in (
            ("live_segment.asr", len(chunks)),
            ("live_segment.correct", len(chunks)),
            ("transcript.reading_layout", layouts),
        ):
            completed = await jobs(kind)
            assert len(completed) == count
            assert all(t.state == "SUCCESS" for t in completed)
        async with database.session() as db:
            current = await current_layouts(db, content)
            assert len(current) == len(chunks)
            assert sorted((line.start_ms, line.end_ms) for line, _ in current.values()) == [
                (chunk.start_ms, chunk.end_ms) for chunk in chunks
            ]
            for line, breaks in current.values():
                assert line.text == texts[line.sequence_no]
                assert breaks.source == "model"
                if line.end_ms == GAP[0]:
                    assert len(line.text) in breaks.paragraph_ends
            charges = list(
                await db.execute(
                    select(
                        UsageLedger.provider_request_id,
                        UsageLedger.native_amount,
                        UsageReservation.state,
                    )
                    .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
                    .where(UsageLedger.provider_request_id.in_(local.receipts))
                )
            )
            assert len(charges) == len(local.receipts) == sum(local.calls.values())
            assert {
                ref: amount for ref, amount, state in charges if state == "settled"
            } == local.receipts
    finally:
        await reading.close()
        await correction.close()
        await provider.close()
