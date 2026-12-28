"""PT-026、版本读取及独立费用作用域；Fake 与本地 HTTP Mock。"""

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Literal
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from live_fixture import chat_tariff, create_live
from pydantic import SecretStr
from sqlalchemy import select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.budget import BudgetReservation, BudgetService
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.config.models import ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    RecordingGap,
    Setting,
    SourceAnchor,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_documents import mount_documents
from finintel.live_policy import CREATOR_PREFIX
from finintel.live_reconcile import pending_unknown, reconcile_unknown_calls
from finintel.live_reprocess import LiveReprocessRequest, reprocess
from finintel.runtime.api import install_runtime_exception_handlers
from finintel.runtime.config import load_runtime_config
from finintel.runtime.worker import RuntimeWorkerApp
from finintel.transcription.reading_layout import (
    BoundarySelection,
    candidates,
    compile_selection,
    document_id,
    input_digest,
    window_boundaries,
)
from finintel.transcription.reading_layout_jobs import (
    KIND,
    Window,
    enqueue_reading_layout,
    read_window,
    scan_reading_layouts,
)
from finintel.transcription.reading_query import audio_boundaries, current_layouts

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]
ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("real", [False, True])
def test_reading_layout_publication_and_stale_version(real: bool) -> None:
    asyncio.run(_pipeline(real))


def test_reading_prompt_review() -> None:
    asyncio.run(_pipeline(True, mode="review"))


@pytest.mark.parametrize("mode", ["invalid", "forced", "repair_wait"])
def test_system_layout_without_extra_provider_call(
    mode: Literal["invalid", "forced", "repair_wait"],
) -> None:
    asyncio.run(_pipeline(True, mode=mode))


def test_unsettled_layout_window_blocks_automatic_resend_after_pilot_change() -> None:
    asyncio.run(_pipeline(True, mode="unknown"))


def test_manual_layout_with_identical_breaks_replaces_system_provenance() -> None:
    asyncio.run(_pipeline(True, mode="manual"))


@pytest.mark.parametrize("mode", ["valid", "forced"])
def test_registered_gap_forces_paragraph_without_duplicate_spend(
    mode: Literal["valid", "forced"],
) -> None:
    asyncio.run(_pipeline(True, mode=mode, gap="registered"))


def test_late_gap_hides_crossing_breaks_without_resending_published_window() -> None:
    asyncio.run(_pipeline(True, gap="late"))


@pytest.mark.parametrize("gap", ["before_send", "before_repair"])
def test_gap_changed_after_reservation_cancels_without_sending(
    gap: Literal["before_send", "before_repair"],
) -> None:
    asyncio.run(_pipeline(True, gap=gap))


def _recording_gap(session_id: UUID) -> RecordingGap:
    return RecordingGap(
        session_id=session_id,
        start_ms=30_000,
        end_ms=60_000,
        reason="MEDIA_GAP",
        precision="PTS",
    )


def _transcript_app(db: Database) -> FastAPI:
    app = FastAPI()
    router = APIRouter()
    mount_documents(router, db)
    app.include_router(router)
    return app


