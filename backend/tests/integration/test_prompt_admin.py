"""提示词管理接口使用临时 PG17 验证草稿、幂等与编译隔离。"""

import asyncio
import hashlib
import os
from pathlib import Path
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException
from sqlalchemy import delete

from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.ai.prompts import PromptSeedImporter, PromptVersionService
from finintel.ai.resources import AIResources
from finintel.db.models import (
    AgentPromptVersion,
    AgentRun,
    Content,
    Creator,
    PromptVersion,
    ProviderConfig,
    Task,
    TaskAttempt,
    TaskDispatchGeneration,
)
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.api import install_runtime_exception_handlers
from finintel.runtime.models import PromptUsage
from finintel.runtime.task_filters import TaskFilters, scope_counts

ROOT = Path(__file__).resolve().parents[3]

pytestmark = [
    pytest.mark.integration,
    pytest.mark.skipif(not os.getenv("M301_PROMPT_TEST_DSN"), reason="需要临时 PG17"),
]


def test_existing_prompts_are_managed_without_changing_published_versions() -> None:
    asyncio.run(scenario())


async def scenario() -> None:
    database = Database(DatabaseSettings(os.environ["M301_PROMPT_TEST_DSN"]))
    resources = AIResources(ROOT)
    app = FastAPI()
    install_runtime_exception_handlers(app)

    async def session(x_test_session: str | None = Header(default=None)) -> None:
        if x_test_session != "ok":
            raise HTTPException(401, "需要登录")

    async def csrf(x_csrf_token: str | None = Header(default=None)) -> None:
        if x_csrf_token != "ok":
            raise HTTPException(403, "缺少 CSRF")

    app.include_router(
        build_prompt_admin_router(
            database,
            ROOT,
            lambda data: hashlib.sha256(data).hexdigest(),
            require_session=session,
            require_csrf=csrf,
        )
    )
    try:
        await PromptSeedImporter(database, resources).import_all(publish=True)
        service = PromptVersionService(database, resources)
        initial = await service.published_snapshot("PT-025")
        summary = await service.published_snapshot("PT-010")
        assert summary.task.variables["business_rules_source"] == "prompt"
        # 旧模板和候选只用于验证迁入。后续分析仍需原发布内容及其编辑基线。
        async with database.session() as db:
            row = await db.get(PromptVersion, summary.task.id)
            assert row is not None
            row.variables = {
                key: value for key, value in row.variables.items() if key != "business_rules_source"
            }
            await db.flush()
            assert "business_rules_source" not in row.variables
            upgraded = await service.create_review_draft(
                db,
                code="PT-010",
                base_version_id=row.id,
                body=resources.path("prompts/tasks/pt-010.md").read_text(encoding="utf-8"),
                reason="验证旧版完整迁入模板归属",
            )
            assert upgraded.variables["business_rules_source"] == "prompt"
            candidate_id = upgraded.id
            await db.rollback()
        async with database.session() as db:
            restored = await db.get(PromptVersion, summary.task.id)
            assert restored is not None
            assert restored.variables == summary.task.variables
            assert await db.get(PromptVersion, candidate_id) is None
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            assert (await client.get("/prompts")).status_code == 401
            client.headers.update({"X-Test-Session": "ok"})
            page = (await client.get("/prompts", params={"limit": 100})).json()
            assert len(page["items"]) == 28
            by_code = {row["key"]: row for row in page["items"]}
            assert by_code["PT-025"]["integration"] == "pilot"
            assert by_code["PT-026"]["integration"] == "pilot"
            assert by_code["PT-027"]["integration"] == "pilot"
            assert by_code["PT-027"]["name"] == "阶段报告"
            for code in ("PT-003", "PT-010"):
                assert by_code[code]["integration"] == "pilot"
            assert by_code["PT-022"]["integration"] == "planned"
            assert by_code["G-001"]["integration"] == "shared"
            for code, status in (("PT-010", 200), ("PT-003", 422)):
                history = await client.get(
                    f"/prompts/{by_code[code]['id']}/summary-history",
                    params={"content_id": by_code[code]["id"]},
                )
                assert history.status_code == status
                if status == 200:
                    assert history.json() == {"items": []}
            template = by_code["PT-025"]
            path = f"/prompts/{template['id']}"
            versions = (await client.get(path + "/versions")).json()
            base = versions["items"][0]
            assert base["state"] == "published"
            assert base["output_schema"]
            assert base["required_payload_keys"]
            body = {
                "base_version_id": base["id"],
                "body": base["body"] + "\n\n测试审阅草稿",
                "model_role": base["model_role"],
                "schema_ref": base["schema_ref"],
                "change_reason": "临时测试",
            }
            key = str(uuid4())
            headers = {"Idempotency-Key": key}
            assert (
                await client.post(path + "/versions", json=body, headers=headers)
            ).status_code == 403
            assert (
                await client.post(
                    f"/prompt-versions/{base['id']}/discard",
                    json={"expected_published_version_id": base["id"]},
                    headers={**headers, "If-Match": base["etag"]},
                )
            ).status_code == 403
            client.headers.update({"X-CSRF-Token": "ok"})
            unsafe = {**body, "body": "{{ dangerous() }}"}
            assert (
                await client.post(path + "/versions", json=unsafe, headers=headers)
            ).status_code == 422
            result = await client.post(path + "/versions", json=body, headers=headers)
            assert result.status_code == 200, result.text
            draft = result.json()
            assert draft["state"] == "draft"
            first = (await client.get(path + "/versions", params={"limit": 1})).json()
            second = (
                await client.get(
                    path + "/versions", params={"limit": 1, "cursor": first["next_cursor"]}
                )
            ).json()
            assert first["total_count"] == second["total_count"] == versions["total_count"] + 1
            assert second["items"][0]["id"] == base["id"]
            assert draft["revision"] == base["revision"] + 1
            assert draft["output_schema"] == base["output_schema"]
            assert draft["change_reason"] == "临时测试"
            assert (
                await client.post(path + "/versions", json=body, headers=headers)
            ).json() == draft
            assert (
                await client.post(
                    path + "/versions", json=body, headers={"Idempotency-Key": str(uuid4())}
                )
            ).status_code == 409
            assert (
                await client.post(
                    path + "/versions", json={**body, "body": "other"}, headers=headers
                )
            ).status_code == 409
            preview_path = path + "/preview"
            client.headers.update({"Idempotency-Key": str(uuid4())})
            assert (
                await client.post(preview_path, json={"version_id": draft["id"], "payload": {}})
            ).status_code == 422
            preview = await client.post(
                preview_path,
                json={
                    "version_id": draft["id"],
                    "payload": {"segments": [], "context": {"input": "独立样本"}},
                },
            )
            assert preview.status_code == 200, preview.text
            assert "测试审阅草稿" in preview.json()["system_message"]
            assert "独立样本" in preview.json()["data_message"]
            assert "独立样本" not in preview.json()["system_message"]
            assert (await client.get(path)).json()["published_version_id"] == base["id"]
            assert (await service.published_snapshot("PT-025")).task.id == initial.task.id
            assert (await client.get(path + "/versions")).json()["items"][0]["id"] == draft["id"]
            assert (await client.get(f"/prompt-versions/{draft['id']}")).json() == draft
            # A competing save from the same baseline may append exactly one revision.
            competing = {**body, "base_version_id": draft["id"]}
            first, second = await asyncio.gather(
                *(
                    client.post(
                        path + "/versions",
                        json={**competing, "body": text},
                        headers={"Idempotency-Key": str(uuid4())},
                    )
                    for text in ("并发甲", "并发乙")
                )
            )
            assert sorted([first.status_code, second.status_code]) == [200, 409]
            legacy_draft = await service.save_draft(
                code="PT-025", body="旧接口草稿", change_reason="兼容旧调用"
            )
            assert legacy_draft.id != draft["id"]
            assert (await client.get(f"/prompt-versions/{draft['id']}")).json() == draft
            assert (await service.published_snapshot("PT-025")).task.id == initial.task.id

    finally:
        await database.dispose()


