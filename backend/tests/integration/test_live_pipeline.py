"""独立 PG17 上的合成录制、Fake ASR 与 PT-003 输出发布联调。"""

import asyncio
import os
import struct
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import create_live
from live_fixture import synthetic as synthetic
from pydantic import SecretStr
from sqlalchemy import func, literal, select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.config.models import ASRNextLive
from finintel.db.models import (
    Content,
    Creator,
    Document,
    DocumentVersion,
    DomainEvent,
    LiveSession,
    MediaHold,
    MediaSegment,
    MonitorCursor,
    Outbox,
    PlatformAccount,
    RecordingGap,
    RecordingLease,
    RecordingRun,
    Task,
    TaskDependency,
    TranscriptSegment,
    UsageLedger,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_documents import line_query
from finintel.live_maintenance import live_maintenance
from finintel.live_read import (
    _latest_run_query,
    _recorded_duration_query,
    build_live_router,
    detail_query,
    live_search_filter,
    session_query,
    sessions,
)
from finintel.recording.dispatch import dispatch_audio
from finintel.recording.lease import PgLeaseStore
from finintel.recording.quality import summarize
from finintel.recording.recovery import recover_page
from finintel.recording.rolling import RollingPolicy
from finintel.recording.session import Session
from finintel.recording.supervisor import RecorderSupervisor
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import OutboxDispatcher, ProcrastinateGateway
from finintel.runtime.service import TaskView
from finintel.runtime.task_trace import read_task_trace
from finintel.runtime.trace_models import TaskCall
from finintel.timeline import Batch, freeze_inputs, timeline_draft
from finintel.transcription.correction import Correction, correction_draft
from finintel.transcription.pilot import resolve_correction_live, resolve_next_live

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]
ROOT = Path(__file__).resolve().parents[3]


def test_session_avatar_follows_original_binding() -> None:
    asyncio.run(_session_avatar())


async def _session_avatar() -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator_id, _, session_id = await create_live(database)
        async with database.session() as db, db.begin():
            live = await db.get(LiveSession, session_id)
            creator = await db.get(Creator, creator_id)
            assert live is not None
            assert creator is not None
            original = await db.get(PlatformAccount, live.account_id)
            assert original is not None
            live.state = "CLOSED"
            live.ended_at = datetime.now(UTC)
            original.live_enabled = False
            query = session_query().where(LiveSession.id == session_id)
            await db.flush()
            (row,) = await sessions(db, query)
            assert row.creator_name == creator.name
            assert row.avatar_account_id == original.id
            creator.active = False
            await db.flush()
            (row,) = await sessions(db, query)
            assert row.avatar_account_id is None
            creator.active = True
            original.archived_at = datetime.now(UTC)
            original.publication_enabled = False
            await db.flush()
            db.add(
                PlatformAccount(
                    creator_id=creator_id,
                    platform=original.platform,
                    external_uid=str(session_id.int),
                )
            )
            await db.flush()
            (row,) = await sessions(db, query)
            assert row.creator_name == creator.name
            assert row.avatar_account_id is None
    finally:
        await database.dispose()


def test_live_pipeline(tmp_path: Path) -> None:
    asyncio.run(_pipeline(tmp_path, synthetic(32)))


def test_real_asr_pipeline(tmp_path: Path) -> None:
    """合成媒体模拟正式录制清单，真实接口的 HTTP 传输仍为本地 Mock。"""
    asyncio.run(_real_asr_pipeline(tmp_path, synthetic(48)))


def test_real_asr_empty_recovery_pipeline(tmp_path: Path) -> None:
    """首调空文本自动用增益再识别一次，两份证据和费用同账结算。"""
    asyncio.run(_real_asr_pipeline(tmp_path, synthetic(48), recover_empty=True))


def test_real_asr_unchanged_gain_pipeline(tmp_path: Path) -> None:
    """合成高电平首片返回空，只结算一次，尾片正常识别。"""
    asyncio.run(_real_asr_pipeline(tmp_path, synthetic(48, loud=True), unchanged=True))


def test_next_asr_pipeline(tmp_path: Path) -> None:
    asyncio.run(_real_asr_pipeline(tmp_path, synthetic(48), pilot=True))


def test_closed_archived_pilot_can_correct_but_cannot_resume_asr() -> None:
    async def check() -> None:
        database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
        try:
            creator, _, session_id = await create_live(database)
            async with database.session_factory.begin() as db:
                live = await db.get(LiveSession, session_id)
                assert live is not None
                scope = ASRNextLive(
                    creator_id=creator,
                    creator_name="离线测试",
                    account_id=live.account_id,
                    platform="bilibili",
                    room_id="123",
                    armed_after=live.created_at,
                    limit_cny=Decimal("2"),
                )
                assert await resolve_next_live(db, scope) == session_id
                # 只用临时库的时间基准验证边界，禁止以时钟容差放宽授权。
                late = scope.model_copy(
                    update={"armed_after": live.created_at + timedelta(microseconds=1)}
                )
                assert await resolve_next_live(db, late) is None
                account = await db.get(PlatformAccount, live.account_id)
                assert account is not None
                account.live_enabled = False
                account.publication_enabled = False
                account.archived_at = datetime.now(UTC)
                live.state = "INTERRUPTED"
                live.ended_at = datetime.now(UTC)
                await db.flush()
                assert await resolve_next_live(db, scope) is None
                assert await resolve_correction_live(db, scope) == session_id
                db.add(
                    RecordingRun(
                        id=uuid4(),
                        session_id=session_id,
                        run_no=1,
                        fence=1,
                        state="RECORDING",
                        started_at=datetime.now(UTC),
                    )
                )
                await db.flush()
                assert await resolve_correction_live(db, scope) is None
        finally:
            await database.dispose()

    asyncio.run(check())


