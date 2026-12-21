"""真实路由的 HTTP Mock、临时 PG17 校对自动发布及预算门禁。"""

import asyncio
import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import create_live
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from test_asr_persistence import fixture

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS, AIStack
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.ai.resources import canonical_sha256
from finintel.collection.creator_api import build_creator_router
from finintel.config.models import ASRNextLive, CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    AuditLog,
    Content,
    DomainEvent,
    GlossaryVersion,
    LiveSession,
    PlatformAccount,
    RecordingRun,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
    UsageReservation,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_documents import line_query
from finintel.live_maintenance import Page, live_maintenance
from finintel.live_media import seal_audio
from finintel.live_policy import (
    OFF,
    Admission,
    LiveAISettings,
    authorized_session,
    check_creator_budget,
    eligible_page,
    lock_policy,
    read_policies,
    save_policy,
)
from finintel.runtime.api import install_runtime_exception_handlers
from finintel.runtime.config import load_runtime_config
from finintel.runtime.worker import RuntimeWorkerApp
from finintel.transcription import AudioSegment
from finintel.transcription.candidates import load_seed
from finintel.transcription.persistence import enqueue_asr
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


def test_creator_inheritance() -> None:
    asyncio.run(_inheritance())


async def _inheritance() -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    enabled = LiveAISettings(
        asr=True, correction=False, reading=True, session_cny="1", day_cny="3", month_cny="4"
    )

    async def publish(settings: LiveAISettings) -> None:
        async with database.session_factory.begin() as db:
            await lock_policy(db, None)
            await save_policy(db, None, await read_policies(db), settings)

    await publish(enabled)
    try:
        creator, content, session = await create_live(database)
        other, other_content, other_session = await create_live(database)
        async with database.session_factory.begin() as db:
            assert await authorized_session(db, content, "asr") == session
            assert await authorized_session(db, content, "correction") is None
            assert await authorized_session(db, other_content, "asr") == other_session
            await _set_custom(db, creator, OFF)
            await _set_custom(db, other, enabled)
        await publish(enabled.model_copy(update={"correction": True, "day_cny": "9"}))
        async with database.session_factory.begin() as db:
            assert await authorized_session(db, content, "asr") is None
            assert await authorized_session(db, other_content, "asr") == other_session
            assert await authorized_session(db, other_content, "correction") is None
            await _set_custom(db, creator, None)
            await _set_custom(db, other, None)
            # 一个博主停用后恢复继承，不追溯。另一个连续开启，原场次可继续。
            assert await authorized_session(db, content, "asr") is None
            assert await authorized_session(db, other_content, "asr") == other_session
            assert await authorized_session(db, other_content, "correction") is None
            decision = await check_creator_budget(
                db, other_content, "live_segment.asr", Decimal("0.1"), uuid4(), uuid4()
            )
            assert isinstance(decision, Admission)
            assert decision.source == "global"
            assert decision.settings.day_cny == "9"
        await publish(OFF)
        await publish(enabled)
        async with database.session() as db:
            assert await authorized_session(db, other_content, "asr") is None
            assert other_session not in (await eligible_page(db, "asr", None))[0]
    finally:
        await publish(OFF)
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
        before = await client.get(global_path)
        assert before.json()["settings"] == OFF.model_dump()
        initial = await client.get(path)
        headers = {"If-Match": initial.headers["etag"]}
        assert initial.json()["custom"] is None
        enabled = LiveAISettings(
            asr=True,
            reading=True,
            correction=True,
            session_cny="0.00000001",
            day_cny="3",
            month_cny="4",
        )
        global_headers = {"If-Match": before.headers["etag"]}
        first = await client.put(global_path, headers=global_headers, json=enabled.model_dump())
        assert first.status_code == 200, first.text
        assert (
            await client.put(global_path, headers=global_headers, json=OFF.model_dump())
        ).status_code == 412
        assert (await client.get(path)).json()["global_policy"] == first.json()
        body = {"custom": enabled.model_dump(), "global_revision": before.json()["revision"]}
        assert (await client.put(path, headers=headers, json=body)).status_code == 412
        body["global_revision"] = first.json()["revision"]
        saved = await client.put(path, headers=headers, json=body)
        assert saved.status_code == 200, saved.text
        assert saved.json()["revision"] == 1
        assert (await client.put(path, headers=headers, json=body)).status_code == 412
        # 全局停用不影响独立博主。旧版账号入口不再接受开关。
        disabled = await client.put(
            global_path, headers={"If-Match": first.headers["etag"]}, json=OFF.model_dump()
        )
        assert disabled.status_code == 200
        stale_restore = await client.put(
            path,
            headers={"If-Match": saved.headers["etag"]},
            json={"global_revision": first.json()["revision"], "custom": None},
        )
        assert stale_restore.status_code == 412
        assert (await client.get(path)).json()["custom"] == enabled.model_dump()
        assert (
            await client.patch(
                f"/accounts/{account_id}",
                headers={"If-Match": '"account-revision-0"'},
                json={"live_ai": {**enabled.model_dump(), "revision": 0}},
            )
        ).status_code == 422
        listing = (await client.get(f"/creators/{creator}/accounts")).json()["items"]
        assert len(listing) == 2
        assert all("live_ai" not in account for account in listing)
    async with database.session_factory.begin() as db:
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


async def _set_custom(db: AsyncSession, creator_id: UUID, value: LiveAISettings | None) -> None:
    await lock_policy(db, creator_id)
    await save_policy(db, creator_id, await read_policies(db, creator_id), value)


