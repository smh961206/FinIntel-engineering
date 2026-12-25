"""PT-026、版本读取及独立费用作用域；Fake 与本地 HTTP Mock。"""

import asyncio
import hashlib
import json
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import APIRouter, FastAPI
from live_fixture import chat_tariff, create_live
from pydantic import SecretStr
from sqlalchemy import select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS
from finintel.ai.deepseek_asr import DeepSeekASRProvider
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.config.models import ReadingLayoutPilot
from finintel.db.models import (
    AgentRun,
    Document,
    DocumentVersion,
    LiveSession,
    SourceAnchor,
    TaskAttempt,
    TranscriptSegment,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.entrypoints.worker import build_application_worker
from finintel.live_documents import mount_documents
from finintel.runtime.api import install_runtime_exception_handlers
from finintel.runtime.config import load_runtime_config
from finintel.transcription.reading_layout import BoundarySelection, document_id
from finintel.transcription.reading_layout_jobs import enqueue_reading_layout

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M004_APP_ASYNC_DSN"), reason="需要临时 PG17"),
]
ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("real", [False, True])
def test_reading_layout_publication_and_stale_version(real: bool) -> None:
    asyncio.run(_pipeline(real))


def test_reading_prompt_review() -> None:
    asyncio.run(_pipeline(True, review=True))


async def _pipeline(real: bool, review: bool = False) -> None:
    db = Database(DatabaseSettings(dsn=os.environ["M004_APP_ASYNC_DSN"]))
    asr = None
    chat = None
    try:
        _, content, session_id = await create_live(db)
        async with db.session() as session, session.begin():
            source_ids = []
            for seq, body in enumerate(("这个观点还没有", "说完。另一个观点是黄金。")):
                doc = Document(id=uuid4(), kind="raw_asr", content_id=content)
                session.add(doc)
                await session.flush()
                ver = DocumentVersion(
                    id=uuid4(),
                    document_id=doc.id,
                    revision=1,
                    origin="source",
                    body=body,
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
                    start_ms=seq * 30000,
                    end_ms=(seq + 1) * 30000,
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
        output = BoundarySelection(
            sentence_end_refs=["s1:3", "s1:12"], paragraph_end_refs=["s1:12"]
        )
        pilot = None
        calls = []
        if real:
            pilot = ReadingLayoutPilot(
                session_id=session_id,
                limit_cny="1",
                max_calls=4 if review else 2,
                price_version="correction-fixture",
                input_per_million="2",
                output_per_million="8",
            )

            def reply(request: httpx.Request) -> httpx.Response:
                calls.append(request.url.path)
                return httpx.Response(
                    200,
                    json={
                        "id": f"reading-fixture-{len(calls)}",
                        "model": "deepseek-flash",
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "decision": "final",
                                            "output": output.model_dump(mode="json"),
                                        }
                                    )
                                },
                                "finish_reason": "stop",
                            }
                        ],
                        "usage": {"prompt_tokens": 200, "completion_tokens": 50},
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
        assert (
            await worker.task_worker.execute(
                task_id=task.task.id,
                dispatch_generation=task.task.dispatch_generation,
                worker_id="reading-layout-test",
            )
            == "completed:SUCCESS"
        )
        if review:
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
                from uuid import UUID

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
        app = FastAPI()
        router = APIRouter()
        mount_documents(router, db)
        app.include_router(router)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            url = f"/contents/{content}/transcript"
            response = await client.get(url)
            assert response.status_code == 200
            first, second = response.json()["items"]
            assert first["reading_breaks"]["sentence_ends"] == []
            assert second["reading_breaks"]["sentence_ends"] == [3, 12]
            assert second["reading_breaks"]["simulated"] is not real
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