async def _real_asr_pipeline(
    root: Path,
    source: bytes,
    *,
    pilot: bool = False,
    recover_empty: bool = False,
    unchanged: bool = False,
) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    calls: list[int] = []

    def respond(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.deepseek.com/v1/tools/asr"
        data = request.read()
        start = data.index(b"RIFF")
        samples = struct.unpack_from("<I", data, start + 40)[0] // 2
        calls.append(samples)
        empty = (recover_empty or unchanged) and len(calls) == 1
        prefix = (
            "unchanged"
            if unchanged
            else "recover"
            if recover_empty
            else "next"
            if pilot
            else "fixture"
        )
        return httpx.Response(
            200,
            json={
                "request_id": f"{prefix}-{len(calls)}",
                "text": "" if empty else f"第{len(calls)}段",
                "duration_ms": samples // 16,
            },
        )

    provider = DeepSeekASRProvider(
        root,
        SecretStr("test-key"),
        rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
        price_version="fixture",
        transport=httpx.MockTransport(respond),
    )
    try:
        creator, content, session = await create_live(database)
        next_live = None
        if pilot:
            async with database.session() as db:
                live = await db.get(LiveSession, session)
                assert live is not None
                next_live = ASRNextLive(
                    creator_id=creator,
                    creator_name="离线测试",
                    account_id=live.account_id,
                    platform="bilibili",
                    room_id="123",
                    armed_after=live.created_at,
                    limit_cny=Decimal("0.005"),
                )
                assert await resolve_next_live(db, next_live) == session
        app, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
            real_asr=provider,
            real_sessions=() if pilot else (session,),
            next_live=next_live,
        )
        supervisor = RecorderSupervisor(
            root, PgLeaseStore(database), rolling=RollingPolicy(readrate=4)
        )
        async with asyncio.TaskGroup() as group:
            running = group.create_task(
                supervisor.capture(Session(session, datetime.now(UTC)), creator, source, start_ms=0)
            )
            async with asyncio.timeout(30):
                while not running.done():
                    async with database.session() as db, db.begin():
                        run = await db.scalar(
                            select(RecordingRun)
                            .where(
                                RecordingRun.session_id == session,
                                RecordingRun.state == "RECORDING",
                                RecordingRun.process_info["audio_batches"].as_integer() > 0,
                            )
                            .with_for_update()
                        )
                        if run is not None:
                            # 测试库的录制元数据模拟正式采集，文件仍由本地 FFmpeg 生成。
                            run.process_info = {
                                **run.process_info,
                                "synthetic": False,
                                "continuous": True,
                            }
                            run_id = run.id
                            break
                    await asyncio.sleep(0.1)
                else:
                    raise AssertionError("未观察到滚动封存")
            with pytest.raises(ValueError, match="来源与识别供应商"):
                await dispatch_audio(app.runtime, stack.providers, root, run_id)
            completed_manifests: dict[UUID, str] = {}
            await recover_page(
                app.runtime,
                stack.providers,
                root,
                real_sessions=(session,),
                completed_manifests=completed_manifests,
            )
            assert run_id in completed_manifests
            with patch("finintel.recording.recovery.dispatch_audio") as dispatch:
                await recover_page(
                    app.runtime,
                    stack.providers,
                    root,
                    real_sessions=(session,),
                    completed_manifests=completed_manifests,
                )
                dispatch.assert_not_called()
            async with database.session() as db:
                queued = await db.scalar(
                    select(Task).where(Task.content_id == content, Task.kind == "live_segment.asr")
                )
                assert queued is not None
            task = await app.runtime.get_task(queued.id)
            assert (
                await app.task_worker.execute(
                    task_id=task.task.id,
                    dispatch_generation=task.task.dispatch_generation,
                    worker_id="real-asr-test",
                )
                == "completed:SUCCESS"
            )
            assert not running.done()
            async with database.session() as db:
                assert (
                    await db.scalar(
                        select(TranscriptSegment.id).where(TranscriptSegment.content_id == content)
                    )
                    is not None
                )
        capture = running.result()
        async with database.session() as db, db.begin():
            final = await db.get(RecordingRun, capture.run_id)
            assert final is not None
            final.state = "STOPPED"
            final.process_info = {**final.process_info, "synthetic": False, "continuous": True}
        (tail,) = await dispatch_audio(
            app.runtime,
            stack.providers,
            root,
            capture.run_id,
            real_sessions=(session,),
            missing_only=True,
        )
        outcome = await app.task_worker.execute(
            task_id=tail.task.id,
            dispatch_generation=tail.task.dispatch_generation,
            worker_id="real-asr-test",
        )
        if pilot:
            assert outcome == "deferred:WAITING_BUDGET"
            assert len(calls) == 1
            assert next_live is not None
            # 第一场结束后，即使同一账号出现新场，也不改选。
            async with database.session() as db, db.begin():
                original = await db.get(LiveSession, session)
                assert original is not None
                original.state = "CLOSED"
                original.ended_at = datetime.now(UTC)
                new_content, new_session = uuid4(), uuid4()
                db.add(
                    Content(
                        id=new_content,
                        creator_id=creator,
                        kind="live",
                        title="下一场",
                        state="active",
                    )
                )
                await db.flush()
                db.add(
                    LiveSession(
                        id=new_session,
                        content_id=new_content,
                        creator_id=creator,
                        account_id=original.account_id,
                        room_id="123",
                        platform_state="LIVE",
                        state="ACTIVE",
                        detected_at=datetime.now(UTC),
                        clock_origin_at=datetime.now(UTC),
                    )
                )
                await db.flush()
                assert await resolve_next_live(db, next_live) == session
            return
        assert outcome == "completed:SUCCESS"
        assert (
            await dispatch_audio(
                app.runtime,
                stack.providers,
                root,
                capture.run_id,
                real_sessions=(session,),
                missing_only=True,
            )
            == []
        )
        async with database.session() as db:
            lines = (
                await db.scalars(
                    select(TranscriptSegment)
                    .where(TranscriptSegment.content_id == content)
                    .order_by(TranscriptSegment.sequence_no)
                )
            ).all()
            assert [line.sequence_no for line in lines] == [0, 1]
            assert lines[1].start_ms >= lines[0].end_ms
            if unchanged:
                assert len(calls) == 2
                raw = await db.scalar(
                    select(DocumentVersion)
                    .join(Document, Document.current_version_id == DocumentVersion.id)
                    .where(Document.id == lines[0].raw_document_id)
                )
                assert raw is not None
                assert raw.payload["text"] == ""
                assert not raw.payload.get("attempts")
                assert raw.payload["audio_quality"]["gain_changes_pcm"] is False
                assert raw.payload["usage"]["requests"] == 1
                single_ledger = (
                    await db.scalars(
                        select(UsageLedger).where(UsageLedger.provider_request_id == "unchanged-1")
                    )
                ).one()
                assert single_ledger.usage["requests"] == 1
                assert single_ledger.native_amount == Decimal(raw.payload["actual_cost"])
                tail_version = await db.scalar(
                    select(DocumentVersion)
                    .join(Document, Document.current_version_id == DocumentVersion.id)
                    .where(Document.id == lines[1].raw_document_id)
                )
                assert tail_version is not None
                assert tail_version.payload["text"] == "第2段"
                return
            docs = (
                await db.execute(line_query(content).order_by(TranscriptSegment.sequence_no))
            ).all()
            assert [line.text for line in docs] == (
                ["第2段", "第3段"] if recover_empty else ["第1段", "第2段"]
            )
            assert all(line.anchor_id for line in docs)
            assert (
                await db.scalar(
                    select(func.count(UsageLedger.id)).where(
                        UsageLedger.provider == "deepseek",
                        UsageLedger.provider_request_id.in_(
                            ("recover-2", "recover-3")
                            if recover_empty
                            else ("fixture-1", "fixture-2")
                        ),
                    )
                )
                == 2
            )
            events = (
                await db.scalars(
                    select(DomainEvent).where(
                        DomainEvent.topic == "transcript.segment.created",
                        DomainEvent.payload["content_id"].astext == str(content),
                    )
                )
            ).all()
            assert len(events) == 2, [event.payload for event in events]
            if recover_empty:
                versions = (
                    await db.scalars(
                        select(DocumentVersion)
                        .join(Document, Document.id == DocumentVersion.document_id)
                        .where(
                            Document.content_id == content,
                            Document.kind == "raw_asr",
                        )
                        .order_by(DocumentVersion.created_at, DocumentVersion.id)
                    )
                ).all()
                assert versions[0].payload["text"] == "第2段"
                assert versions[0].payload["usage"]["requests"] == 2
                assert [item["role"] for item in versions[0].payload["attempts"]] == [
                    "initial",
                    "empty_recovery",
                ]
                assert [item["outcome"] for item in versions[0].payload["attempts"]] == [
                    "empty",
                    "text",
                ]
                ledger = await db.scalar(
                    select(UsageLedger).where(UsageLedger.provider_request_id == "recover-2")
                )
                assert ledger is not None
                assert ledger.usage["requests"] == 2
        if recover_empty:
            async with database.session() as db:
                task_ids = list(
                    await db.scalars(
                        select(Task.id).where(
                            Task.content_id == content,
                            Task.kind == "live_segment.asr",
                        )
                    )
                )
            traces = [
                await read_task_trace(database, task_id, "calls", 10, None) for task_id in task_ids
            ]
            recovered = [
                call
                for trace in traces
                for call in trace.items
                if isinstance(call, TaskCall) and call.supplier_attempts
            ]
            assert len(recovered) == 1
            call = recovered[0]
            assert [attempt.role for attempt in call.supplier_attempts] == [
                "initial",
                "empty_recovery",
            ]
            assert [attempt.outcome for attempt in call.supplier_attempts] == ["empty", "text"]
            assert [attempt.provider_request_id for attempt in call.supplier_attempts] == [
                "recover-1",
                "recover-2",
            ]
            assert sum(
                (Decimal(attempt.amount) for attempt in call.supplier_attempts),
                Decimal("0"),
            ) == Decimal(call.amount or "0")
            assert sum(
                (Decimal(attempt.audio_seconds) for attempt in call.supplier_attempts),
                Decimal("0"),
            ) == Decimal(call.audio_seconds or "0")
        assert len(calls) == (3 if recover_empty else 2)
    finally:
        await provider.close()
        await database.dispose()


