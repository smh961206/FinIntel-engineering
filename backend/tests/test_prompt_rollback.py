"""三个回滚入口共用合成版本与内存会话，不连接数据库、网络或供应商。"""

import asyncio
from copy import deepcopy
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai import prompt_admin
from finintel.ai.errors import PromptVariableError
from finintel.ai.prompts import PromptVersionService
from finintel.db.models import ApiIdempotency, AuditLog, PromptTemplate, PromptVersion

ROOT = Path(__file__).resolve().parents[2]


def history() -> tuple[PromptTemplate, list[PromptVersion]]:
    template = PromptTemplate(id=uuid4(), code="PT-020", layer="task")
    schema = {"$id": "urn:fixture:v2", "type": "object", "properties": {"text": {"type": "string"}}}
    versions = [
        PromptVersion(
            id=uuid4(),
            template_id=template.id,
            revision=revision,
            body=f"正文 {revision}",
            variables={"original": revision},
            output_schema=deepcopy(schema),
            state=state,
        )
        for revision, state in ((1, "retired"), (3, "published"), (4, "discarded"))
    ]
    return template, versions


async def http_rollback(
    database: MagicMock, target: PromptVersion, current: PromptVersion
) -> httpx.Response:
    async def auth() -> None:
        pass

    app = FastAPI()
    app.include_router(
        prompt_admin.build_prompt_admin_router(
            database,
            ROOT,
            bytes.hex,
            require_session=auth,
            require_csrf=auth,
        )
    )
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://test"
    ) as client:
        return await client.post(
            f"/prompt-versions/{target.id}/rollback",
            headers={
                "Idempotency-Key": str(uuid4()),
                "If-Match": prompt_admin.version_etag(target),
            },
            json={"reason": "回滚测试", "expected_published_version_id": str(current.id)},
        )


@pytest.mark.parametrize("entry", ["locked", "service", "http"])
@pytest.mark.parametrize(
    "case", ["changed", "empty_target", "empty_current", "shared", "same", "discarded"]
)
def test_rollback_contract(monkeypatch: pytest.MonkeyPatch, entry: str, case: str) -> None:
    template, versions = history()
    target, current, discarded = versions
    if case == "changed":
        # 两个 Schema 都合法、标识相同，嵌套字段契约不同。
        target.output_schema["properties"]["text"]["type"] = "integer"
    elif case == "empty_target":
        target.output_schema = {}
    elif case == "empty_current":
        current.output_schema = {}
    elif case == "shared":
        template.code, template.layer = "G-001", "global"
        for row in versions:
            row.output_schema = {}
    elif case == "same":
        target.output_schema = dict(reversed(list(current.output_schema.items())))
    elif case == "discarded":
        target = discarded
    original = deepcopy(target.output_schema)
    database = MagicMock()
    db = MagicMock(spec=AsyncSession)
    database.session_factory.return_value = db
    db.begin = AsyncMock()
    db.scalar.return_value = template
    db.execute.return_value = MagicMock()
    db.execute.return_value.scalars.return_value.all.return_value = versions
    db.scalars.return_value = MagicMock()
    db.scalars.return_value.all.return_value = versions
    db.get.side_effect = [target, template]
    monkeypatch.setattr(prompt_admin, "claim_receipt", AsyncMock(return_value=ApiIdempotency()))
    service = PromptVersionService(database, MagicMock())
    valid = case in {"shared", "same"}
    if entry == "http":
        response = asyncio.run(http_rollback(database, target, current))
        assert response.status_code == (200 if valid else 409), response.text
    else:
        operation = (
            service.rollback(code=template.code, target_revision=target.revision, reason="回滚测试")
            if entry == "service"
            else service.rollback_locked(db, template, target, versions, "回滚测试")
        )
        if valid:
            asyncio.run(operation)
        else:
            with pytest.raises(PromptVariableError):
                asyncio.run(operation)
    assert target.output_schema == original
    assert versions[0].state == "retired"
    assert discarded.state == "discarded"
    if not valid:
        assert current.state == "published"
        db.add.assert_not_called()
        db.flush.assert_not_awaited()
        db.commit.assert_not_awaited()
        return
    assert current.state == "retired"
    added = [call.args[0] for call in db.add.call_args_list]
    (restored,) = [row for row in added if isinstance(row, PromptVersion)]
    assert restored.state == "published"
    assert restored.revision == 5
    assert restored.template_id == template.id
    assert restored.body == target.body
    assert restored.output_schema == original
    assert restored.variables["rollback_of_revision"] == target.revision
    assert restored.variables["rollback_reason"] == "回滚测试"
    if entry == "http":
        assert any(
            isinstance(row, AuditLog) and row.operation == "prompt.rollback" for row in added
        )
    if entry != "locked":
        db.commit.assert_awaited_once()


@pytest.mark.parametrize(
    "case", ["foreign_target", "foreign_current", "not_locked", "no_current", "two_current"]
)
def test_locked_rollback_requires_one_current_version_of_same_template(case: str) -> None:
    template, versions = history()
    target, current, discarded = versions
    if case == "foreign_target":
        target.template_id = uuid4()
    elif case == "foreign_current":
        current.template_id = uuid4()
    elif case == "not_locked":
        versions.remove(target)
    elif case == "no_current":
        current.state = "retired"
    else:
        discarded.state = "published"
    before = [row.state for row in versions]
    db = MagicMock(spec=AsyncSession)
    service = PromptVersionService(MagicMock(), MagicMock())
    with pytest.raises(PromptVariableError):
        asyncio.run(service.rollback_locked(db, template, target, versions, "回滚测试"))
    assert [row.state for row in versions] == before
    db.flush.assert_not_awaited()
    db.add.assert_not_called()
