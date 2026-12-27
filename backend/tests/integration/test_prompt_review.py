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
from finintel.ai.errors import PromptVariableError
from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.ai.prompt_review import PromptReviewHandler
from finintel.ai.prompts import PromptSeedImporter
from finintel.ai.resources import AIResources
from finintel.db.models import (
    AgentRun,
    AuditLog,
    Document,
    DocumentVersion,
    UsageLedger,
    UsageReservation,
)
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
        # 同一隔离库可以先跑 HTTP Mock。离线评测不得新增、替换或移除已有调用和费用记录。
        runs = select(AgentRun.id, AgentRun.state)
        reservations = select(UsageReservation.id, UsageReservation.state)
        ledger = select(UsageLedger.id, UsageLedger.reservation_id, UsageLedger.budget_amount)
        async with db.session() as session:
            prior_runs = set(await session.execute(runs))
            prior_reservations = set(await session.execute(reservations))
            prior_ledger = set(await session.execute(ledger))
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
            # 已交付的负面评测仍需保存双侧结论，不能凭任务成功放行发布。
            invalid = await client.post(
                path + "/test",
                json={**body, "candidate_output": {"sections": "格式不符"}},
                headers=key(),
            )
            assert invalid.status_code == 202, invalid.text
            negative = (await runtime.get_task(UUID(invalid.json()["task_id"]))).task
            assert (
                await worker.execute(
                    task_id=negative.id,
                    dispatch_generation=negative.dispatch_generation,
                    worker_id="prompt-review-invalid-candidate",
                )
                == "completed:SUCCESS"
            )
            assessed = (await runtime.get_task(negative.id)).task
            evaluation = assessed.result_manifest["prompt_review"]
            assert evaluation["baseline"]["valid"] is True
            assert evaluation["candidate"]["valid"] is False
            assert evaluation["candidate"]["reason"]
            assert evaluation["safe_to_review"] is False
            refused_publish = await client.post(
                publish_path,
                json={**publish, "test_task_ids": [str(negative.id)]},
                headers={**key(), "If-Match": candidate["etag"]},
            )
            assert refused_publish.status_code == 409, refused_publish.text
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
            # 已排队的评测保留快照。丢弃后不能再创建新评测、发布或回滚该版本。
            published = (await client.get(path + "/versions")).json()["items"][0]
            for protected in [published, retired]:
                refused = await client.post(
                    f"/prompt-versions/{protected['id']}/discard",
                    headers={**key(), "If-Match": protected["etag"]},
                    json={"expected_published_version_id": published["id"]},
                )
                assert refused.status_code == 409
            write = {
                "base_version_id": published["id"],
                "body": "待丢弃的合成草稿",
                "model_role": published["model_role"],
                "schema_ref": published["schema_ref"],
                "change_reason": "验证丢弃",
            }
            created_draft = await client.post(path + "/versions", json=write, headers=key())
            draft = created_draft.json()
            body.update(candidate_version_id=draft["id"], baseline_version_id=published["id"])
            queued = await client.post(path + "/test", json=body, headers=key())
            assert queued.status_code == 202
            version_path = f"/prompt-versions/{draft['id']}"
            discard = version_path + "/discard"
            expected = {"expected_published_version_id": published["id"]}
            headers = {**key(), "If-Match": draft["etag"]}
            assert (
                await client.post(discard, headers={**key(), "If-Match": "old"}, json=expected)
            ).status_code == 412
            assert (
                await client.post(
                    discard,
                    headers={**key(), "If-Match": draft["etag"]},
                    json={"expected_published_version_id": base["id"]},
                )
            ).status_code == 412
            results = await asyncio.gather(
                *(client.post(discard, headers=headers, json=expected) for _ in range(2))
            )
            assert [item.status_code for item in results] == [200, 200]
            assert (
                await client.post(discard, headers={**headers, **key()}, json=expected)
            ).status_code == 412
            assert (
                await client.post(
                    discard, headers=headers, json={"expected_published_version_id": base["id"]}
                )
            ).status_code == 409
            visible = (await client.get(path + "/versions?limit=1")).json()
            assert visible["items"][0] == published
            assert visible["total_count"] == len(history) + 1
            assert (await client.get(path)).json()["revision"] == published["revision"]
            archived = (await client.get(path + "/versions?discarded_only=true")).json()
            discarded = archived["items"][0]
            assert discarded["id"] == draft["id"]
            assert discarded["state"] == "discarded"
            assert discarded["body"] == draft["body"]
            assert discarded["etag"] != draft["etag"]
            assert (await client.post(path + "/test", json=body, headers=key())).status_code == 422
            assert (
                await client.post(
                    path + "/preview",
                    headers=key(),
                    json={"version_id": draft["id"], "payload": {}},
                )
            ).status_code == 422
            frozen = (await runtime.get_task(UUID(queued.json()["task_id"]))).task
            assert (
                await worker.execute(
                    task_id=frozen.id,
                    dispatch_generation=frozen.dispatch_generation,
                    worker_id="after-discard",
                )
                == "completed:SUCCESS"
            )
            report = (await client.get(path + "/tests")).json()["items"][0]
            assert report["candidate_version_id"] == draft["id"]
            assert report["result"]["safe_to_review"]
            attempts: list[tuple[str, dict[str, object]]] = [
                ("publish", {"test_task_ids": [str(frozen.id)], "review_note": "评测已完成"}),
                ("rollback", {"reason": "不是历史发布版本"}),
            ]
            for operation, data in attempts:
                response = await client.post(
                    version_path + "/" + operation,
                    headers={**key(), "If-Match": discarded["etag"]},
                    json={**expected, **data},
                )
                assert response.status_code == 409
            with pytest.raises(PromptVariableError):
                await stack.prompts.publish(UUID(draft["id"]))
            with pytest.raises(PromptVariableError):
                await stack.prompts.rollback(
                    code="PT-020", target_revision=draft["revision"], reason="测试"
                )
            assert (await stack.prompts.published_snapshot("PT-020")).task.id == after.task.id
            stale = {**write, "base_version_id": draft["id"]}
            assert (
                await client.post(path + "/versions", json=stale, headers=key())
            ).status_code == 409
            saved = await client.post(path + "/versions", json=write, headers=key())
            assert saved.json()["revision"] == draft["revision"] + 1
            # 分章请求没有 edition，不应被标为概览，也不应进入供应商队列。
            summary = next(item for item in rows if item["key"] == "PT-010")
            summary_path = f"/prompts/{summary['id']}"
            current = (await client.get(summary_path + "/versions")).json()["items"][0]
            new = await client.post(
                summary_path + "/versions",
                headers=key(),
                json={
                    "base_version_id": current["id"],
                    "body": current["body"] + "\n测试校验",
                    "model_role": current["model_role"],
                    "schema_ref": current["schema_ref"],
                    "change_reason": "验证分章回放",
                },
            )
            assert new.status_code in (200, 201), new.text
            output = {
                "title": "经营变化",
                "brief": "讨论成本",
                "brief_anchor_refs": ["s1"],
                "brief_evidence_refs": [],
                "sections": [
                    {
                        "heading": "成本",
                        "text": "讨论生产费用",
                        "kind": "creator_statement",
                        "anchor_refs": ["s1"],
                        "evidence_refs": [],
                    }
                ],
                "limitations": [],
            }
            for phase in ("分章分页", "中间归并"):
                envelope = {
                    "task_code": "PT-010",
                    "mode": "pipeline",
                    "as_of": datetime.now(UTC).isoformat(),
                    "knowledge_cutoff": None,
                    "anchors": [{"ref": "s1", "text": "讨论生产中的成本变化", "location": {}}],
                    "payload": {
                        "content_meta": {"anchor_coverage": "all-v1"}
                        if phase == "分章分页"
                        else {},
                        "timeline": [{"heading": "经营", "anchor_refs": ["s1"]}],
                        "coverage": {},
                        "intelligence": [],
                    },
                }
                created = await client.post(
                    summary_path + "/test",
                    headers=key(),
                    json={
                        **body,
                        "task_code": "PT-010",
                        "candidate_version_id": new.json()["id"],
                        "baseline_version_id": current["id"],
                        "envelope": envelope,
                        "baseline_output": output,
                        "candidate_output": output,
                    },
                )
                assert created.status_code == 202, created.text
                task = (await runtime.get_task(UUID(created.json()["task_id"]))).task
                status = await worker.execute(
                    task_id=task.id,
                    dispatch_generation=task.dispatch_generation,
                    worker_id="offline-summary",
                )
                entry = (await client.get(summary_path + "/tests")).json()["items"][0]
                assert entry["summary_phase"] == phase
                assert status == "completed:SUCCESS", entry
            # 只丢弃本用例的 PT-010 草稿，后续整场流程仍应能基于已发布版本建稿。
            published_summary = await stack.prompts.published_snapshot("PT-010")
            discarded = await client.post(
                f"/prompt-versions/{new.json()['id']}/discard",
                headers={**key(), "If-Match": new.json()["etag"]},
                json={"expected_published_version_id": str(published_summary.task.id)},
            )
            assert discarded.status_code == 200, discarded.text
            restored = (await client.get(summary_path + "/versions?limit=1")).json()["items"]
            assert restored[0]["id"] == current["id"]
            assert (await stack.prompts.published_snapshot("PT-010")).task.id == (
                published_summary.task.id
            )
            async with db.session() as session:
                assert (
                    await session.scalar(
                        select(func.count())
                        .select_from(AuditLog)
                        .where(
                            AuditLog.operation == "prompt.draft_discarded",
                            AuditLog.object_id == UUID(draft["id"]),
                        )
                    )
                    == 1
                )
                assert set(await session.execute(runs)) == prior_runs
                assert set(await session.execute(reservations)) == prior_reservations
                assert set(await session.execute(ledger)) == prior_ledger
    finally:
        await db.dispose()