async def _pipeline(root: Path, source: bytes) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, content, session = await create_live(database)
        supervisor = RecorderSupervisor(root, PgLeaseStore(database))
        capture = await supervisor.capture(
            Session(session, datetime.now(UTC)), creator, source, start_ms=0
        )
        app, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
        )

        async def execute(view: TaskView) -> str:
            return await app.task_worker.execute(
                task_id=view.task.id,
                dispatch_generation=view.task.dispatch_generation,
                worker_id="local-pipeline",
            )

        task, tail = await dispatch_audio(app.runtime, stack.providers, root, capture.run_id)
        replay = await dispatch_audio(app.runtime, stack.providers, root, capture.run_id)
        assert [item.task.id for item in replay] == [task.task.id, tail.task.id]
        async with database.session() as db:
            assert await db.scalar(
                select(MediaHold.id).where(
                    MediaHold.task_id == task.task.id, MediaHold.released_at.is_(None)
                )
            )
            assert await db.scalar(
                select(Outbox.id).where(Outbox.payload["task_id"].astext == str(task.task.id))
            )
            fence = await db.scalar(
                select(RecordingRun.fence).where(RecordingRun.id == capture.run_id)
            )
        assert fence is not None
        assert await execute(tail) == "completed:SUCCESS"
        dispatcher = OutboxDispatcher(
            database, ProcrastinateGateway(os.environ["M004_APP_SYNC_DSN"])
        )

        async def drain(queue: str) -> None:
            report = await dispatcher.dispatch_once()
            assert report.published >= 1
            async with asyncio.timeout(20), app.app.open_async():
                await app.app.run_worker_async(
                    queues=[queue],
                    concurrency=1,
                    wait=False,
                    listen_notify=False,
                    install_signal_handlers=False,
                    fetch_job_polling_interval=0.1,
                )

        await drain("realtime_asr")
        assert (await app.runtime.get_task(task.task.id)).task.state == "SUCCESS"
        assert (await execute(task)).startswith("noop:")
        async with database.session() as db:
            assert await db.scalar(
                select(MediaHold.released_at).where(MediaHold.task_id == task.task.id)
            )
            projected = await sessions(db, session_query())
            assert next(row for row in projected if row.id == session).recorded_ms > 0
            line, last = (await db.execute(line_query(content))).mappings().all()
            assert line["text"] == "确定性转写"
            assert line["sequence_no"] == 0
            assert last["sequence_no"] == 1
            assert 0 < last["end_ms"] - last["start_ms"] < 3000
            assert line["end_ms"] <= last["start_ms"]
            anchor = line["anchor_id"]
        correction = Correction(
            segment_id=line["id"],
            raw_version_id=line["raw_version_id"],
            anchor_id=anchor,
            task_code="PT-001",
            output={
                "segments": [
                    {
                        "segment_ref": str(line["id"]),
                        "corrected_text": "确定性转写。",
                        "edits": [
                            {
                                "start": 4,
                                "end": 5,
                                "original": "写",
                                "replacement": "写。",
                                "reason": "标点",
                                "kind": "punctuation",
                            }
                        ],
                        "uncertain_terms": [],
                    }
                ]
            },
        )
        corrected = await app.runtime.create_task(correction_draft(content, correction))
        await drain("realtime_analysis")
        assert (await app.runtime.get_task(corrected.task.id)).task.state == "SUCCESS"
        async with database.session() as db:
            current_line = (await db.execute(line_query(content))).mappings().first()
            assert current_line
            assert current_line["text"] == "确定性转写。"
            assert current_line["raw_version_id"] == line["raw_version_id"]
        batch = Batch(
            session_id=session,
            fence=fence,
            anchor_ids=(anchor,),
            delta={
                "base_version_ref": None,
                "operations": [
                    {
                        "op": "APPEND",
                        "local_key": "a",
                        "entry": {
                            "heading": "主题",
                            "summary": "摘要",
                            "state": "open",
                            "anchor_refs": [str(anchor)],
                        },
                    }
                ],
                "continuity_notes": [],
            },
        )
        async with database.session() as db:
            batch = await freeze_inputs(db, content, batch)
        timeline = await app.runtime.create_task(timeline_draft(content, batch))
        await drain("realtime_analysis")
        assert (await app.runtime.get_task(timeline.task.id)).task.state == "SUCCESS"
        result = (await app.runtime.get_task(timeline.task.id)).task.result_manifest
        key = UUID(result["result_version_ids"][0])
        async with database.session() as db:
            version = await db.get(DocumentVersion, key)
            assert version is not None
            assert version.agent_run_id is not None
            entry_key = next(iter(version.payload["entry_anchors"]))
            assert list(version.payload["entry_anchors"].values()) == [[str(anchor)]]
            topics = set(
                await db.scalars(
                    select(DomainEvent.topic).where(
                        DomainEvent.payload["content_id"].astext == str(content)
                    )
                )
            )
            assert {"transcript.segment.created", "timeline.created"} <= topics
        extension = Batch(
            session_id=session,
            fence=fence,
            anchor_ids=(last["anchor_id"],),
            delta={
                "base_version_ref": str(key),
                "operations": [
                    {
                        "op": "EXTEND",
                        "entry_ref": entry_key,
                        "anchor_refs": [str(last["anchor_id"])],
                    }
                ],
                "continuity_notes": [],
            },
        )
        async with database.session() as db:
            extension = await freeze_inputs(db, content, extension)
        second = await app.runtime.create_task(timeline_draft(content, extension))
        assert await execute(second) == "completed:SUCCESS"
        updated = (await app.runtime.get_task(second.task.id)).task.result_manifest
        async with database.session() as db:
            latest = await db.get(DocumentVersion, UUID(updated["result_version_ids"][0]))
            assert latest is not None
            assert latest.parent_version_id == key
            assert latest.payload["entry_anchors"][entry_key] == [
                str(anchor),
                str(last["anchor_id"]),
            ]

        async def offline_session() -> None:
            return None

        api = FastAPI()
        api.include_router(build_live_router(database, offline_session))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=api), base_url="http://fixture"
        ) as client:
            current = await client.get(f"/contents/{content}/timeline")
            assert current.status_code == 200
            assert current.json()["entries"][0]["anchor_ids"] == [
                str(anchor),
                str(last["anchor_id"]),
            ]
            historical = await client.get(
                f"/contents/{content}/timeline", params={"version_id": str(key)}
            )
            assert historical.json()["entries"][0]["anchor_ids"] == [str(anchor)]
        stale = batch.model_copy(update={"delta": {**batch.delta, "continuity_notes": ["旧版本"]}})
        rejected = await app.runtime.create_task(timeline_draft(content, stale))
        assert await execute(rejected) == "failed:STALE_TIMELINE_INPUT"
        assert (await app.runtime.get_task(rejected.task.id)).task.state == "FAILED"
        previous_end = capture.session.last_end_ms
        assert previous_end is not None
        resumed = capture.session.observe(
            "LIVE", datetime.now(UTC) + timedelta(seconds=1), matched_session=session
        )
        later = await supervisor.capture(resumed, creator, source, start_ms=previous_end + 5000)
        assert later.run_id != capture.run_id
        async with database.session() as db:
            gap = (
                await db.scalars(select(RecordingGap).where(RecordingGap.session_id == session))
            ).one()
            assert (gap.start_ms, gap.end_ms) == (previous_end, previous_end + 5000)
        with capture.spools[0].path.open("r+b") as stream:
            stream.write(b"X")
        with pytest.raises(ValueError, match="摘要不符"):
            await dispatch_audio(app.runtime, stack.providers, root, capture.run_id)
    finally:
        await database.dispose()