def test_prompt_runs_include_linked_task_fields() -> None:
    asyncio.run(run_fields_scenario())


async def run_fields_scenario() -> None:
    database = Database(DatabaseSettings(os.environ["M301_PROMPT_TEST_DSN"]))
    resources = AIResources(ROOT)
    app = FastAPI()
    install_runtime_exception_handlers(app)

    async def session(x_test_session: str | None = Header(default=None)) -> None:
        if x_test_session != "ok":
            raise HTTPException(401, "需要登录")

    async def csrf(x_csrf_token: str | None = Header(default=None)) -> None:
        if x_csrf_token != "ok":
            raise HTTPException(403, "缺少 CSRF")

    app.include_router(
        build_prompt_admin_router(
            database,
            ROOT,
            lambda data: hashlib.sha256(data).hexdigest(),
            require_session=session,
            require_csrf=csrf,
        )
    )
    creator_id, content_id, task_id, attempt_id, linked_run, loose_run = (uuid4() for _ in range(6))
    try:
        await PromptSeedImporter(database, resources).import_all(publish=True)
        snapshot = await PromptVersionService(database, resources).published_snapshot("PT-025")
        version = snapshot.task
        async with database.session() as db, db.begin():
            db.add(Creator(id=creator_id, name="离线测试"))
            await db.flush()
            db.add(
                Content(
                    id=content_id,
                    creator_id=creator_id,
                    kind="live",
                    title="合成流",
                    state="active",
                )
            )
            db.add(
                Task(
                    id=task_id,
                    kind="live_segment.correct",
                    content_id=content_id,
                    state="SUCCESS",
                    idempotency_key=str(task_id),
                )
            )
            await db.flush()
            db.add(
                TaskAttempt(
                    id=attempt_id,
                    task_id=task_id,
                    dispatch_generation=0,
                    attempt_no=1,
                    fence=1,
                    state="SUCCEEDED",
                )
            )
            await db.flush()
            db.add_all(
                [
                    AgentRun(
                        id=linked_run,
                        task_attempt_id=attempt_id,
                        agent_kind="PT-025",
                        model_snapshot={"provider": "deepseek", "model_id": "deepseek-flash"},
                        compiled_prompt="已关联任务",
                        input_manifest={},
                        state="VALIDATED",
                    ),
                    AgentRun(
                        id=loose_run,
                        agent_kind="PT-025",
                        model_snapshot={"provider": "deepseek", "model_id": "deepseek-flash"},
                        compiled_prompt="未关联任务",
                        input_manifest={},
                        state="FAILED",
                    ),
                ]
            )
            await db.flush()
            db.add_all(
                [
                    AgentPromptVersion(
                        agent_run_id=linked_run, prompt_version_id=version.id, position=0
                    ),
                    AgentPromptVersion(
                        agent_run_id=loose_run, prompt_version_id=version.id, position=0
                    ),
                ]
            )
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as client:
            client.headers.update({"X-Test-Session": "ok"})
            page = (await client.get("/prompts", params={"limit": 100})).json()
            template = next(row for row in page["items"] if row["key"] == "PT-025")
            items = (await client.get(f"/prompts/{template['id']}/runs")).json()["items"]
            by_id = {row["id"]: row for row in items}
            linked = by_id[str(linked_run)]
            loose = by_id[str(loose_run)]
            assert linked["task_id"] == str(task_id)
            assert linked["task_kind"] == "live_segment.correct"
            assert linked["content_title"] == "合成流"
            assert linked["creator_name"] == "离线测试"
            assert loose["task_id"] is None
            assert loose["task_kind"] is None
            assert loose["content_title"] is None
            assert loose["creator_name"] is None
    finally:
        async with database.session() as db, db.begin():
            await db.execute(
                delete(AgentPromptVersion).where(
                    AgentPromptVersion.agent_run_id.in_((linked_run, loose_run))
                )
            )
            await db.execute(delete(AgentRun).where(AgentRun.id.in_((linked_run, loose_run))))
            await db.execute(delete(TaskAttempt).where(TaskAttempt.id == attempt_id))
            await db.execute(
                delete(TaskDispatchGeneration).where(TaskDispatchGeneration.task_id == task_id)
            )
            await db.execute(delete(Task).where(Task.id == task_id))
            await db.execute(delete(Content).where(Content.id == content_id))
            await db.execute(delete(Creator).where(Creator.id == creator_id))
        await database.dispose()