async def _scenario(
    root: Path, review: bool = False, automatic: bool = False, account_mode: bool = False
) -> None:
    armed = datetime.now(UTC)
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
                armed_after=armed,
                limit_cny=Decimal("2"),
            )
    pilot = CorrectionPilot(
        session_id="account" if account_mode else ("next_live" if automatic else session),
        limit_cny="1" if automatic else ("0.2" if review else "0.04"),
        max_calls=7 if automatic else (5 if review else 2),
        price_version="correction-fixture",
        input_per_million="2",
        output_per_million="8",
        auto_apply=True,
    )
    audio_calls = []
    chat_calls = []

    def asr(_: httpx.Request) -> httpx.Response:
        audio_calls.append(1)
        return httpx.Response(
            200,
            json={
                "request_id": f"correction-asr-{len(audio_calls)}",
                "text": "融资容券",
                "duration_ms": 1,
            },
        )

    def chat(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        data = json.loads(body["messages"][-1]["content"].split("\n", 1)[1])
        if "boundary_refs" in data["payload"]:
            refs = data["payload"]["boundary_refs"]
            assert all(part["text"] == "融资融券" for part in data["payload"]["segments"])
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
        SecretStr("fixture"), pilot, transport=httpx.MockTransport(chat)
    )
    reading = (
        DeepSeekCorrectionProvider(
            SecretStr("fixture"),
            ReadingLayoutPilot.model_validate(pilot.model_dump(exclude={"auto_apply"})),
            transport=httpx.MockTransport(chat),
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
            if account_mode and sequence == 0:
                assert (
                    await app.task_worker.execute(
                        task_id=queued.id,
                        dispatch_generation=queued.dispatch_generation,
                        worker_id="low-budget",
                    )
                    == "deferred:WAITING_BUDGET"
                )
                assert not audio_calls

                async with database.session_factory.begin() as db:
                    waiting = await db.get(Task, queued.id)
                    assert waiting
                    assert waiting.control_reason == "creator_session_limit"
                    await _set_custom(
                        db,
                        creator,
                        LiveAISettings(
                            asr=True,
                            correction=True,
                            reading=True,
                            session_cny="2",
                            day_cny="3",
                            month_cny="4",
                        ),
                    )
                    waiting.available_at = datetime.now(UTC)
                await app.runtime.release_waiting_tasks()
                queued = (await app.runtime.get_task(queued.id)).task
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

            async def collect(name: str, scan: Page, *, interval: float) -> None:
                stages[name] = scan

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
                        await stages["real-correction"](None)
                        work = await stage_tasks("live_segment.correct")
                        assert len(work) == 7
                        await stages["reading-layout"](None)
                        if cycle == 0:
                            await execute(work[0])
                            assert not await stage_tasks("transcript.reading_layout")
                            continue
                        if cycle == 1:
                            assert not await stage_tasks("transcript.reading_layout")
                            for task in work:
                                if task.state != "SUCCESS":
                                    await execute(task)
                            await stages["reading-layout"](None)
                            (current,) = await stage_tasks("transcript.reading_layout")
                            await execute(current)
                            async with database.session_factory.begin() as db:
                                live = await db.get(LiveSession, session)
                                assert live
                                live.state = "CLOSED"
                                live.platform_state = "OFFLINE"
                                live.ended_at = datetime.now(UTC)
                            await stages["reading-layout"](None)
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
                        await stages["reading-layout"](None)
                        published = await stage_tasks("transcript.reading_layout")
                        assert len(published) == 2
                        assert all(task.state == "SUCCESS" for task in published)
            assert chat_calls == ["s01"] * 7 + ["reading", "reading"]
            assert len(audio_calls) == 7
            if account_mode:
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
                    assert snapshot.source == "creator"
                    assert snapshot.revision == 2

                    async def reason(spend: str) -> str | Admission:
                        return await check_creator_budget(
                            db,
                            content,
                            "live_segment.asr",
                            Decimal(spend),
                            entry.day_budget_id,
                            entry.month_budget_id,
                        )

                    assert await reason("2") == "creator_session_limit"
                    assert isinstance(await reason("0.01"), Admission)
                    live = await db.get(LiveSession, session)
                    assert live

                    account = await db.scalar(
                        select(PlatformAccount).where(
                            PlatformAccount.creator_id == creator,
                            PlatformAccount.platform == "douyin",
                        )
                    )
                    assert account
                    updated = LiveAISettings(
                        asr=True,
                        correction=True,
                        reading=True,
                        session_cny="8",
                        day_cny="3",
                        month_cny="4",
                    )
                    await _set_custom(db, creator, updated)
                    assert await reason("3") == "creator_day_limit"
                    # 同博主另一平台继承开关与当日累计，但有独立单场额度。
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
                    assert (
                        await check_creator_budget(
                            db,
                            second_content,
                            "live_segment.correct",
                            Decimal(3),
                            entry.day_budget_id,
                            entry.month_budget_id,
                        )
                        == "creator_day_limit"
                    )
                    assert await check_creator_budget(
                        db,
                        second_content,
                        "live_segment.correct",
                        Decimal(3),
                        uuid4(),
                        entry.month_budget_id,
                    ) == Admission(
                        creator_id=creator,
                        creator_revision=3,
                        source="creator",
                        revision=3,
                        settings=updated,
                    )
                    await _set_custom(db, creator, updated.model_copy(update={"day_cny": "8"}))
                    assert await reason("4") == "creator_month_limit"
                    assert (
                        await check_creator_budget(
                            db,
                            second_content,
                            "live_segment.asr",
                            Decimal(4),
                            uuid4(),
                            entry.month_budget_id,
                        )
                        == "creator_month_limit"
                    )
                    await _set_custom(db, creator, updated.model_copy(update={"correction": False}))
                    assert await authorized_session(db, content, "correction") is None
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
                    await _set_custom(db, creator, None)
                    assert await authorized_session(db, content, "asr") is None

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
                    == "completed:PARTIAL_SUCCESS"
                )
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