def test_rolling_recovery(tmp_path: Path) -> None:
    asyncio.run(_rolling(tmp_path, synthetic(50)))


async def _rolling(root: Path, source: bytes) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, content, session = await create_live(database)
        app, stack = await build_application_worker(
            database=database,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
        )
        supervisor = RecorderSupervisor(
            root, PgLeaseStore(database), rolling=RollingPolicy(readrate=8)
        )
        async with asyncio.TaskGroup() as group:
            running = group.create_task(
                supervisor.capture(Session(session, datetime.now(UTC)), creator, source, start_ms=0)
            )
            async with asyncio.timeout(30):
                while not running.done():
                    async with database.session() as db:
                        run = await db.scalar(
                            select(RecordingRun).where(
                                RecordingRun.session_id == session,
                                RecordingRun.state == "RECORDING",
                                RecordingRun.process_info["audio_batches"].as_integer() > 0,
                            )
                        )
                    if run:
                        break
                    await asyncio.sleep(0.1)
            assert not running.done()
            assert run
            # 先让 WAV 落盘并提交，再模拟投递前进程中断。
            with (
                patch("finintel.recording.dispatch.enqueue_asr", side_effect=OSError("故障注入")),
                pytest.raises(OSError, match="故障注入"),
            ):
                await dispatch_audio(app.runtime, stack.providers, root, run.id)
            async with database.session() as db:
                assert await db.scalar(
                    select(MediaSegment.id).where(
                        MediaSegment.run_id == run.id, MediaSegment.track == "audio"
                    )
                )
                assert not await db.scalar(select(Task.id).where(Task.content_id == content))
            await recover_page(app.runtime, stack.providers, root)
            assert not running.done()
            async with database.session() as db:
                initial = (
                    await db.scalars(select(Task.id).where(Task.content_id == content))
                ).one()
        assert (
            await PgLeaseStore(database).recovery_point(creator, session)
            == running.result().session.last_end_ms
        )
        # 重启维护循环后自动发现尾批。再主动扫一轮，确认不会重复创建任务。
        async with (
            live_maintenance(app.runtime, stack.providers, root),
            asyncio.timeout(10),
        ):
            while True:
                async with database.session() as db:
                    tail = await db.scalar(
                        select(Task.id).where(Task.content_id == content, Task.id != initial)
                    )
                if tail:
                    break
                await asyncio.sleep(0.1)
        await recover_page(app.runtime, stack.providers, root)
        async with database.session() as db:
            assert (
                await db.scalar(
                    select(func.count()).select_from(Task).where(Task.content_id == content)
                )
                == 2
            )
            assert await db.get(Task, initial)
    finally:
        await database.dispose()


