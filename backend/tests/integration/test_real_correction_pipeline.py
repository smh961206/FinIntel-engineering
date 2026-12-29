"""真实路由的 HTTP Mock、临时 PG17 校对自动发布及预算门禁。"""

import asyncio
import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import chat_tariff, create_live
from pydantic import SecretStr
from sqlalchemy import select
from test_asr_persistence import fixture

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS, AIStack
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.glossary_usage import glossary_counts
from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.ai.prompt_review import PromptReviewHandler, ReviewSpec
from finintel.ai.resources import canonical_sha256
from finintel.collection.creator_api import build_creator_router
from finintel.config.models import ASRNextLive, CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    AuditLog,
    Content,
    Document,
    DocumentVersion,
    DomainEvent,
    GlossaryVersion,
    LiveSession,
    PlatformAccount,
    RecordingRun,
    Setting,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
    VersionCitation,
    VersionInput,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_maintenance import Page, live_maintenance
from finintel.live_media import seal_audio
from finintel.live_policy import (
    CREATOR_PREFIX,
    RECOVERY_PREFIX,
    STAGES,
    STANDARD_KEY,
    SUMMARY_PREFIX,
    Admission,
    authorized_session,
    check_creator_access,
    eligible_page,
    enable_standard_processing,
)
from finintel.runtime.api import install_runtime_exception_handlers
from finintel.runtime.config import load_runtime_config
from finintel.runtime.task_context import read_task_contexts
from finintel.runtime.worker import RuntimeWorkerApp
from finintel.timeline.progress import read_progress
from finintel.transcription import AudioSegment
from finintel.transcription.candidates import load_seed
from finintel.transcription.persistence import enqueue_asr
from finintel.transcription.reading_query import line_query
from finintel.transcription.real_correction import scan_real_correction, task_id

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]


def test_real_correction_pipeline(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path))


def test_authorized_prompt_review_pipeline(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path, review=True))


def test_automatic_next_live_pipeline(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path, automatic=True))


def test_account_live_pipeline(tmp_path: Path) -> None:
    asyncio.run(_scenario(tmp_path, automatic=True, account_mode=True))


@pytest.mark.parametrize(
    ("legacy", "raw_text"),
    [
        pytest.param(False, "融资容券", id="approved-alias"),
        pytest.param(False, "嗯。", id="short-no-glossary"),
        pytest.param(False, "听得到吗？大家下午好。", id="greeting-no-glossary"),
        pytest.param(True, "融资容券", id="legacy-free"),
    ],
)
def test_mandatory_correction_and_legacy_frozen_task(
    tmp_path: Path, legacy: bool, raw_text: str
) -> None:
    asyncio.run(_correction_and_rerun(tmp_path, legacy, raw_text))


def test_standard_processing() -> None:
    asyncio.run(_standard_processing())


async def _standard_processing() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        creator, content, session = await create_live(database)
        async with database.session_factory.begin() as db:
            await enable_standard_processing(db)
            cutoff = await db.scalar(select(Setting.updated_at).where(Setting.key == STANDARD_KEY))
            assert cutoff
            db.add(Setting(key=CREATOR_PREFIX + str(creator), value={"settings": {"asr": False}}))
            await db.flush()
            for stage in STAGES.values():
                assert await authorized_session(db, content, stage) == session
            live = await db.get(LiveSession, session)
            assert live
            live.ended_at = cutoff + timedelta(seconds=1)
            await db.flush()
            await enable_standard_processing(db)
            assert await authorized_session(db, content, "summary") == session
            live.ended_at = cutoff - timedelta(seconds=1)
            await db.flush()
            assert await authorized_session(db, content, "summary") is None
    finally:
        await database.dispose()


