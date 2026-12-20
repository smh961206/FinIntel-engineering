"""正式提示词发布接口和独立评测任务的 PG17 回归。"""

import asyncio
import hashlib
import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select

from finintel.ai.bootstrap import FAKE_BUDGET_LIMITS, build_fake_ai_stack
from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.ai.prompt_review import PromptReviewHandler
from finintel.ai.prompts import PromptSeedImporter
from finintel.ai.resources import AIResources
from finintel.db.models import AgentRun, Document, DocumentVersion, UsageLedger
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.api import install_runtime_exception_handlers
from finintel.runtime.config import load_runtime_config
from finintel.runtime.service import TaskRuntime
from finintel.runtime.worker import TaskWorker

ROOT = Path(__file__).resolve().parents[3]
pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M301_PROMPT_TEST_DSN"), reason="需要临时 PG17"),
]


def test_review_publish_rollback_and_frozen_snapshots() -> None:
    asyncio.run(scenario())


async def scenario() -> None:
    db = Database(DatabaseSettings(os.environ["M301_PROMPT_TEST_DSN"]))
    try:
        resources = AIResources(ROOT)
        await PromptSeedImporter(db, resources).import_all(publish=True)
        stack = await build_fake_ai_stack(db, repo_root=ROOT, budget_limits=FAKE_BUDGET_LIMITS)
        config = load_runtime_config(ROOT)
        runtime = TaskRuntime(db, config=config, limits=config.queues.limits)
        handler = PromptReviewHandler(stack.runtime, ROOT / "config/ai/correction-glossary.yaml")
        worker = TaskWorker(
            runtime,
            limits=runtime.limits,
            handlers={"prompt.review": handler},
            heartbeat_seconds=0.2,
        )
        app = FastAPI()
        install_runtime_exception_handlers(app)

        async def auth() -> None:
            pass

        app.include_router(
            build_prompt_admin_router(
                db,
                ROOT,
                lambda b: hashlib.sha256(b).hexdigest(),
                task_runtime=runtime,
                require_session=auth,
                require_csrf=auth,
            )
        )
        sample = DocumentVersion(
            id=uuid4(),
            document_id=uuid4(),
            revision=1,
            origin="human",
            body="历史合成样本",
            schema_version="1",
            input_hash="fixture",
        )
        async with db.session_factory.begin() as session:
            session.add(Document(id=sample.document_id, kind="note"))
            await session.flush()
            session.add(sample)
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:

            def key() -> dict[str, str]:
                return {"Idempotency-Key": str(uuid4())}

            rows = (await client.get("/prompts", params={"limit": 100})).json()["items"]
            template = next(item for item in rows if item["key"] == "PT-020")
            path = f"/prompts/{template['id']}"
            base = (await client.get(path + "/versions")).json()["items"][0]
            original = await stack.prompts.published_snapshot("PT-020")
            candidate = (
                await client.post(
                    path + "/versions",
                    headers=key(),
                    json={
                        "base_version_id": base["id"],
                        "body": base["body"] + "\n新提示词测试",
                        "model_role": base["model_role"],
                        "schema_ref": base["schema_ref"],
                        "change_reason": "验证发布",
                    },
                )
            ).json()
            publish_path = f"/prompt-versions/{candidate['id']}/publish"
            publish = {
                "expected_published_version_id": base["id"],
                "test_task_ids": [str(uuid4())],
                "review_note": "人工确认",
            }
            assert (
                await client.post(
                    publish_path, json=publish, headers={**key(), "If-Match": candidate["etag"]}
                )
            ).status_code == 409
            body = {
                "candidate_version_id": candidate["id"],
                "baseline_version_id": base["id"],
                "task_code": "PT-020",
                "mode": "replay",
                "sample_version_ids": [str(sample.id)],
                "model_label": "离线合成同模型样本",
                "envelope": {
                    "task_code": "PT-020",
                    "mode": "knowledge",
                    "as_of": datetime.now(UTC).isoformat(),
                    "knowledge_cutoff": None,
                    "payload": {"question": "合成样本问题", "retrieval_results": []},
                },
                "baseline_output": {"sections": [], "limitations": [], "followups": []},
                "candidate_output": {"sections": [], "limitations": [], "followups": []},
            }
            request_key = key()
            created = await client.post(path + "/test", json=body, headers=request_key)
            assert created.status_code == 202, created.text
            assert (await client.post(path + "/test", json=body, headers=request_key)).json()[
                "task_id"
            ] == created.json()["task_id"]
            id = created.json()["task_id"]
            from uuid import UUID

            task = (await runtime.get_task(UUID(id))).task
            assert (
                await worker.execute(
                    task_id=task.id,
                    dispatch_generation=task.dispatch_generation,
                    worker_id="prompt-review-fixture",
                )
                == "completed:SUCCESS"
            )
            report = (await client.get(path + "/tests")).json()["items"][0]
            assert report["result"]["safe_to_review"]
            assert report["result"]["mode"] == "replay"
            assert report["result"]["candidate"]["cost_cny"] is None
            assert (await stack.prompts.published_snapshot("PT-020")).task.id == original.task.id
            publish["test_task_ids"] = [id]
            headers = {**key(), "If-Match": candidate["etag"]}
            released = await client.post(publish_path, json=publish, headers=headers)
            assert released.status_code == 200, released.text
            assert (
                await client.post(publish_path, json=publish, headers=headers)
            ).status_code == 200
            assert (await stack.prompts.published_snapshot("PT-020")).task.body == candidate["body"]
            history = (await client.get(path + "/versions")).json()["items"]
            retired = next(row for row in history if row["id"] == base["id"])
            assert retired["state"] == "retired"
            restored = await client.post(
                f"/prompt-versions/{retired['id']}/rollback",
                headers={**key(), "If-Match": retired["etag"]},
                json={"expected_published_version_id": candidate["id"], "reason": "恢复历史"},
            )
            assert restored.status_code == 200, restored.text
            after = await stack.prompts.published_snapshot("PT-020")
            assert after.task.body == original.task.body
            assert after.task.id != original.task.id
            async with db.session() as session:
                assert await session.scalar(select(func.count()).select_from(AgentRun)) == 0
                assert await session.scalar(select(func.count()).select_from(UsageLedger)) == 0
    finally:
        await db.dispose()