@pytest.mark.parametrize("session_state", ["CLOSED", "INTERRUPTED"])
def test_delete_history(session_state: str) -> None:
    asyncio.run(_delete_history(session_state))


async def _delete_history(session_state: str) -> None:
    from finintel.runtime.api import build_task_router
    from finintel.runtime.service import TaskRuntime

    async def allow() -> None:
        pass

    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, content, sid = await create_live(database)
        config = load_runtime_config(ROOT)
        runtime = TaskRuntime(database, limits=config.queues.limits, config=config)
        app = FastAPI()
        app.include_router(build_task_router(runtime, require_session=allow, require_csrf=allow))
        app.include_router(build_live_router(database, allow))
        async with database.session() as db, db.begin():
            db.add(Task(id=sid, kind="runtime.fake", state="RUNNING", idempotency_key=str(sid)))
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://fixture"
        ) as client:
            for path, kind in [("/tasks", "task"), ("/live-sessions", "live")]:
                url = f"{path}/{sid}"
                headers = {"If-Match": f'"{kind}-revision-0"'}
                assert (await client.delete(url)).status_code == 422
                assert (await client.delete(url, headers=headers)).status_code == 409
                async with database.session() as db, db.begin():
                    if kind == "task":
                        task = await db.get(Task, sid)
                        assert task
                        task.state = "SUCCESS"
                    else:
                        live = await db.get(LiveSession, sid)
                        assert live
                        live.state = session_state
                        live.ended_at = datetime.now(UTC)
                assert (await client.delete(url, headers={"If-Match": "stale"})).status_code == 412
                assert (await client.get(url)).json()["delete_blocker"] is None

                async def blocked(
                    reason: str, url: str = url, headers: dict[str, str] = headers
                ) -> None:
                    message = (await client.get(url)).json()["delete_blocker"]
                    assert reason in message
                    response = await client.delete(url, headers=headers)
                    assert response.status_code == 409
                    assert response.json()["detail"] == message

                if kind == "task":
                    async with database.session() as db, db.begin():
                        parent = await db.get(Task, sid)
                        assert parent
                        parent.result_manifest = {"failure": {"side_effect_state": "unknown"}}
                    await blocked("对账")
                    async with database.session() as db, db.begin():
                        parent = await db.get(Task, sid)
                        assert parent
                        parent.result_manifest = {}
                        db.add(
                            Task(
                                id=content,
                                kind="runtime.fake",
                                state="RUNNING",
                                idempotency_key=str(content),
                            )
                        )
                        await db.flush()
                        db.add(TaskDependency(task_id=content, depends_on_id=sid))
                    await blocked("下游")
                    async with database.session() as db, db.begin():
                        child = await db.get(Task, content)
                        assert child
                        child.state = "SUCCESS"
                        db.add(
                            Task(
                                id=creator,
                                kind="runtime.fake",
                                state="RETRY_WAITING",
                                rerun_of_task_id=content,
                                idempotency_key=str(creator),
                            )
                        )
                    await blocked("重试")
                    async with database.session() as db, db.begin():
                        retry = await db.get(Task, creator)
                        assert retry
                        retry.state = "CANCELLED"
                else:
                    now = datetime.now(UTC)
                    async with database.session() as db, db.begin():
                        live = await db.get(LiveSession, sid)
                        assert live
                        db.add(
                            RecordingLease(
                                id=sid,
                                creator_id=creator,
                                account_id=live.account_id,
                                session_id=sid,
                                owner_id="fixture",
                                fence=1,
                                heartbeat_at=now,
                                expires_at=now + timedelta(minutes=5),
                            )
                        )
                    await blocked("租约")
                    async with database.session() as db, db.begin():
                        lease = await db.get(RecordingLease, sid)
                        assert lease
                        lease.expires_at = now - timedelta(seconds=1)
                        db.add(
                            Task(
                                kind="live_segment.asr",
                                state="WAITING_BUDGET",
                                content_id=content,
                                idempotency_key="asr-" + str(sid),
                            )
                        )
                    await blocked("转写")
                    async with database.session() as db, db.begin():
                        asr = await db.scalar(select(Task).where(Task.content_id == content))
                        assert asr
                        asr.state = "SUCCESS"
                assert (await client.get(url)).json()["delete_blocker"] is None
                if kind == "live":
                    from finintel.runtime.snapshot import SnapshotService

                    snapshots = SnapshotService(database)
                    assert str(sid) not in [
                        s["id"] for s in (await snapshots.build()).live_sessions
                    ]
                for _ in range(2):
                    assert (await client.delete(url, headers=headers)).status_code == 204
                assert str(sid) not in [r["id"] for r in (await client.get(path)).json()["items"]]
                if kind == "live":
                    assert (await client.get(url)).status_code == 404
                    if session_state == "INTERRUPTED":
                        async with database.session_factory.begin() as db:
                            resumed = await db.get(LiveSession, sid)
                            assert resumed
                            resumed.state = "ACTIVE"
                            resumed.ended_at = None
                        assert str(sid) in [
                            s["id"] for s in (await snapshots.build()).live_sessions
                        ]
                        assert (await client.get(url)).status_code == 200
                        assert (await client.delete(url, headers=headers)).status_code == 409
                        async with database.session_factory.begin() as db:
                            resumed = await db.get(LiveSession, sid)
                            assert resumed
                            resumed.state = "INTERRUPTED"
                            resumed.ended_at = datetime.now(UTC)
                        assert (await client.get(url)).status_code == 200
                        assert (await client.delete(url, headers=headers)).status_code == 204
                        assert (await client.get(url)).status_code == 404
                else:
                    from finintel.runtime.errors import TaskNotFound

                    with pytest.raises(TaskNotFound):
                        await runtime.get_task(sid, visible_only=True)
                    assert (await runtime.get_task(sid)).task.state == "SUCCESS"
        async with database.session() as db:
            assert await db.get(LiveSession, sid)
    finally:
        await database.dispose()