async def _verify_gap(
    worker: RuntimeWorkerApp,
    pilot: ReadingLayoutPilot,
    task: Task,
    *,
    late: bool,
    forced: bool,
) -> None:
    db = worker.runtime.database
    assert isinstance(pilot.session_id, UUID)
    spec = Window.model_validate(task.input_manifest["semantic_inputs"])
    content = spec.content_id
    if late:
        assert "audio_gap_after" not in task.input_manifest["semantic_inputs"]
    assert spec.audio_gap_after == (() if late else (0,))
    assert task.input_manifest["external_side_effects"] is (not forced)
    async with db.session_factory.begin() as session:
        lines = await read_window(session, content, 1, 0)
        left, right = lines
        assert (left.sequence_no, right.sequence_no) == (0, 1)
        assert right.start_ms - left.end_ms == 30_000
        assert spec.digest == input_digest(lines)
        assert await audio_boundaries(session, content) == (
            frozenset() if late else frozenset({(1, 0)})
        )
        layouts = await current_layouts(session, content)
        prior = layouts[left.id][1]
        assert prior.source == ("deterministic" if forced else "model")
        assert prior.sentence_ends == prior.paragraph_ends == ([] if late else [7])
        if late:
            # 只有时间差时允许续句。发布后才登记缺口，不能改写原始版本或自动重发。
            session.add(_recording_gap(pilot.session_id))
        live = await session.get(LiveSession, pilot.session_id)
        assert live is not None
        live.state = "CLOSED"
        live.platform_state = "OFFLINE"
        live.ended_at = datetime.now(UTC)

    assert (
        await worker.task_worker.execute(
            task_id=task.id,
            dispatch_generation=task.dispatch_generation,
            worker_id="reading-gap-redelivery",
        )
    ).startswith("noop:")
    await scan_reading_layouts(worker.runtime, pilot, None)
    await scan_reading_layouts(
        worker.runtime, pilot.model_copy(update={"max_calls": pilot.max_calls + 1}), None
    )
    async with db.session() as session:
        boundaries = await audio_boundaries(session, content)
        assert boundaries == frozenset({(1, 0)})
        end = f"s1:{len(right.text)}"
        with pytest.raises(ValueError, match="不可跨越"):
            compile_selection(
                candidates(lines, 0, window_boundaries(lines, boundaries)),
                BoundarySelection(sentence_end_refs=["s0:7", end], paragraph_end_refs=[end]),
            )
        doc = await session.get(Document, document_id(content, 1, 0))
        assert doc
        assert doc.current_version_id == prior.layout_version_id
        jobs = await session.scalars(select(Task.id).where(Task.content_id == content))
        assert list(jobs) == [task.id]
        charges = await session.scalars(
            select(UsageLedger.quality)
            .join(UsageReservation, UsageReservation.id == UsageLedger.reservation_id)
            .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .where(TaskAttempt.task_id == task.id)
        )
        assert list(charges) == ([] if forced else ["reported"])

    # 页尾看不到右片时也要提示缺口。旧版只屏蔽缺少必选段末的那片。
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=_transcript_app(db)), base_url="http://test"
    ) as client:
        url = f"/contents/{content}/transcript"
        page = (await client.get(url, params={"limit": 1})).json()
        (first,) = page["items"]
        assert page["next_cursor"] == str(left.id)
        assert first["audio_gap_after"] is True
        # ADR-316：旧版跨缺口断点不再投影。保留历史版本，仅按当前原文重建必选边界。
        assert first["reading_breaks"]["paragraph_ends"] == [7]
        assert first["reading_breaks"]["sentence_ends"] == [7]
        assert first["reading_breaks"]["layout_version_id"] == str(prior.layout_version_id)
        assert first["reading_breaks"]["source"] == ("deterministic" if late or forced else "model")
        (second,) = (await client.get(url, params={"cursor": page["next_cursor"]})).json()["items"]
        assert second["audio_gap_after"] is False
        assert second["reading_breaks"]["paragraph_ends"] == [len(right.text)]


async def _manual_layout(
    worker: RuntimeWorkerApp, session_id: UUID, fallback: DocumentVersion
) -> None:
    request = LiveReprocessRequest(stage="reading", sequence=0)
    preview = await reprocess(worker.runtime, session_id, request)
    assert preview.task_id is None
    receipt = await reprocess(
        worker.runtime, session_id, request.model_copy(update={"confirm": preview.digest})
    )
    assert receipt.task_id
    job = (await worker.runtime.get_task(receipt.task_id)).task
    assert "boundary_after" not in job.input_manifest["semantic_inputs"]
    assert (
        await worker.task_worker.execute(
            task_id=job.id,
            dispatch_generation=job.dispatch_generation,
            worker_id="reading-manual-test",
        )
        == "completed:SUCCESS"
    )
    async with worker.runtime.database.session() as session:
        layout = await session.get(Document, fallback.document_id)
        assert layout
        assert layout.current_version_id
        current = await session.get(DocumentVersion, layout.current_version_id)
        assert current
        assert current.parent_version_id == fallback.id
        assert current.payload["annotations"] == fallback.payload["annotations"]
        assert current.origin == "ai"
        assert "boundary_after" not in current.payload
        run = await session.scalar(
            select(AgentRun)
            .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
            .where(TaskAttempt.task_id == job.id)
        )
        assert run
        assert run.state == "VALIDATED"
        assert current.agent_run_id == run.id


