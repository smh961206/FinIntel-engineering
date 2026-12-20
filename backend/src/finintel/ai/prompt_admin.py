"""提示词目录、审阅草稿和无供应商调用的编译预览。"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Any, Literal, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import Select, func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.errors import ResultVersionConflict
from finintel.ai.models import PromptEnvelope, RunMode
from finintel.ai.prompts import PromptCompiler, PromptSnapshot, PromptVersionService
from finintel.ai.resources import AIResources
from finintel.db.models import ApiIdempotency, AuditLog, PromptTemplate, PromptVersion
from finintel.db.session import Database
from finintel.db.unit_of_work import UnitOfWork
from finintel.runtime.api import Dependency

Integration = Literal["pilot", "offline", "planned", "shared"]
State = Literal["draft", "published", "retired"]
Limit = Annotated[int, Query(ge=1, le=100)]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


class Template(BaseModel):
    id: UUID
    key: str
    name: str
    integration: Integration
    published_version_id: UUID | None
    revision: int


class TemplatePage(BaseModel):
    items: list[Template]
    next_cursor: str | None


class Version(BaseModel):
    id: UUID
    template_id: UUID
    revision: int
    state: State
    body: str
    model_role: str
    schema_ref: str
    output_schema: dict[str, Any]
    required_payload_keys: tuple[str, ...]
    allowed_modes: tuple[str, ...]
    created_at: datetime
    change_reason: str | None


class VersionPage(BaseModel):
    items: list[Version]
    next_cursor: str | None


class DraftWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    base_version_id: UUID
    body: str = Field(min_length=1, max_length=100_000)
    model_role: str
    schema_ref: str
    change_reason: str = Field(min_length=1, max_length=500)

    @field_validator("body", "change_reason")
    @classmethod
    def not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("正文和修改说明不得为空")
        return value


class PreviewWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    version_id: UUID
    payload: dict[str, Any]


class Preview(BaseModel):
    system_message: str
    data_message: str
    schema_hash: str


def template_integration(resources: AIResources, row: PromptTemplate) -> Integration:
    if row.layer != "task":
        return "shared"
    return resources.manifest.template(row.code).integration


def version_view(resources: AIResources, template: PromptTemplate, row: PromptVersion) -> Version:
    spec = resources.manifest.template(template.code) if template.layer == "task" else None
    reason = row.variables.get("change_reason")
    return Version(
        id=row.id,
        template_id=row.template_id,
        revision=row.revision,
        state=cast(State, row.state),
        body=row.body,
        model_role=spec.model_role if spec else "",
        schema_ref=spec.output_schema if spec else "",
        output_schema=row.output_schema or (resources.schema(spec.output_schema) if spec else {}),
        required_payload_keys=spec.required_payload_keys if spec else (),
        allowed_modes=spec.allowed_modes if spec else (),
        created_at=row.created_at,
        change_reason=reason if isinstance(reason, str) else None,
    )


async def get_template(db: AsyncSession, id: UUID) -> PromptTemplate:
    row = await db.get(PromptTemplate, id)
    if row is None or row.creator_id is not None:
        raise HTTPException(404, "提示词模板不存在")
    return row


async def get_version(db: AsyncSession, id: UUID) -> PromptVersion:
    row = await db.get(PromptVersion, id)
    if row is None:
        raise HTTPException(404, "提示词版本不存在")
    return row


def template_view(
    resources: AIResources, row: PromptTemplate, revision: int | None, published: UUID | None
) -> Template:
    return Template(
        id=row.id,
        key=row.code,
        name=row.name,
        integration=template_integration(resources, row),
        revision=revision or 0,
        published_version_id=published,
    )


def template_query() -> Select[PromptTemplate, int, UUID]:
    revision = (
        select(func.max(PromptVersion.revision))
        .where(PromptVersion.template_id == PromptTemplate.id)
        .correlate(PromptTemplate)
        .scalar_subquery()
    )
    published = (
        select(PromptVersion.id)
        .where(
            PromptVersion.template_id == PromptTemplate.id,
            PromptVersion.state == "published",
        )
        .correlate(PromptTemplate)
        .scalar_subquery()
    )
    return select(PromptTemplate, revision, published).where(PromptTemplate.creator_id.is_(None))


def build_prompt_admin_router(
    database: Database,
    repo_root: Path,
    digest: Callable[[bytes], str],
    *,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(tags=["prompts"], dependencies=[Depends(require_session)])
    writes = [Depends(require_csrf)]

    @lru_cache(maxsize=1)
    def resources() -> AIResources:
        return AIResources(repo_root)

    @router.get("/prompts", operation_id="listPrompts")
    async def list_templates(limit: Limit = 50, cursor: str | None = None) -> TemplatePage:
        async with database.session() as db:
            query = template_query()
            if cursor:
                query = query.where(PromptTemplate.code > cursor)
            rows = list(
                (await db.execute(query.order_by(PromptTemplate.code).limit(limit + 1))).all()
            )
            return TemplatePage(
                items=[
                    template_view(resources(), row, revision, published)
                    for row, revision, published in rows[:limit]
                ],
                next_cursor=rows[limit - 1][0].code if len(rows) > limit else None,
            )

    @router.get("/prompts/{id}", operation_id="getPromptsItem")
    async def read_template(id: UUID) -> Template:
        async with database.session() as db:
            row = (await db.execute(template_query().where(PromptTemplate.id == id))).one_or_none()
            if row is None:
                raise HTTPException(404, "提示词模板不存在")
            return template_view(resources(), row[0], row[1], row[2])

    @router.get("/prompts/{id}/versions", operation_id="listPromptVersions")
    async def list_versions(id: UUID, limit: Limit = 50, cursor: str | None = None) -> VersionPage:
        async with database.session() as db:
            template = await get_template(db, id)
            query = select(PromptVersion).where(PromptVersion.template_id == id)
            if cursor is not None:
                try:
                    before = int(cursor)
                    if before <= 0:
                        raise ValueError
                except ValueError as error:
                    raise HTTPException(422, "无效版本游标") from error
                query = query.where(PromptVersion.revision < before)
            rows = list(
                (
                    await db.scalars(query.order_by(PromptVersion.revision.desc()).limit(limit + 1))
                ).all()
            )
            return VersionPage(
                items=[version_view(resources(), template, row) for row in rows[:limit]],
                next_cursor=str(rows[limit - 1].revision) if len(rows) > limit else None,
            )

    @router.get("/prompt-versions/{id}", operation_id="getPromptVersion")
    async def read_version(id: UUID) -> Version:
        async with database.session() as db:
            row = await get_version(db, id)
            template = await get_template(db, row.template_id)
            return version_view(resources(), template, row)

    @router.post("/prompts/{id}/versions", operation_id="createPromptDraft", dependencies=writes)
    async def create_draft(id: UUID, body: DraftWrite, idempotency_key: Key) -> Version:
        async with UnitOfWork(database.session_factory) as uow:
            db = uow.session
            identity = ("local", "createPromptDraft", digest(idempotency_key.encode()))
            checksum = digest(f"{id}:{body.model_dump_json()}".encode())
            await db.execute(
                insert(ApiIdempotency)
                .values(
                    actor_scope=identity[0],
                    operation_id=identity[1],
                    idempotency_key=identity[2],
                    request_digest=checksum,
                    expires_at=datetime.now(UTC) + timedelta(days=7),
                )
                .on_conflict_do_nothing()
            )
            receipt = await db.get(ApiIdempotency, identity, with_for_update=True)
            if receipt is None or receipt.request_digest != checksum:
                raise HTTPException(409, "幂等键已用于其他请求")
            if receipt.response_body is not None:
                return Version.model_validate(receipt.response_body)
            template = await get_template(db, id)
            base = await get_version(db, body.base_version_id)
            if base.template_id != id:
                raise HTTPException(409, "基线不属于当前模板")
            view = version_view(resources(), template, base)
            if body.model_role != view.model_role or body.schema_ref != view.schema_ref:
                raise HTTPException(422, "模型角色与输出契约由已登记模板决定")
            service = PromptVersionService(database, resources())
            try:
                row = await service.create_review_draft(
                    db,
                    code=template.code,
                    base_version_id=base.id,
                    body=body.body,
                    reason=body.change_reason,
                )
            except ResultVersionConflict as error:
                raise HTTPException(409, str(error)) from error
            result = version_view(resources(), template, row)
            receipt.response_status = 200
            receipt.response_body = result.model_dump(mode="json")
            db.add(
                AuditLog(
                    actor="local",
                    operation="prompt.draft_created",
                    object_id=row.id,
                    changes={"template_code": template.code, "base_version_id": str(base.id)},
                )
            )
            await uow.commit()
            return result

    @router.post("/prompts/{id}/preview", operation_id="previewPrompt", dependencies=writes)
    async def preview(id: UUID, body: PreviewWrite, idempotency_key: Key) -> Preview:
        # Repository POST contract requires a request key. Compilation has no persisted effects.
        del idempotency_key
        async with database.session() as db:
            template = await get_template(db, id)
            candidate = await get_version(db, body.version_id)
            if candidate.template_id != id or template.layer != "task":
                raise HTTPException(422, "请选择当前任务模板的版本")
        service = PromptVersionService(database, resources())
        baseline = await service.published_snapshot(template.code)
        snapshot = PromptSnapshot(
            candidate, baseline.global_layer, baseline.finance_layer, baseline.template
        )
        if len(body.model_dump_json()) > 100_000:
            raise HTTPException(422, "编译样本过长")
        envelope = PromptEnvelope(
            task_code=template.code,
            mode=RunMode(baseline.template.allowed_modes[0]),
            as_of=datetime.now(UTC),
            knowledge_cutoff=None,
            payload=body.payload,
        )
        result = PromptCompiler(resources()).compile(snapshot, envelope)
        system, data = result.messages
        return Preview(
            system_message=system.content, data_message=data.content, schema_hash=result.schema_hash
        )

    return router