def test_retrying_hls_projects_waiting_in_list_and_detail() -> None:
    asyncio.run(_retrying_hls_projection())


async def _retrying_hls_projection() -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, sid = await create_live(database)
        async with database.session() as db:
            now = (await db.execute(select(func.statement_timestamp()))).scalar_one()
            run = RecordingRun(
                session_id=sid,
                run_no=1,
                fence=1,
                state="STOPPED",
                started_at=now - timedelta(seconds=20),
                ended_at=now,
                process_info={
                    "auto_identity": "a" * 64,
                    "synthetic": False,
                    "continuous": True,
                    "retry_policy": "bili_incident_v1",
                    "media_requested": True,
                    "media_started": True,
                    "input_protocol": "HLS",
                    "stop_reason": "TIMEOUT",
                    "next_input_protocol": "FLV",
                    "reconnect_attempt": 0,
                },
            )
            db.add(run)
            await db.flush()
            run.process_info = {
                **run.process_info,
                "input_first_media_at": run.started_at.isoformat(),
                "candidate_failures": {"PLAY_URL:FLV:DNS_TEMPORARY_FAILURE": 1},
            }
            db.add(
                RecordingGap(
                    session_id=sid,
                    start_ms=100,
                    end_ms=900,
                    reason="MEDIA_DISCONTINUITY",
                    precision="PTS",
                )
            )
            await db.flush()
            evidence = (await db.execute(detail_query(sid))).mappings().one()
            quality = summarize(
                evidence["detected_at"], evidence["quality_runs"], evidence["quality_gaps"]
            )
            assert quality is not None
            assert quality.dns_failed_candidates == 1
            assert quality.last_protocol == "HLS"
            assert quality.verified_gap_ms == 800
            for query in (session_query().where(LiveSession.id == sid), detail_query(sid)):
                (view,) = await sessions(db, query)
                assert view.recording_state == "RETRY_WAIT"
                assert view.recording_stop_reason == "TIMEOUT"
                assert not {"run_id", "run_no", "run_info"}.intersection(view.model_dump())
            await db.refresh(run)
            assert run.state == "STOPPED"
            run.process_info = {**run.process_info, "manual_stop": True}
            await db.flush()
            (view,) = await sessions(db, detail_query(sid))
            assert view.recording_state == "STOPPED"
            assert view.recording_stop_reason == "MANUAL"
    finally:
        await database.dispose()