async def _correction_and_rerun(root: Path, legacy: bool, raw_text: str) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    creator, content, session = await create_live(database)
    pilot = CorrectionPilot(
        session_id=session,
        limit_cny="0.04" if legacy else "0.2",
        max_calls=3,
        price_version="correction-fixture",
        input_per_million="2",
        output_per_million="8",
    )
    audio_calls: list[int] = []
    chat_calls: list[str] = []
    has_alias = raw_text == "融资容券"
    expected_text = "融资融券" if has_alias else raw_text

    def asr(_: httpx.Request) -> httpx.Response:
        audio_calls.append(1)
        return httpx.Response(
            200,
            json={
                "request_id": f"correction-rerun-asr-{session}-{len(audio_calls)}",
                "text": raw_text,
                "duration_ms": 1,
            },
        )

    def chat(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        data = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        assert data["payload"]["segments"][0]["raw_text"] == raw_text
        chat_calls.append(data["payload"]["segment_refs"][0])
        proposals = []
        if has_alias:
            proposals.append(
                {
                    "original": raw_text,
                    "replacement": expected_text,
                    "reason": "已登记财经术语",
                    "uncertain": False,
                }
            )
        else:
            # 同场相邻分片也没有命中，排除邻文召回词条触发调用的可能。
            assert data["glossary"] == []
            assert data["creator_context"]["terms"] == []
        output = {
            "decision": "final",
            "output": {
                "segment_ref": data["payload"]["segment_refs"][0],
                "proposals": proposals,
            },
        }
        return httpx.Response(
            200,
            json={
                "id": f"correction-rerun-chat-{session}-{len(chat_calls)}",
                "model": "deepseek-flash",
                "choices": [
                    {
                        "message": {"content": json.dumps(output, ensure_ascii=False)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    provider = DeepSeekASRProvider(
        root,
        SecretStr("fixture"),
        rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
        price_version="fixture",
        transport=httpx.MockTransport(asr),
    )
    correction = DeepSeekCorrectionProvider(
        SecretStr("fixture"), pilot, transport=httpx.MockTransport(chat), tariff=chat_tariff()
    )
    try:
        run_id = uuid4()
        entries = {"terms": [{"term": "融资融券", "approved_aliases": ["融资容券"]}]}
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
                GlossaryVersion(
                    creator_id=creator,
                    revision=1,
                    state="published",
                    entries=entries,
                    checksum=canonical_sha256(entries),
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
        )
        for sequence in range(2):
            sealed = replace(fixture(run_id), seq=sequence, start_ms=sequence)
            artifact = await seal_audio(database, root, sealed)
            audio = AudioSegment.from_wav(
                sealed.wav, run_id=run_id, seq=sequence, start_ms=sequence, sample_count=16
            )
            queued = (
                await enqueue_asr(
                    app.runtime,
                    stack.providers,
                    artifact_id=artifact,
                    audio=audio,
                    sequence_no=sequence,
                )
            ).task
            assert (
                await app.task_worker.execute(
                    task_id=queued.id,
                    dispatch_generation=queued.dispatch_generation,
                    worker_id="local-noop-fixture",
                )
                == "completed:SUCCESS"
            )
        seed = load_seed(ROOT / "config/ai/correction-glossary.yaml")
        await scan_real_correction(app.runtime, pilot, seed)
        async with database.session() as db:
            tasks = list(
                await db.scalars(
                    select(Task)
                    .where(
                        Task.content_id == content,
                        Task.kind == "live_segment.correct",
                    )
                    .order_by(Task.created_at, Task.id)
                )
            )
        assert len(tasks) == 2
        if legacy:
            # 仅在临时库构造升级前的待执行任务，验证旧免费签名不会意外转为收费。
            async with database.session_factory.begin() as db:
                for queued_task in tasks:
                    old_task = await db.get(Task, queued_task.id)
                    assert old_task
                    manifest = old_task.input_manifest
                    old_task.input_manifest = {
                        **manifest,
                        "config_signature": canonical_sha256(
                            {
                                "prompt": "PT-025",
                                "pilot": {**pilot.model_dump(mode="json"), "auto_apply": False},
                                "seed": manifest["semantic_inputs"]["seed_hash"],
                            }
                        ),
                    }
        for task in tasks:
            assert (
                await app.task_worker.execute(
                    task_id=task.id,
                    dispatch_generation=task.dispatch_generation,
                    worker_id="local-noop-fixture",
                )
                == "completed:SUCCESS"
            )
        assert chat_calls == ([] if legacy else ["s01", "s01"])
        async with database.session() as db:
            rows = (await db.execute(line_query(content))).all()
            assert [row.text for row in rows] == [raw_text if legacy else expected_text] * 2
            versions = [await db.get(DocumentVersion, row.corrected_version_id) for row in rows]
            assert all(
                version and version.origin == ("system" if legacy else "ai") for version in versions
            )
            assert all(
                version and bool(version.payload.get("local_noop")) is legacy
                for version in versions
            )
            assert all(version and (version.agent_run_id is None) is legacy for version in versions)
            # 领取前的任务快照没有发布清单，按任务详情入口重新加载。
            tasks = list(await db.scalars(select(Task).where(Task.id.in_([t.id for t in tasks]))))
            contexts = await read_task_contexts(db, tasks)
            for ctx in contexts.values():
                assert ctx.correction_source == ("legacy" if legacy else "model")
            assert len(contexts) == 2
            progress = await read_progress(db, session, content)
            assert progress.correction_bps == 10000
            assert progress.correction_model_bps == (0 if legacy else 10000)
        for task in tasks:
            stored = (await app.runtime.get_task(task.id)).task
            assert bool(stored.result_manifest.get("local_noop")) is legacy
            assert stored.result_manifest.get("accepted_edits") == int(has_alias and not legacy)

        # 显式人工重校对仍会调用模型，可从本地直通版本继续生成新校对版本。
        from finintel.live_reprocess import LiveReprocessRequest, reprocess

        request = LiveReprocessRequest(stage="correction", sequence=0)
        preview = await reprocess(app.runtime, session, request)
        assert preview.task_id is None
        receipt = await reprocess(
            app.runtime, session, request.model_copy(update={"confirm": preview.digest})
        )
        assert receipt.task_id
        job = (await app.runtime.get_task(receipt.task_id)).task
        assert (
            await app.task_worker.execute(
                task_id=job.id,
                dispatch_generation=job.dispatch_generation,
                worker_id="local-noop-fixture",
            )
            == "completed:SUCCESS"
        )
        assert chat_calls == ["s01"] * (1 if legacy else 3)
        async with database.session() as db:
            row = (await db.execute(line_query(content))).all()[0]
            manual_version = await db.get(DocumentVersion, row.corrected_version_id)
            assert manual_version
            assert manual_version.origin == "ai"
            assert manual_version.agent_run_id is not None
            assert manual_version.body == expected_text
            progress = await read_progress(db, session, content)
            assert progress.correction_model_bps == (5000 if legacy else 10000)
            # 原有任务保持冻结来源，重新校对仅影响当前版本。
            finished = await db.get(Task, job.id)
            assert finished
            contexts = await read_task_contexts(db, [*tasks, finished], detail=True)
            assert contexts[tasks[0].id].correction_source == ("legacy" if legacy else "model")
            assert contexts[job.id].correction_source == "model"
    finally:
        await database.dispose()


def test_closed_backlog() -> None:
    asyncio.run(_closed_backlog())


async def _closed_backlog() -> None:
    from sqlalchemy import func

    from finintel.timeline.analysis import eligible

    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    try:
        _, content, session = await create_live(database)
        async with database.session_factory.begin() as db:
            await enable_standard_processing(db)
            live = await db.get(LiveSession, session)
            assert live
            account = await db.get(PlatformAccount, live.account_id)
            assert account
            account.live_enabled = False
            live.state = "CLOSED"
            live.platform_state = "OFFLINE"
            live.ended_at = await db.scalar(
                select(Setting.updated_at).where(Setting.key == STANDARD_KEY)
            )
            await db.flush()
            assert await authorized_session(db, content, "asr") is None
            grant = Setting(
                key=RECOVERY_PREFIX + str(session),
                value={
                    "account": str(account.id),
                    "revision": account.room_binding_revision,
                    "content": str(content),
                },
            )
            grant.updated_at = func.clock_timestamp()
            db.add(grant)
            await db.flush()
            await db.refresh(grant)
            for stage in STAGES.values():
                assert await authorized_session(db, content, stage) == (
                    None if stage == "summary" else session
                )
            assert await eligible(db, session) is None
            assert await eligible(db, session, backlog="timeline") == content
            assert await eligible(db, session, backlog="summary") is None
            summary = Setting(
                key=SUMMARY_PREFIX + str(session),
                value=dict(grant.value),
                updated_at=func.clock_timestamp(),
            )
            grant.value = {**grant.value, "completed": True}
            db.add(summary)
            await db.flush()
            await db.refresh(summary)
            for stage in STAGES.values():
                assert await authorized_session(db, content, stage) == (
                    session if stage == "summary" else None
                )
            assert await eligible(db, session, backlog="summary") == content
            assert await eligible(db, session, backlog="timeline") is None
            assert await eligible(db, session) is None
            grant.value = dict(summary.value)
            account.room_binding_revision += 1
            await db.flush()
            assert await authorized_session(db, content, "asr") is None
            assert await authorized_session(db, content, "summary") is None
            account.room_binding_revision -= 1
            summary.updated_at -= timedelta(days=2)
            grant.updated_at -= timedelta(days=2)
            await db.flush()
            assert await authorized_session(db, content, "timeline") is None
            assert await authorized_session(db, content, "summary") is None
    finally:
        await database.dispose()


async def _account_session(database: Database, creator: UUID, session: UUID) -> tuple[UUID, UUID]:
    async with database.session_factory.begin() as db:
        old = await db.get(LiveSession, session)
        assert old
        account_id = old.account_id
        old.state = "CLOSED"
        old.ended_at = datetime.now(UTC)
        old.platform_state = "OFFLINE"
        other = PlatformAccount(
            creator_id=creator,
            platform="douyin",
            external_uid=str(uuid4()),
            live_enabled=True,
            web_rid="888",
            platform_user_id=str(creator.int),
            room_binding_state="VERIFIED",
        )
        db.add(other)

    async def authenticated() -> None:
        return None

    api = FastAPI()
    api.include_router(
        build_creator_router(
            database, lambda raw: "test", require_session=authenticated, require_csrf=authenticated
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=api), base_url="http://fixture"
    ) as client:
        path = f"/creators/{creator}/live-ai"
        global_path = "/settings/live-ai"
        assert (await client.get(path)).status_code == 404
        assert (await client.get(global_path)).status_code == 404
        enabled = {"asr": True}
        assert (
            await client.patch(
                f"/accounts/{account_id}",
                headers={"If-Match": '"account-revision-0"'},
                json={"live_ai": {**enabled, "revision": 0}},
            )
        ).status_code == 422
        listing = (await client.get(f"/creators/{creator}/accounts")).json()["items"]
        assert len(listing) == 2
        assert all("live_ai" not in account for account in listing)
    async with database.session_factory.begin() as db:
        await enable_standard_processing(db)
        cutoff = await db.scalar(select(Setting.updated_at).where(Setting.key == STANDARD_KEY))
        assert cutoff
        previous = await db.get(LiveSession, session)
        assert previous
        previous.ended_at = cutoff - timedelta(seconds=1)
        await db.flush()
        assert await authorized_session(db, old.content_id, "asr") is None
        content = uuid4()
        db.add(
            Content(id=content, creator_id=creator, kind="live", title="长期授权", state="active")
        )
        await db.flush()
        now = datetime.now(UTC)
        live = LiveSession(
            id=uuid4(),
            content_id=content,
            creator_id=creator,
            account_id=account_id,
            room_id="123",
            state="ACTIVE",
            platform_state="LIVE",
            detected_at=now,
            clock_origin_at=now,
        )
        db.add(live)
        await db.flush()
        assert await authorized_session(db, content, "asr") == live.id
        return content, live.id


async def _scenario(
    root: Path, review: bool = False, automatic: bool = False, account_mode: bool = False
) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    creator, content, session = await create_live(database)
    scope = None
    if account_mode:
        from live_fixture import seed_system_budget

        await seed_system_budget(database)
        content, session = await _account_session(database, creator, session)
    elif automatic:
        async with database.session() as db:
            live = await db.get(LiveSession, session)
            assert live
            scope = ASRNextLive(
                creator_id=creator,
                creator_name="离线测试",
                account_id=live.account_id,
                platform="bilibili",
                room_id="123",
                # 场次创建和授权边界共用 PG 时钟，避免宿主与临时库时差导致误拒。
                armed_after=live.created_at,
                limit_cny=Decimal("2"),
            )
    pilot = CorrectionPilot(
        session_id="account" if account_mode else ("next_live" if automatic else session),
        limit_cny="1" if automatic else ("0.2" if review else "0.04"),
        max_calls=1 if account_mode else 7 if automatic else (5 if review else 2),
        price_version="correction-fixture",
        input_per_million="2",
        output_per_million="8",
    )
    audio_calls = []
    chat_calls = []

    def asr(_: httpx.Request) -> httpx.Response:
        audio_calls.append(1)
        return httpx.Response(
            200,
            json={
                "request_id": f"correction-asr-{len(audio_calls)}",
                # 自动场次含可选句末，首窗与尾窗都需模型判断。
                "text": "融资容券。继续。" if automatic else "融资容券",
                "duration_ms": 1,
            },
        )

    def chat(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        data = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        if "boundary_refs" in data["payload"]:
            refs = [
                item["boundary_ref"]
                for item in data["payload"]["candidates"]
                if item["required"] or item["kind"] == "terminal"
            ]
            assert all(part["text"] == "融资融券。继续。" for part in data["payload"]["segments"])
            chat_calls.append("reading")
            return httpx.Response(
                200,
                json={
                    "id": f"next-reading-{len(chat_calls)}",
                    "model": "deepseek-flash",
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "decision": "final",
                                        "output": {
                                            "sentence_end_refs": refs,
                                            "paragraph_end_refs": refs,
                                        },
                                    }
                                )
                            },
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": 100, "completion_tokens": 50},
                },
            )
        ref = data["payload"]["segment_refs"][0]
        assert data["payload"]["context"]
        assert "融资融券" in data["creator_context"]["terms"]
        chat_calls.append(ref)
        output = {
            "decision": "final",
            "output": {
                "segment_ref": ref,
                "proposals": [
                    {
                        "original": "融资容券",
                        "replacement": "融资融券",
                        "reason": "已登记财经术语",
                        "uncertain": False,
                    }
                ],
            },
        }
        return httpx.Response(
            200,
            json={
                "id": f"correction-chat-{len(chat_calls)}",
                "model": "deepseek-flash",
                "choices": [
                    {
                        "message": {"content": json.dumps(output, ensure_ascii=False)},
                        "finish_reason": "stop",
                    }
                ],
                "usage": {"prompt_tokens": 100, "completion_tokens": 50},
            },
        )

    provider = DeepSeekASRProvider(
        root,
        SecretStr("fixture"),
        rate_per_hour=FAKE_BUDGET_LIMITS.daily_limit / 10,
        price_version="fixture",
        transport=httpx.MockTransport(asr),
    )
    correction = DeepSeekCorrectionProvider(
        SecretStr("fixture"), pilot, transport=httpx.MockTransport(chat), tariff=chat_tariff()
    )
    reading = (
        DeepSeekCorrectionProvider(
            SecretStr("fixture"),
            ReadingLayoutPilot.model_validate(pilot.model_dump()),
            transport=httpx.MockTransport(chat),
            tariff=chat_tariff(),
        )
        if automatic
        else None
    )
    try:
        run_id = uuid4()
        entries = {"terms": [{"term": "融资融券", "approved_aliases": ["融资容券"]}]}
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
                GlossaryVersion(
                    creator_id=creator,
                    revision=1,
                    state="published",
                    entries=entries,
                    checksum=canonical_sha256(entries),
                )
            )

        async def build() -> tuple[RuntimeWorkerApp, AIStack]:
            return await build_application_worker(
                database=database,
                queue_database_url=os.environ["M004_APP_SYNC_DSN"],
                config=load_runtime_config(ROOT),
                config_dir=ROOT / "config",
                budget_limits=FAKE_BUDGET_LIMITS,
                real_asr=provider,
                real_sessions=() if automatic else (session,),
                next_live=scope,
                account_mode=account_mode,
                real_reading=reading,
                real_correction=correction,
            )

        app, stack = await build()
        for sequence in range(7 if automatic else 2):
            sealed = replace(fixture(run_id), seq=sequence, start_ms=sequence)
            artifact = await seal_audio(database, root, sealed)
            audio = AudioSegment.from_wav(
                sealed.wav, run_id=run_id, seq=sequence, start_ms=sequence, sample_count=16
            )
            queued = (
                await enqueue_asr(
                    app.runtime,
                    stack.providers,
                    artifact_id=artifact,
                    audio=audio,
                    sequence_no=sequence,
                )
            ).task
            assert (
                await app.task_worker.execute(
                    task_id=queued.id,
                    dispatch_generation=queued.dispatch_generation,
                    worker_id="correction-fixture",
                )
                == "completed:SUCCESS"
            )
        if automatic:
            assert reading
            assert isinstance(reading.pilot, ReadingLayoutPilot)
            stages: dict[str, Page] = {}

            async def collect(
                name: str, scan: Page, *, interval: float, wake: asyncio.Event | None = None
            ) -> None:
                stages[name] = scan

            async def scan_all(stage: str) -> None:
                # 账号模式按 UUID 每页四场，关场后目标可能从活动集合移到后续页。
                cursor = None
                seen: set[UUID] = set()
                while (cursor := await stages[stage](cursor)) is not None:
                    assert cursor not in seen
                    seen.add(cursor)

            async def stage_tasks(kind: str) -> list[Task]:
                async with database.session() as db:
                    return list(
                        await db.scalars(
                            select(Task).where(Task.content_id == content, Task.kind == kind)
                        )
                    )

            async def execute(task: Task) -> None:
                assert (
                    await app.task_worker.execute(
                        task_id=task.id,
                        dispatch_generation=task.dispatch_generation,
                        worker_id="automatic-fixture",
                    )
                    == "completed:SUCCESS"
                )

            for cycle in range(3):
                if cycle:
                    app, stack = await build()
                stages.clear()
                with patch("finintel.live_maintenance._poll", side_effect=collect):
                    async with live_maintenance(
                        app.runtime,
                        stack.providers,
                        root,
                        next_live=scope,
                        account_mode=account_mode,
                        correction_pilot=pilot,
                        reading_layout_pilot=reading.pilot,
                        correction_seed_path=ROOT / "config/ai/correction-glossary.yaml",
                    ):
                        await asyncio.sleep(0)
                        await scan_all("real-correction")
                        work = await stage_tasks("live_segment.correct")
                        assert len(work) == 7
                        await scan_all("reading-layout")
                        if cycle == 0:
                            await execute(work[0])
                            assert not await stage_tasks("transcript.reading_layout")
                            continue
                        if cycle == 1:
                            assert not await stage_tasks("transcript.reading_layout")
                            for task in work:
                                if task.state != "SUCCESS":
                                    await execute(task)
                            await scan_all("reading-layout")
                            (current,) = await stage_tasks("transcript.reading_layout")
                            await execute(current)
                            async with database.session_factory.begin() as db:
                                live = await db.get(LiveSession, session)
                                assert live
                                live.state = "CLOSED"
                                live.platform_state = "OFFLINE"
                                live.ended_at = datetime.now(UTC)
                            await scan_all("reading-layout")
                            assert len(await stage_tasks("transcript.reading_layout")) == 1
                            async with database.session_factory.begin() as db:
                                recording = await db.get(RecordingRun, run_id)
                                assert recording
                                recording.state = "STOPPED"
                                recording.ended_at = datetime.now(UTC)
                            continue
                        layouts = await stage_tasks("transcript.reading_layout")
                        assert len(layouts) == 2
                        await execute(next(task for task in layouts if task.state != "SUCCESS"))
                        await scan_all("reading-layout")
                        published = await stage_tasks("transcript.reading_layout")
                        assert len(published) == 2
                        assert all(task.state == "SUCCESS" for task in published)
            assert chat_calls == ["s01"] * 7 + ["reading", "reading"]
            assert len(audio_calls) == 7
            async with database.session() as db:
                progress = await read_progress(db, session, content)
                assert progress.correction_bps == progress.correction_model_bps == 10000
                assert progress.reading_bps == progress.reading_model_bps == 10000
                assert progress.reading_deterministic_bps == progress.reading_fallback_bps == 0
            if account_mode:
                from finintel.live_health import stage_health
                from finintel.live_reprocess import LiveReprocessRequest, reprocess
                from finintel.runtime.errors import RerunNotAllowed

                # ADR-191 校时产生的机器派生版沿用原文，模型运行保存在父版本。
                async with database.session_factory.begin() as db:
                    sample = await db.scalar(
                        select(TranscriptSegment).where(
                            TranscriptSegment.content_id == content,
                            TranscriptSegment.sequence_no == 0,
                        )
                    )
                    assert sample
                    current_raw = await db.get(Document, sample.raw_document_id)
                    assert current_raw
                    assert current_raw.current_version_id
                    current_corrected = await db.get(Document, sample.corrected_document_id)
                    assert current_corrected
                    previous = await db.get(DocumentVersion, current_corrected.current_version_id)
                    assert previous
                    ref = await db.get(VersionCitation, (previous.id, 0))
                    assert ref
                    calibrated = DocumentVersion(
                        document_id=current_corrected.id,
                        revision=previous.revision + 1,
                        origin="system",
                        parent_version_id=previous.id,
                        body=previous.body,
                        payload=previous.payload,
                        schema_version=previous.schema_version,
                        input_hash=previous.input_hash,
                        change_reason="离线校时",
                    )
                    db.add(calibrated)
                    await db.flush()
                    db.add(
                        VersionInput(
                            version_id=calibrated.id,
                            input_version_id=current_raw.current_version_id,
                            role="raw_asr",
                        )
                    )
                    db.add(
                        VersionCitation(
                            version_id=calibrated.id, anchor_id=ref.anchor_id, position=0
                        )
                    )
                    current_corrected.current_version_id = calibrated.id
                async with database.session() as db:
                    progress = await read_progress(db, session, content)
                    assert progress.correction_model_bps == 10000
                    # 校时改变第一窗的摘要，但末窗及其邻文仍有效。
                    assert progress.reading_bps == progress.reading_model_bps == 10000 // 7
                for operation in ("asr", "correction", "reading"):
                    req = LiveReprocessRequest(stage=operation, sequence=0)
                    preview = await reprocess(app.runtime, session, req)
                    assert not preview.task_id
                    with pytest.raises(RerunNotAllowed):
                        await reprocess(
                            app.runtime, session, req.model_copy(update={"confirm": "0" * 64})
                        )
                    confirmed = req.model_copy(update={"confirm": preview.digest})
                    receipt = await reprocess(app.runtime, session, confirmed)
                    assert receipt.task_id
                    assert await reprocess(app.runtime, session, confirmed) == receipt
                    job = (await app.runtime.get_task(receipt.task_id)).task
                    assert job.rerun_of_task_id
                    await execute(job)
                    if operation == "asr":
                        result = (await app.runtime.get_task(job.id)).task.result_manifest
                        assert result["candidate"] is True
                        async with database.session() as db:
                            live_raw = await db.get(Document, sample.raw_document_id)
                            assert live_raw
                            assert live_raw.current_version_id == current_raw.current_version_id
                            assert result["result_version_ids"] != [
                                str(live_raw.current_version_id)
                            ]
                async with database.session() as db:
                    health = await stage_health(db, content)
                    assert len(health) == 3
                    assert all(not x.failures for x in health)
                async with database.session_factory.begin() as db:
                    entry = await db.scalar(
                        select(UsageReservation)
                        .join(AgentRun, AgentRun.id == UsageReservation.agent_run_id)
                        .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                        .join(Task, Task.id == TaskAttempt.task_id)
                        .where(Task.content_id == content)
                    )
                    assert entry
                    admitted = await db.scalar(
                        select(AuditLog.changes).where(
                            AuditLog.object_id == entry.id,
                            AuditLog.operation == "creator.live_ai_admitted",
                        )
                    )
                    snapshot = Admission.model_validate(admitted)
                    assert snapshot.creator_id == creator
                    assert snapshot.source == "standard"
                    assert snapshot.unlimited
                    live = await db.get(LiveSession, session)
                    assert live

                    account = await db.scalar(
                        select(PlatformAccount).where(
                            PlatformAccount.creator_id == creator,
                            PlatformAccount.platform == "douyin",
                        )
                    )
                    assert account
                    now = datetime.now(UTC)
                    second_content = uuid4()
                    db.add(
                        Content(
                            id=second_content,
                            creator_id=creator,
                            kind="live",
                            title="第二场",
                            state="active",
                        )
                    )
                    await db.flush()
                    second = LiveSession(
                        id=uuid4(),
                        content_id=second_content,
                        creator_id=creator,
                        account_id=account.id,
                        room_id="888",
                        state="ACTIVE",
                        platform_state="LIVE",
                        detected_at=now,
                        clock_origin_at=now,
                    )
                    db.add(second)
                    await db.flush()
                    assert await authorized_session(db, second_content, "asr") == second.id
                    assert isinstance(
                        await check_creator_access(db, second_content, "live_segment.correct"),
                        Admission,
                    )
                    assert await authorized_session(db, content, "correction") == session
                    assert await authorized_session(db, content, "reading") == session
                    assert second.id in (await eligible_page(db, "reading", None))[0]
                    account.web_rid = "999"
                    await db.flush()
                    assert await authorized_session(db, second_content, "asr") is None
                    account.web_rid = "888"
                    account.live_enabled = False
                    await db.flush()
                    assert await authorized_session(db, second_content, "asr") is None
                    assert await authorized_session(db, content, "asr") == session

            return
        seed = load_seed(ROOT / "config/ai/correction-glossary.yaml")
        await asyncio.gather(
            scan_real_correction(app.runtime, pilot, seed),
            scan_real_correction(app.runtime, pilot, seed),
        )
        async with database.session() as db:
            lines = (
                await db.scalars(
                    select(TranscriptSegment)
                    .where(TranscriptSegment.content_id == content)
                    .order_by(TranscriptSegment.sequence_no)
                )
            ).all()
            rows = (await db.execute(line_query(content))).all()
            assert [row.text for row in rows] == ["融资容券", "融资容券"]
            tasks = (
                await db.scalars(
                    select(Task).where(
                        Task.content_id == content, Task.kind == "live_segment.correct"
                    )
                )
            ).all()
            assert len(tasks) == 2
            names = ["融资融券", "宁德时代"]
            before = await glossary_counts(db, None, names)
            assert await glossary_counts(db, creator, names) == dict.fromkeys(names, 0)
        raw_version_ids = [row.raw_version_id for row in rows]
        assert len(lines) == 2
        assert (
            await app.task_worker.execute(
                task_id=task_id(raw_version_ids[0]),
                dispatch_generation=1,
                worker_id="correction-fixture",
            )
            == "completed:SUCCESS"
        )
        async with database.session() as db:
            expected = {"融资融券": 1, "宁德时代": 0}
            assert await glossary_counts(db, creator, names) == expected
            assert await glossary_counts(db, uuid4(), names) == dict.fromkeys(names, 0)
            assert await glossary_counts(db, None, names) == {
                **before,
                "融资融券": before["融资融券"] + 1,
            }
        if review:
            async with database.session_factory.begin() as db:
                live = await db.get(LiveSession, session)
                assert live is not None
                live.state = "CLOSED"
                live.platform_state = "OFFLINE"
                live.ended_at = datetime.now(UTC)
                run = await db.scalar(
                    select(AgentRun)
                    .join(TaskAttempt, TaskAttempt.id == AgentRun.task_attempt_id)
                    .where(TaskAttempt.task_id == task_id(raw_version_ids[0]))
                )
                assert run is not None
                source_run_id = str(run.id)
                old_rows = (await db.execute(line_query(content))).all()
                old_versions = [row.corrected_version_id for row in old_rows]
            api = FastAPI()
            install_runtime_exception_handlers(api)

            async def auth() -> None:
                pass

            api.include_router(
                build_prompt_admin_router(
                    database,
                    ROOT,
                    lambda value: hashlib.sha256(value).hexdigest(),
                    task_runtime=app.runtime,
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
                template = next(item for item in catalog if item["key"] == "PT-025")
                path = f"/prompts/{template['id']}"
                versions = (await client.get(path + "/versions")).json()["items"]
                base = next(item for item in versions if item["state"] == "published")
                draft = (
                    await client.post(
                        path + "/versions",
                        headers=key(),
                        json={
                            "base_version_id": versions[0]["id"],
                            "body": base["body"] + "\n评测候选",
                            "model_role": base["model_role"],
                            "schema_ref": base["schema_ref"],
                            "change_reason": "评测",
                        },
                    )
                ).json()
                limited = await client.post(
                    path + "/test",
                    headers=key(),
                    json={
                        "candidate_version_id": draft["id"],
                        "baseline_version_id": base["id"],
                        "task_code": "PT-025",
                        "mode": "provider",
                        "source_run_id": source_run_id,
                        "max_cost_cny": "0.00000001",
                    },
                )
                assert limited.status_code == 202, limited.text
                from uuid import UUID

                denied = (await app.runtime.get_task(UUID(limited.json()["task_id"]))).task
                assert (
                    await app.task_worker.execute(
                        task_id=denied.id,
                        dispatch_generation=denied.dispatch_generation,
                        worker_id="prompt-review-cap-fixture",
                    )
                    == "failed:PROMPT_REVIEW_INCOMPLETE"
                )
                blocked = (await app.runtime.get_task(denied.id)).task
                assert blocked.state == "FAILED"
                assert blocked.result_manifest["failure"]["retryable"] is False
                assert blocked.result_manifest["failure"]["side_effect_state"] == "not_sent"
                assert "prompt_review" not in blocked.result_manifest
                assert len(chat_calls) == 1
                started = await client.post(
                    path + "/test",
                    headers=key(),
                    json={
                        "candidate_version_id": draft["id"],
                        "baseline_version_id": base["id"],
                        "task_code": "PT-025",
                        "mode": "provider",
                        "source_run_id": source_run_id,
                        "max_cost_cny": "0.10",
                    },
                )
                assert started.status_code == 202, started.text
                test = (await app.runtime.get_task(UUID(started.json()["task_id"]))).task
                # 历史样本可保留旧版本，但原稿文档必须仍属于原场，且未归档。
                handler = app.task_worker.handlers["prompt.review"]
                assert isinstance(handler, PromptReviewHandler)
                review_spec = ReviewSpec.model_validate(test.input_manifest["semantic_inputs"])
                async with database.session_factory.begin() as db:
                    original = await db.get(DocumentVersion, raw_version_ids[0])
                    assert original
                    doc = await db.get(Document, original.document_id)
                    assert doc
                    doc.state = "archived"
                with pytest.raises(ValueError, match="历史校对原稿证据"):
                    await handler.provider_request(review_spec)
                async with database.session_factory.begin() as db:
                    doc = await db.get(Document, original.document_id)
                    assert doc
                    doc.state = "active"
                assert len(chat_calls) == 1
                assert (
                    await app.task_worker.execute(
                        task_id=test.id,
                        dispatch_generation=test.dispatch_generation,
                        worker_id="prompt-review-fixture",
                    )
                    == "completed:SUCCESS"
                )
                report = (await client.get(path + "/tests")).json()["items"][0]["result"]
                assert report["safe_to_review"], report
                assert report["mode"] == "provider"
                assert Decimal(report["baseline"]["cost_cny"]) == Decimal("0.00060000")
                assert Decimal(report["candidate"]["cost_cny"]) == Decimal("0.00060000")
                assert len(chat_calls) == 3
                release = await client.post(
                    f"/prompt-versions/{draft['id']}/publish",
                    headers={**key(), "If-Match": draft["etag"]},
                    json={
                        "expected_published_version_id": base["id"],
                        "test_task_ids": [str(test.id)],
                        "review_note": "HTTP Mock 人工确认",
                    },
                )
                assert release.status_code == 200, release.text
                assert (
                    str((await stack.prompts.published_snapshot("PT-025")).task.id) == draft["id"]
                )
                runs = (await client.get(path + "/runs")).json()["items"]
                assert any(row["version_id"] == draft["id"] for row in runs)
            async with database.session() as db:
                rows = (await db.execute(line_query(content))).all()
                assert [row.corrected_version_id for row in rows] == old_versions
            return
        assert (
            await app.task_worker.execute(
                task_id=task_id(raw_version_ids[1]),
                dispatch_generation=1,
                worker_id="correction-fixture",
            )
            == "deferred:WAITING_BUDGET"
        )
        async with database.session() as db:
            rows = (
                await db.execute(line_query(content).order_by(TranscriptSegment.sequence_no))
            ).all()
            assert [row.text for row in rows] == ["融资融券", "融资容券"]
            assert rows[0].raw_version_id == raw_version_ids[0]
            assert rows[0].corrected_version_id
            assert (
                await db.scalar(
                    select(DomainEvent.event_id).where(
                        DomainEvent.topic == "transcript.segment.corrected",
                        DomainEvent.payload["content_id"].astext == str(content),
                    )
                )
                is not None
            )
            ledger = await db.scalar(
                select(UsageLedger).where(UsageLedger.provider_request_id == "correction-chat-1")
            )
            assert ledger is not None
            assert ledger.native_amount == Decimal("0.00060000")
        assert len(chat_calls) == 1
        assert len(audio_calls) == 2
    finally:
        if reading:
            await reading.close()
        await correction.close()
        await provider.close()
        await database.dispose()
