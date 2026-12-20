"""真实路由的 HTTP Mock、临时 PG17 校对自动发布及预算门禁。"""

import asyncio
import hashlib
import json
import os
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from live_fixture import create_live
from pydantic import SecretStr
from sqlalchemy import select
from test_asr_persistence import fixture

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.ai.resources import canonical_sha256
from finintel.config.models import CorrectionPilot
from finintel.db.models import (
    AgentRun,
    DomainEvent,
    GlossaryVersion,
    LiveSession,
    RecordingRun,
    Task,
    TaskAttempt,
    TranscriptSegment,
    UsageLedger,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_documents import line_query
from finintel.live_media import seal_audio
from finintel.runtime.api import install_runtime_exception_handlers
from finintel.runtime.config import load_runtime_config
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


async def _scenario(root: Path, review: bool = False) -> None:
    database = Database(DatabaseSettings(os.environ["M004_APP_ASYNC_DSN"]))
    creator, content, session = await create_live(database)
    pilot = CorrectionPilot(
        session_id=session,
        limit_cny="0.2" if review else "0.04",
        max_calls=5 if review else 2,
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
                    worker_id="correction-fixture",
                )
                == "completed:SUCCESS"
            )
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
        await correction.close()
        await provider.close()
        await database.dispose()