async def _pipeline(
    real: bool,
    mode: Literal[
        "valid", "review", "invalid", "forced", "repair_wait", "unknown", "manual"
    ] = "valid",
    *,
    gap: Literal["registered", "late", "before_send", "before_repair"] | None = None,
) -> None:
    db = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    asr = None
    chat = None
    recovery = mode in ("invalid", "repair_wait", "manual")
    try:
        _, content, session_id = await create_live(db)
        async with db.session() as session, session.begin():
            source_ids = []
            if gap == "registered":
                session.add(_recording_gap(session_id))
            ending = "说完。" if mode == "forced" else "说完。另一个观点是黄金。"
            for seq, body in enumerate(("这个观点还没有", ending)):
                start_ms = seq * (60_000 if gap else 30_000)
                doc = Document(id=uuid4(), kind="raw_asr", content_id=content)
                session.add(doc)
                await session.flush()
                ver = DocumentVersion(
                    id=uuid4(),
                    document_id=doc.id,
                    revision=1,
                    origin="source",
                    body=body,
                    payload={"simulated": not real},
                    schema_version="raw_asr.v1",
                    input_hash=str(uuid4()),
                )
                session.add(ver)
                await session.flush()
                doc.current_version_id = ver.id
                source = TranscriptSegment(
                    id=uuid4(),
                    content_id=content,
                    raw_document_id=doc.id,
                    part_no=1,
                    sequence_no=seq,
                    start_ms=start_ms,
                    end_ms=start_ms + 30_000,
                    precision="SEGMENT",
                )
                source_ids.append(source.id)
                session.add_all(
                    [
                        source,
                        SourceAnchor(
                            source_version_id=ver.id,
                            part_no=1,
                            start_ms=source.start_ms,
                            end_ms=source.end_ms,
                            precision="SEGMENT",
                            quote_text=body,
                        ),
                    ]
                )
        required = ["s0:7"] if gap == "registered" else []
        output = BoundarySelection(
            sentence_end_refs=[*required, "s1:3", "s1:12"],
            paragraph_end_refs=[*required, "s1:12"],
        )
        pilot = None
        calls = []
        if real:
            pilot = ReadingLayoutPilot(
                session_id=session_id,
                limit_cny="1",
                max_calls={"review": 4, "repair_wait": 1, "manual": 3}.get(mode, 2),
                price_version="correction-fixture",
                input_per_million="2",
                output_per_million="8",
            )

            async def reply(request: httpx.Request) -> httpx.Response:
                calls.append(request.url.path)
                if mode == "unknown":
                    # 已提交且仍执行中的请求不能被批量或指定任务的人工对账取得。
                    assert not await pending_unknown(db, [task.task.id])
                    assert all(row.task_id != task.task.id for row in await pending_unknown(db))
                    raise httpx.ReadTimeout("fixture", request=request)
                # 裸对象符合 Schema，但引用的是不允许结束句子的普通片尾。
                answer = (
                    {"sentence_end_refs": ["s0:7", "s1:12"], "paragraph_end_refs": ["s1:12"]}
                    if (recovery or gap == "before_repair") and len(calls) <= 2
                    else {"decision": "final", "output": output.model_dump(mode="json")}
                )
                return httpx.Response(
                    200,
                    json={
                        "id": f"reading-fixture-{len(calls)}",
                        "model": "deepseek-flash",
                        "choices": [
                            {
                                "message": {"content": json.dumps(answer)},
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {
                            "prompt_tokens": 200,
                            "completion_tokens": 50,
                            "prompt_cache_hit_tokens": 0,
                            "prompt_cache_miss_tokens": 200,
                        },
                    },
                )

            asr = DeepSeekASRProvider(
                Path("/private/tmp"),
                SecretStr("fixture"),
                rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
                price_version="fixture",
            )
            chat = DeepSeekCorrectionProvider(
                SecretStr("fixture"),
                pilot,
                transport=httpx.MockTransport(reply),
                tariff=chat_tariff(),
            )
        worker, _ = await build_application_worker(
            database=db,
            queue_database_url=os.environ["M004_APP_SYNC_DSN"],
            config=load_runtime_config(ROOT),
            config_dir=ROOT / "config",
            budget_limits=FAKE_BUDGET_LIMITS,
            real_asr=asr,
            real_sessions=(session_id,) if real else (),
            real_reading=chat,
        )
        assert len("说完。另一个观点是黄金。") == 12
        task = await enqueue_reading_layout(
            worker.runtime, content, 1, 0, fake_output=None if real else output, pilot=pilot
        )
        if gap in ("before_send", "before_repair"):
            original = BudgetService.mark_submitted
            sent = int(gap == "before_repair")

            async def inject_gap(service: BudgetService, reservation_id: UUID) -> BudgetReservation:
                reserved = await original(service, reservation_id)
                if len(calls) == sent:
                    async with db.session_factory.begin() as session:
                        session.add(_recording_gap(session_id))
                return reserved

            with patch.object(BudgetService, "mark_submitted", inject_gap):
                await worker.task_worker.execute(
                    task_id=task.task.id,
                    dispatch_generation=task.task.dispatch_generation,
                    worker_id="reading-layout-stale",
                )
            cancelled = (await worker.runtime.get_task(task.task.id)).task
            assert cancelled.state == "CANCELLED"
            assert cancelled.control_reason == "input_superseded"
            assert cancelled.result_manifest["side_effect_state"] == (
                "confirmed" if sent else "none"
            )
            assert len(calls) == sent
            async with db.session() as session:
                cancelled_run = (
                    await session.scalars(
                        select(AgentRun)
                        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                        .where(TaskAttempt.task_id == cancelled.id)
                    )
                ).one()
                assert cancelled_run.state == "CANCELLED"
                assert cancelled_run.finished_at
                reservations = await session.scalars(
                    select(UsageReservation.state).where(
                        UsageReservation.agent_run_id == cancelled_run.id
                    )
                )
                assert sorted(reservations) == (["released", "settled"] if sent else ["released"])
                assert not await current_layouts(session, content)
            return
        outcome = await worker.task_worker.execute(
            task_id=task.task.id,
            dispatch_generation=task.task.dispatch_generation,
            worker_id="reading-layout-test",
        )
        if recovery or mode == "unknown":
            assert outcome == "failed:READING_LAYOUT_FAILED"
            assert len(calls) == (2 if mode in ("invalid", "manual") else 1)
            assert pilot
            failed = (await worker.runtime.get_task(task.task.id)).task
            effect = "unknown" if mode == "unknown" else "confirmed"
            assert failed.result_manifest["failure"]["side_effect_state"] == effect
            async with db.session_factory.begin() as session:
                live = await session.get(LiveSession, session_id)
                assert live is not None
                live.state = "CLOSED"
                live.platform_state = "OFFLINE"
                live.ended_at = datetime.now(UTC)
                if mode == "manual":
                    session.add(
                        Setting(
                            key=CREATOR_PREFIX + str(live.creator_id),
                            value={
                                "settings": {"reading": True},
                                "since": {"reading": live.created_at.isoformat()},
                            },
                        )
                    )
            # 配置换版不能自动重发已付费失败或费用未明的同一窗口。
            changed = pilot.model_copy(update={"max_calls": pilot.max_calls + 1})

            async def assert_no_resend() -> None:
                await scan_reading_layouts(worker.runtime, changed, None)
                async with db.session() as session:
                    existing = await session.scalars(
                        select(Task.id).where(Task.content_id == content)
                    )
                    assert list(existing) == [failed.id]

            await assert_no_resend()
            if mode == "unknown":
                candidates = await pending_unknown(db, [failed.id])
                assert len(candidates) == 1
                assert candidates[0].reservation_state == "unknown"
                assert candidates[0] in await pending_unknown(db)
                assert not await pending_unknown(db, [])
                entries = await reconcile_unknown_calls(
                    db,
                    worker.runtime,
                    task_ids=[failed.id],
                    evidence="临时库模拟对账，不批准重发",
                    approve_retry=False,
                )
                assert len(entries) == 1
                assert not entries[0].requeued
                assert not await pending_unknown(db, [failed.id])
                await assert_no_resend()
                return
            await scan_reading_layouts(worker.runtime, pilot, None)
            async with db.session() as session:
                job = await session.scalar(
                    select(Task).where(
                        Task.kind == KIND,
                        Task.content_id == content,
                        Task.state == "QUEUED",
                    )
                )
                assert job
                assert not job.input_manifest["external_side_effects"]
                assert job.input_manifest["semantic_inputs"]["boundary_after"] == str(failed.id)
            outcome = await worker.task_worker.execute(
                task_id=job.id,
                dispatch_generation=job.dispatch_generation,
                worker_id="reading-layout-test",
            )
            await scan_reading_layouts(worker.runtime, pilot, None)
            assert (await worker.runtime.get_task(failed.id)).task.state == "FAILED"
        assert outcome == "completed:SUCCESS"
        if gap:
            assert pilot
            await _verify_gap(worker, pilot, task.task, late=gap == "late", forced=mode == "forced")
            assert calls == ([] if mode == "forced" else ["/chat/completions"])
            return
        if recovery or mode == "forced":
            async with db.session() as session:
                system_doc = await session.get(Document, document_id(content, 1, 0))
                assert system_doc is not None
                assert system_doc.current_version_id
                version = await session.get(DocumentVersion, system_doc.current_version_id)
                assert version
                assert version.origin == "system"
                assert version.agent_run_id is None
                layouts = await current_layouts(session, content)
                assert len(layouts) == 2
                assert {item.source for _, item in layouts.values()} == {
                    "settled_fallback" if recovery else "deterministic"
                }
                annotations = version.payload["annotations"]
                assert annotations[str(source_ids[0])] == {
                    "sentence_ends": [],
                    "paragraph_ends": [],
                }
                assert annotations[str(source_ids[1])] == {
                    "sentence_ends": [3, 12] if recovery else [3],
                    "paragraph_ends": [len(ending)],
                }
                if recovery:
                    assert version.payload["boundary_after"] == str(task.task.id)
                else:
                    assert not task.task.input_manifest["external_side_effects"]
                tasks = (
                    await session.scalars(select(Task).where(Task.content_id == content))
                ).all()
                assert len(tasks) == (2 if recovery else 1)
                expected_calls = {"invalid": 2, "repair_wait": 1, "forced": 0, "manual": 2}
                assert len(calls) == expected_calls[mode]
            if mode == "manual":
                await _manual_layout(worker, session_id, version)
                assert len(calls) == 3
                async with db.session() as session:
                    layouts = await current_layouts(session, content)
                    assert {item.source for _, item in layouts.values()} == {"model"}
            return
        if mode == "review":
            async with db.session_factory.begin() as session:
                live = await session.get(LiveSession, session_id)
                assert live is not None
                live.state = "CLOSED"
                live.platform_state = "OFFLINE"
                live.ended_at = datetime.now(UTC)
                run = await session.scalar(
                    select(AgentRun)
                    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                    .where(TaskAttempt.task_id == task.task.id)
                )
                assert run is not None
                source_run_id = str(run.id)
            api = FastAPI()
            install_runtime_exception_handlers(api)

            async def auth() -> None:
                pass

            api.include_router(
                build_prompt_admin_router(
                    db,
                    ROOT,
                    lambda value: hashlib.sha256(value).hexdigest(),
                    task_runtime=worker.runtime,
                    require_session=auth,
                    require_csrf=auth,
                )
            )
            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=api), base_url="http://test"
            ) as client:

                def key() -> dict[str, str]:
                    return {"Idempotency-Key": str(uuid4())}

                catalog = (await client.get("/prompts", params={"limit": 100})).json()["items"]
                template = next(item for item in catalog if item["key"] == "PT-026")
                path = f"/prompts/{template['id']}"
                versions = (await client.get(path + "/versions")).json()["items"]
                base = next(v for v in versions if v["state"] == "published")
                draft = (
                    await client.post(
                        path + "/versions",
                        headers=key(),
                        json={
                            "base_version_id": versions[0]["id"],
                            "body": base["body"] + "\n排版评测",
                            "model_role": base["model_role"],
                            "schema_ref": base["schema_ref"],
                            "change_reason": "评测",
                        },
                    )
                ).json()
                start = await client.post(
                    path + "/test",
                    headers=key(),
                    json={
                        "candidate_version_id": draft["id"],
                        "baseline_version_id": base["id"],
                        "task_code": "PT-026",
                        "mode": "provider",
                        "source_run_id": source_run_id,
                        "max_cost_cny": "0.2",
                    },
                )
                assert start.status_code == 202, start.text
                test = (await worker.runtime.get_task(UUID(start.json()["task_id"]))).task
                assert (
                    await worker.task_worker.execute(
                        task_id=test.id,
                        dispatch_generation=test.dispatch_generation,
                        worker_id="reading-review-fixture",
                    )
                    == "completed:SUCCESS"
                )
                report = (await client.get(path + "/tests")).json()["items"][0]["result"]
                assert report["safe_to_review"]
                assert len(calls) == 3
                release = await client.post(
                    f"/prompt-versions/{draft['id']}/publish",
                    headers={**key(), "If-Match": draft["etag"]},
                    json={
                        "expected_published_version_id": base["id"],
                        "test_task_ids": [str(test.id)],
                        "review_note": "HTTP Mock 评测人工确认",
                    },
                )
                assert release.status_code == 200, release.text
            return
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=_transcript_app(db)), base_url="http://test"
        ) as client:
            url = f"/contents/{content}/transcript"
            response = await client.get(url)
            assert response.status_code == 200
            first, second = response.json()["items"]
            assert first["reading_breaks"]["sentence_ends"] == []
            assert second["reading_breaks"]["sentence_ends"] == [3, 12]
            assert second["reading_breaks"]["simulated"] is not real
            assert second["reading_breaks"]["source"] == ("model" if real else "simulated")
            assert calls == (["/chat/completions"] if real else [])
            assert second["start_ms"] == 30000
            async with db.session() as session, session.begin():
                layout = await session.get(Document, document_id(content, 1, 0))
                assert layout is not None
                assert layout.current_version_id is not None
                prior = await session.get(DocumentVersion, layout.current_version_id)
                assert prior is not None
                invalid = DocumentVersion(
                    id=uuid4(),
                    document_id=layout.id,
                    revision=prior.revision + 1,
                    parent_version_id=prior.id,
                    origin=prior.origin,
                    body="",
                    payload={
                        "simulated": prior.payload["simulated"],
                        "annotations": {
                            str(source_ids[0]): {
                                "sentence_ends": [7],
                                "paragraph_ends": [],
                            }
                        },
                        "prompt_version_ids": prior.payload["prompt_version_ids"],
                    },
                    schema_version="transcript-reading.v1",
                    input_hash=prior.input_hash,
                )
                session.add(invalid)
                await session.flush()
                layout.current_version_id = invalid.id
            assert all(
                row["reading_breaks"] is None for row in (await client.get(url)).json()["items"]
            )
            async with db.session() as session, session.begin():
                updated_source = await session.get(TranscriptSegment, source_ids[1])
                assert updated_source is not None
                doc = Document(id=uuid4(), kind="transcript", content_id=content)
                session.add(doc)
                await session.flush()
                ver = DocumentVersion(
                    id=uuid4(),
                    document_id=doc.id,
                    revision=1,
                    origin="human",
                    body="说完。另一个观点是白银。",
                    schema_version="transcript-correction.v1",
                    input_hash=str(uuid4()),
                )
                session.add(ver)
                await session.flush()
                doc.current_version_id = ver.id
                updated_source.corrected_document_id = doc.id
            assert all(
                row["reading_breaks"] is None for row in (await client.get(url)).json()["items"]
            )
    finally:
        if asr is not None:
            await asr.close()
        if chat is not None:
            await chat.close()
        await db.dispose()
