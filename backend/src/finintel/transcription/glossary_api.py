"""已发布词库与可审核的不可变草稿。"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.glossary_usage import glossary_counts
from finintel.ai.resources import canonical_sha256
from finintel.db.models import ApiIdempotency, AuditLog, Creator, GlossaryVersion
from finintel.db.session import Database
from finintel.runtime.api import Dependency
from finintel.runtime.models import Ack
from finintel.transcription.candidates import Term, load_seed, merge_terms

Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]
Match = Annotated[str, Header(alias="If-Match")]
State = Literal["seed", "draft", "published", "retired", "discarded"]


class GlossaryVersionInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: UUID | None
    creator_id: UUID | None
    base_version_id: UUID | None
    revision: int
    state: State
    created_at: datetime | None
    published_at: datetime | None


class Glossary(GlossaryVersionInfo):
    terms: tuple[Term, ...]


class GlossaryRead(Glossary):
    call_counts: dict[str, int]


async def with_counts(db: AsyncSession, result: Glossary) -> GlossaryRead:
    counts = await glossary_counts(db, result.creator_id, (item.term for item in result.terms))
    return GlossaryRead(**result.model_dump(), call_counts=counts)


class GlossaryHistory(BaseModel):
    items: list[GlossaryVersionInfo]


class GlossaryWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    creator_id: UUID | None
    base_version_id: UUID | None
    terms: tuple[Term, ...] = Field(max_length=5000)

    @model_validator(mode="after")
    def validate_terms(self) -> "GlossaryWrite":
        names: set[str] = set()
        for term in self.terms:
            values = (term.term, *term.cues, *term.approved_aliases)
            if any(not value.strip() or value != value.strip() for value in values):
                raise ValueError("词条不得为空或包含首尾空白")
            if term.term in names:
                raise ValueError(f"标准词重复：{term.term}")
            if term.term in term.approved_aliases:
                raise ValueError(f"错词不能等于标准词：{term.term}")
            if len(set(term.cues)) != len(term.cues) or len(set(term.approved_aliases)) != len(
                term.approved_aliases
            ):
                raise ValueError(f"词条包含重复关联词或错词：{term.term}")
            names.add(term.term)
        return self


class GlossaryRollbackWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    expected_published_version_id: UUID
    reason: str = Field(min_length=1, max_length=500)


def version_info(row: GlossaryVersion) -> GlossaryVersionInfo:
    return GlossaryVersionInfo.model_validate(row, from_attributes=True)


def view(row: GlossaryVersion | None, owner: UUID | None, seed_path: Path) -> Glossary:
    seed = (
        load_seed(seed_path)
        if owner is None and (row is None or not row.entries.get("full_snapshot"))
        else ()
    )
    if row is None:
        return Glossary(
            id=None,
            creator_id=owner,
            base_version_id=None,
            revision=0,
            state="seed",
            created_at=None,
            published_at=None,
            terms=seed,
        )
    if row.checksum != canonical_sha256(row.entries):
        raise HTTPException(409, "词库快照校验失败")
    terms = tuple(Term.model_validate(item) for item in row.entries["terms"])
    return Glossary(**version_info(row).model_dump(), terms=merge_terms((*seed, *terms)))


async def require_scope(db: AsyncSession, owner: UUID | None) -> None:
    if owner is not None:
        creator = await db.get(Creator, owner)
        if creator is None or creator.archived_at is not None:
            raise HTTPException(404, "博主不存在")


async def lock_scope(db: AsyncSession, owner: UUID | None) -> None:
    await db.execute(
        select(func.pg_advisory_xact_lock(func.hashtextextended(f"glossary:{owner}", 0)))
    )


async def published(db: AsyncSession, owner: UUID | None) -> GlossaryVersion | None:
    return await db.scalar(
        select(GlossaryVersion).where(
            GlossaryVersion.creator_id == owner, GlossaryVersion.state == "published"
        )
    )


async def get_version(db: AsyncSession, id: UUID) -> GlossaryVersion:
    row = await db.get(GlossaryVersion, id)
    if row is None:
        raise HTTPException(404, "词库版本不存在")
    await require_scope(db, row.creator_id)
    return row


def etag(row: GlossaryVersion | GlossaryVersionInfo) -> str:
    return f'"glossary-{row.id}-{row.revision}-{row.state}"'


async def claim_request(
    db: AsyncSession, digest: Callable[[bytes], str], operation: str, key: str, payload: str
) -> ApiIdempotency:
    identity = ("local", operation, digest(f"glossary:key:{key}".encode()))
    checksum = digest(payload.encode())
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
    return receipt


def save_receipt(receipt: ApiIdempotency, result: BaseModel) -> None:
    receipt.response_status = 200
    receipt.response_body = result.model_dump(mode="json")


def build_glossary_router(
    database: Database,
    seed_path: Path,
    digest: Callable[[bytes], str],
    *,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(tags=["prompts"], dependencies=[Depends(require_session)])
    writes = [Depends(require_csrf)]

    @router.get("/glossary", operation_id="getGlossary")
    async def get_glossary(response: Response, creator_id: UUID | None = None) -> GlossaryRead:
        async with database.session() as db:
            await require_scope(db, creator_id)
            result = view(await published(db, creator_id), creator_id, seed_path)
            response.headers["ETag"] = etag(result)
            return await with_counts(db, result)

    @router.get("/glossary/versions", operation_id="listGlossaryVersions")
    async def list_versions(creator_id: UUID | None = None) -> GlossaryHistory:
        async with database.session() as db:
            await require_scope(db, creator_id)
            rows = await db.scalars(
                select(GlossaryVersion)
                .where(GlossaryVersion.creator_id == creator_id)
                .order_by(GlossaryVersion.revision.desc())
            )
            return GlossaryHistory(items=[version_info(row) for row in rows])

    @router.get("/glossary/versions/{id}", operation_id="getGlossaryVersion")
    async def read_version(id: UUID, response: Response) -> GlossaryRead:
        async with database.session() as db:
            row = await get_version(db, id)
            response.headers["ETag"] = etag(row)
            return await with_counts(db, view(row, row.creator_id, seed_path))

    @router.post("/glossary/versions", operation_id="createGlossaryVersion", dependencies=writes)
    async def create_version(body: GlossaryWrite, key: Key, response: Response) -> Glossary:
        async with database.session() as db, db.begin():
            receipt = await claim_request(
                db, digest, "createGlossaryVersion", key, body.model_dump_json()
            )
            if receipt.response_body is not None:
                result = Glossary.model_validate(receipt.response_body)
                response.headers["ETag"] = etag(result)
                return result
            await require_scope(db, body.creator_id)
            await lock_scope(db, body.creator_id)
            active = await published(db, body.creator_id)
            if body.base_version_id != (active.id if active else None):
                raise HTTPException(409, "已发布词库发生变化，请重新加载后编辑")
            revision = (
                await db.scalar(
                    select(func.max(GlossaryVersion.revision)).where(
                        GlossaryVersion.creator_id == body.creator_id
                    )
                )
                or 0
            )
            entries = {
                "terms": [term.model_dump(mode="json") for term in body.terms],
                "full_snapshot": True,
            }
            row = GlossaryVersion(
                creator_id=body.creator_id,
                base_version_id=body.base_version_id,
                revision=revision + 1,
                entries=entries,
                checksum=canonical_sha256(entries),
                state="draft",
            )
            db.add(row)
            await db.flush()
            result = view(row, body.creator_id, seed_path)
            save_receipt(receipt, result)
            db.add(AuditLog(actor="local", operation="glossary.draft_created", object_id=row.id))
            response.headers["ETag"] = etag(result)
            return result

    @router.post(
        "/glossary/versions/{id}/publish", operation_id="publishGlossary", dependencies=writes
    )
    async def publish(id: UUID, key: Key, if_match: Match) -> Ack:
        async with database.session() as db, db.begin():
            receipt = await claim_request(db, digest, "publishGlossary", key, f"{id}:{if_match}")
            if receipt.response_body is not None:
                return Ack.model_validate(receipt.response_body)
            row = await get_version(db, id)
            await lock_scope(db, row.creator_id)
            await db.refresh(row)
            if etag(row) != if_match:
                raise HTTPException(412, "词库版本已变化")
            if row.state != "draft":
                raise HTTPException(409, "仅可发布草稿版本")
            active = await published(db, row.creator_id)
            if row.base_version_id != (active.id if active else None):
                raise HTTPException(409, "草稿基线已变化，请重新创建草稿")
            view(row, row.creator_id, seed_path)
            if active is not None:
                active.state = "retired"
                await db.flush()
            row.state = "published"
            row.published_at = datetime.now(UTC)
            db.add(AuditLog(actor="local", operation="glossary.published", object_id=row.id))
            result = Ack()
            save_receipt(receipt, result)
            return result

    @router.post(
        "/glossary/versions/{id}/discard",
        operation_id="discardGlossaryDraft",
        dependencies=writes,
    )
    async def discard(id: UUID, key: Key, if_match: Match) -> Ack:
        async with database.session() as db, db.begin():
            receipt = await claim_request(
                db, digest, "discardGlossaryDraft", key, f"{id}:{if_match}"
            )
            if receipt.response_body is not None:
                return Ack.model_validate(receipt.response_body)
            row = await get_version(db, id)
            await lock_scope(db, row.creator_id)
            await db.refresh(row)
            if etag(row) != if_match:
                raise HTTPException(412, "词库版本已变化")
            if row.state != "draft":
                raise HTTPException(409, "只能丢弃未发布的草稿")
            row.state = "discarded"
            db.add(AuditLog(actor="local", operation="glossary.draft_discarded", object_id=row.id))
            result = Ack()
            save_receipt(receipt, result)
            return result

    @router.post(
        "/glossary/versions/{id}/rollback",
        operation_id="rollbackGlossary",
        dependencies=writes,
    )
    async def rollback(id: UUID, body: GlossaryRollbackWrite, key: Key, if_match: Match) -> Ack:
        if not body.reason.strip():
            raise HTTPException(422, "请输入回滚原因")
        async with database.session() as db, db.begin():
            receipt = await claim_request(
                db,
                digest,
                "rollbackGlossary",
                key,
                f"{id}:{if_match}:{body.model_dump_json()}",
            )
            if receipt.response_body is not None:
                return Ack.model_validate(receipt.response_body)
            target = await get_version(db, id)
            await lock_scope(db, target.creator_id)
            await db.refresh(target)
            if etag(target) != if_match:
                raise HTTPException(412, "词库版本已变化")
            active = await published(db, target.creator_id)
            if active is None or active.id != body.expected_published_version_id:
                raise HTTPException(409, "当前发布词库已变化，请重新读取")
            if target.state != "retired":
                raise HTTPException(409, "只能回滚到曾发布的历史版本")
            view(target, target.creator_id, seed_path)
            revision = (
                await db.scalar(
                    select(func.max(GlossaryVersion.revision)).where(
                        GlossaryVersion.creator_id == target.creator_id
                    )
                )
                or target.revision
            )
            active.state = "retired"
            await db.flush()
            restored = GlossaryVersion(
                creator_id=target.creator_id,
                base_version_id=active.id,
                revision=revision + 1,
                entries=dict(target.entries),
                checksum=target.checksum,
                state="published",
                published_at=datetime.now(UTC),
            )
            db.add(restored)
            await db.flush()
            db.add(
                AuditLog(
                    actor="local",
                    operation="glossary.rolled_back",
                    object_id=restored.id,
                    changes={
                        "target_id": str(target.id),
                        "target_revision": target.revision,
                        "reason": body.reason.strip(),
                    },
                )
            )
            result = Ack()
            save_receipt(receipt, result)
            return result

    return router