@pytest.mark.parametrize(("platform", "protocol"), [("bilibili", "HLS"), ("douyin", "FLV")])
def test_live_monitor_and_media_evidence_during_drain(platform: str, protocol: str) -> None:
    asyncio.run(_drain_projection(platform, protocol))


async def _drain_projection(platform: str, protocol: str) -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, _, sid = await create_live(database)
        async with database.session() as db:
            live = await db.get(LiveSession, sid)
            assert live is not None
            account = await db.get(PlatformAccount, live.account_id)
            assert account is not None
            if platform == "douyin":
                account.platform, account.room_id, account.web_rid = "douyin", None, "123"
                account.platform_user_id = "456"
                live.external_session_key = "789"
            now = (await db.execute(select(func.statement_timestamp()))).scalar_one()
            binding = {"session_id": str(sid), "revision": account.room_binding_revision}
            confirmed = {**binding, "provider_room_id": live.external_session_key}
            cursor = MonitorCursor(
                account_id=account.id,
                kind="live",
                state="LIVE",
                last_success_at=now,
                cursor_data=confirmed,
            )
            info = {
                "continuous": True,
                "input_protocol": protocol,
                "start_ms": 0,
                "last_end_ms": 30000,
                "media_stall_at": (now - timedelta(seconds=3)).isoformat(),
                "input_last_media_at": (now - timedelta(seconds=8)).isoformat(),
                "reconnect_attempt": 2,
            }
            run = RecordingRun(
                session_id=sid,
                run_no=1,
                fence=1,
                state="RECORDING",
                started_at=now - timedelta(seconds=40),
                process_info=info,
            )
            db.add_all([cursor, run])
            await db.flush()
            query = session_query().where(LiveSession.id == sid)

            async def matches(term: str, *, archived: bool = False) -> bool:
                latest = _latest_run_query()
                duration = literal(30000) if archived else _recorded_duration_query()
                clause = live_search_filter(term, latest, duration)
                assert clause is not None
                search = session_query(latest, duration).where(LiveSession.id == sid, clause)
                return bool(await sessions(db, search))

            for source in (query, detail_query(sid)):
                (view,) = await sessions(db, source)
                assert view.platform_state == "LIVE"
                assert view.recording_state == "RECORDING"
                assert view.recording_input_stalled
                assert view.recorded_ms == 30000
            assert await matches("直播中 媒体接收停滞")
            assert not await matches("录制中")
            # 同一次运行新媒体恢复后，历史超时和重试次数都不能延续停滞提示。
            recovered = (
                "stream_first_media_after_reconnect_at"
                if protocol == "FLV"
                else "input_last_media_at"
            )
            run.process_info = {**info, recovered: now.isoformat()}
            cursor.state, cursor.cursor_data = "UNKNOWN", {**binding, "reason": "ERROR"}
            await db.flush()
            (view,) = await sessions(db, detail_query(sid))
            assert not view.recording_input_stalled
            assert view.platform_state == "UNKNOWN"
            assert await matches("直播状态待确认 录制中")
            assert not await matches("直播中")
            # 旧场或旧绑定的游标都不能接管本场展示。
            for change in ({"session_id": str(UUID(int=0))}, {"revision": 99}):
                cursor.cursor_data = {**binding, **change}
                await db.flush()
                (view,) = await sessions(db, query)
                assert view.platform_state == "LIVE"
            cursor.state, cursor.cursor_data = "OFFLINE", binding
            run.process_info = {**info, "media_stall_at": "2026-02-30T00:00:00+00:00"}
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.platform_state == "OFFLINE"
            assert not view.recording_input_stalled
            assert await matches("等待下播确认")
            assert not await matches("直播中")
            run.state, run.ended_at = "STOPPED", now - timedelta(seconds=1)
            run.process_info = {**info, "stop_reason": "OFFLINE"}
            await db.flush()
            (view,) = await sessions(db, detail_query(sid))
            assert (view.platform_state, view.recording_state) == ("OFFLINE", "STOPPED")
            assert not view.recording_input_stalled
            assert live.platform_state == "LIVE"
            assert live.state == "ACTIVE"
            cursor.state, cursor.cursor_data = "LIVE", confirmed
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.platform_state == "LIVE"
            assert view.recording_stop_reason == "OFFLINE"
            assert not await matches("等待下播确认")
            # 模拟已有 30 秒归档，停录前的 LIVE 不能盖过自然 EOF。
            run.process_info = {**info, "stop_reason": "STREAM_ENDED"}
            cursor.last_success_at = now - timedelta(seconds=3)
            for observed in ("LIVE", "UNKNOWN"):
                cursor.state = observed
                await db.flush()
                assert await matches("等待下播确认", archived=True)
                assert not await matches("直播中", archived=True)
                assert not await matches("直播状态待确认", archived=True)
            cursor.state, cursor.last_success_at = "LIVE", now
            for stamp, fresh in (
                ((now - timedelta(seconds=2)).isoformat(), False),
                ("invalid", False),
                ((now - timedelta(milliseconds=250)).isoformat(), True),
            ):
                cursor.cursor_data = {**confirmed, "probe_started_at": stamp}
                await db.flush()
                (view,) = await sessions(db, query)
                assert view.recording_live_after_stop is fresh
                assert (await matches("直播中", archived=True)) is fresh
                assert (await matches("等待下播确认", archived=True)) is not fresh
    finally:
        await database.dispose()


