"""提示词管理接口使用临时 PG17 验证草稿、幂等与编译隔离。"""

import asyncio
import hashlib
import os
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI, Header, HTTPException

from finintel.ai.prompt_admin import build_prompt_admin_router
from finintel.ai.prompts import PromptSeedImporter, PromptVersionService
from finintel.ai.resources import AIResources
from finintel.db.session import Database, DatabaseSettings
from finintel.runtime.api import install_runtime_exception_handlers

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
            for code in ("PT-003", "PT-004", "PT-010"):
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
            legacy = await service.save_draft(
                code="PT-025", body="旧接口草稿", change_reason="兼容旧调用"
            )
            assert legacy.id != draft["id"]
            assert (await client.get(f"/prompt-versions/{draft['id']}")).json() == draft
            assert (await service.published_snapshot("PT-025")).task.id == initial.task.id

    finally:
        await database.dispose()