def test_usage_filters_distinguish_business_runs_and_frozen_reviews() -> None:
    asyncio.run(usage_scenario())


async def usage_scenario() -> None:
    database = Database(DatabaseSettings(os.environ["M301_PROMPT_TEST_DSN"]))
    resources = AIResources(ROOT)
    try:
        await PromptSeedImporter(database, resources).import_all(publish=True)
        snapshot = await PromptVersionService(database, resources).published_snapshot("PT-025")
        version = snapshot.task.id
        async with database.session() as db:
            # 所有合成任务和运行只在当前事务内可见，退出会话即回滚。
            provider = ProviderConfig(provider="deepseek", capability="chat", model_id=str(uuid4()))
            fake = ProviderConfig(provider="fake", capability="chat", model_id=str(uuid4()))
            db.add_all([provider, fake])
            await db.flush()

            async def make(kind: str, side: str = "") -> Task:
                inputs = {side: [str(version)]} if side else {}
                task = Task(
                    kind=kind,
                    state="QUEUED",
                    idempotency_key=str(uuid4()),
                    input_manifest={"semantic_inputs": inputs},
                )
                db.add(task)
                await db.flush()
                return task

            async def attach(task: Task, config: ProviderConfig, simulated: bool = False) -> None:
                attempt = TaskAttempt(
                    task_id=task.id,
                    dispatch_generation=0,
                    attempt_no=1,
                    fence=1,
                    state="SUCCEEDED",
                )
                db.add(attempt)
                await db.flush()
                for _ in range(2):
                    run = AgentRun(
                        task_attempt_id=attempt.id,
                        provider_config_id=config.id,
                        agent_kind="PT-025",
                        model_snapshot={"simulated": simulated},
                        compiled_prompt="合成运行",
                        input_manifest={},
                        state="VALIDATED",
                    )
                    db.add(run)
                    await db.flush()
                    db.add(
                        AgentPromptVersion(
                            agent_run_id=run.id,
                            prompt_version_id=version,
                            position=0,
                        )
                    )
                await db.flush()

            formal = await make("live_segment.correct")
            await attach(formal, provider)
            await attach(await make("live_segment.correct"), fake)
            await attach(await make("live_segment.correct"), provider, simulated=True)
            baseline = await make("prompt.test", "baseline_ids")
            candidate = await make("prompt.test.correction", "candidate_ids")
            historical = await make("prompt.test.correction")
            await attach(historical, provider)
            await make("prompt.test")
            await make("live_segment.correct", "candidate_ids")
            cases: tuple[tuple[PromptUsage, str | None, set[UUID]], ...] = (
                ("production", None, {formal.id}),
                ("review", None, {baseline.id, candidate.id, historical.id}),
                ("review", provider.model_id, {historical.id}),
            )
            for usage, model, expected in cases:
                filters = TaskFilters(
                    prompt_version_id=version,
                    prompt_usage=usage,
                    model_id=model,
                    include_summary=True,
                )
                query, total, summary = await scope_counts(db, filters.query(), filters)
                assert total == len(expected)
                assert summary is not None
                assert summary.active == total
                assert {row.id for row in await db.scalars(query)} == expected
    finally:
        await database.dispose()