def test_live_progress_excludes_previous_offset_and_stalls() -> None:
    asyncio.run(_progress())


async def _progress() -> None:
    database = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, _, sid = await create_live(database)
        async with database.session() as db:
            now = (await db.execute(select(func.statement_timestamp()))).scalar_one()
            run = RecordingRun(
                session_id=sid,
                run_no=1,
                fence=1,
                state="RECORDING",
                started_at=now - timedelta(seconds=65),
                process_info={"start_ms": 20000, "last_end_ms": 80000},
            )
            db.add(run)
            await db.flush()
            live = await db.get(LiveSession, sid)
            assert live
            lease = RecordingLease(
                creator_id=creator,
                account_id=live.account_id,
                session_id=sid,
                owner_id=str(run.id),
                fence=1,
                heartbeat_at=now,
                expires_at=now + timedelta(seconds=30),
            )
            db.add(lease)
            query = session_query().where(LiveSession.id == sid)
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recorded_ms == 60000
            assert view.recording_elapsed_ms == 60000
            assert view.recording_elapsed_estimate_ms == view.recording_estimate_ms
            assert view.recording_estimate_ms is not None
            assert 65000 <= view.recording_estimate_ms <= 95000
            lease.heartbeat_at = now - timedelta(seconds=16)
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recording_estimate_ms is None
            assert view.recorded_ms == 60000
            assert view.recording_elapsed_ms == 60000
            lease.heartbeat_at = now
            run.started_at = now - timedelta(seconds=150)
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recording_estimate_ms is None
            # 预检耗时不计入进流；发布到单片的进度不改变已确认批次或上一代偏移。
            run.process_info = {"continuous": True, "start_ms": 20000}
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recording_estimate_ms is None
            part = [20000, 26068, 1234, "a" * 64]
            run.process_info = {**run.process_info, "hls_tail": [part]}
            await db.flush()
            (view,) = await sessions(db, query)
            assert (view.recorded_ms, view.recording_estimate_ms) == (0, 6068)
            assert (view.recording_elapsed_ms, view.recording_elapsed_estimate_ms) == (0, 6068)
            run.process_info = {
                **run.process_info,
                "last_end_ms": 80000,
                "hls_tail": [[80033, 86000, 123, "b" * 64]],
            }
            await db.flush()
            (view,) = await sessions(db, query)
            # 后一片长 5967 毫秒，33 毫秒片间差只进入时间轴跨度。
            assert (view.recorded_ms, view.recording_estimate_ms) == (60000, 65967)
            assert (view.recording_elapsed_ms, view.recording_elapsed_estimate_ms) == (60000, 66000)
            lease.heartbeat_at = now - timedelta(seconds=16)
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recording_estimate_ms is None
            lease.heartbeat_at = now
            run.process_info = {**run.process_info, "hls_tail": [part]}
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recording_estimate_ms is None
            run.process_info = {**run.process_info, "hls_tail": []}
            await db.flush()
            (view,) = await sessions(db, query)
            assert (view.recorded_ms, view.recording_estimate_ms) == (60000, 60000)
            assert (view.recording_elapsed_ms, view.recording_elapsed_estimate_ms) == (60000, 60000)
            run.process_info = {
                **run.process_info,
                "media_validation_state": "PENDING",
                "input_elapsed_ms": 125000,
            }
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recorded_ms == 60000
            assert view.recording_elapsed_ms == 60000
            assert view.recording_elapsed_estimate_ms == 125000
            run.state = "STOPPING"
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recorded_ms == 60000
            assert view.recording_elapsed_ms == 60000
            assert view.recording_estimate_ms is None
            run.ended_at = now
            run.state = "RECONNECT_WAIT"
            await db.flush()
            (view,) = await sessions(db, query)
            assert view.recorded_ms == 0
            assert view.recording_elapsed_ms == 0
            assert view.recording_estimate_ms is None
            await db.rollback()
    finally:
        await database.dispose()
