"""博主档案与本地监控配置。此处不访问平台、不投递回溯任务。"""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.auth.channel import call_collector
from finintel.collection.accounts import (
    bump_creator,
    change_live,
    check_sealed,
    notify_creator,
    profile_id,
)
from finintel.collection.binding import Bind, Refresh
from finintel.collection.creator_models import (
    AccountPatch,
    AccountView,
    AccountWrite,
    CreatorPage,
    CreatorPatch,
    CreatorView,
    CreatorWrite,
    LivePlatformWrite,
    Page,
)
from finintel.collection.creator_query import account_views, creator_query
from finintel.db.models import ApiIdempotency, AuditLog, Creator, PlatformAccount
from finintel.db.session import Database
from finintel.runtime.api import Dependency

Limit = Annotated[int, Query(ge=1, le=100)]
Match = Annotated[str | None, Header(alias="If-Match")]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


async def detail(db: AsyncSession, creator_id: UUID) -> CreatorView:
    row = (
        (await db.execute(creator_query().where(Creator.id == creator_id))).mappings().one_or_none()
    )
    if row is None:
        raise HTTPException(404, "博主不存在")
    return CreatorView.model_validate(row)


def check_match(tag: str | None, kind: str, revision: int) -> None:
    if not tag:
        raise HTTPException(400, "缺少 If-Match")
    if tag != f'"{kind}-revision-{revision}"':
        raise HTTPException(412, "记录已更新，请重新加载后再修改")


async def lock_creator(db: AsyncSession, creator_id: UUID) -> Creator:
    row = await db.get(Creator, creator_id, with_for_update=True)
    if row is None or row.archived_at is not None:
        raise HTTPException(404, "博主不存在")
    return row


def tagged(response: Response, item: CreatorView) -> CreatorView:
    response.headers["ETag"] = f'"creator-revision-{item.revision}"'
    return item


async def switch(db: AsyncSession, creator: Creator, target: UUID | None) -> None:
    if target and not creator.active:
        raise HTTPException(409, "请先启用博主")
    try:
        await change_live(db, creator.id, target)
    except LookupError as exc:
        raise HTTPException(404, str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def build_creator_router(
    database: Database,
    digest: Callable[[bytes], str],
    *,
    require_session: Dependency,
    require_csrf: Dependency,
    socket: Path | None = None,
) -> APIRouter:
    router = APIRouter(tags=["creators"], dependencies=[Depends(require_session)])
    writes = [Depends(require_csrf)]

    async def execute(cmd: Bind | Refresh) -> AccountView:
        if socket is None:
            raise HTTPException(503, "平台核验服务未启用，无法绑定或刷新账号")
        reply = await call_collector(socket, cmd)
        if reply.status == 200 and reply.account:
            return reply.account
        messages = {
            404: "博主或账号不存在",
            409: "请检查平台授权、账号归属和直播设置，或刷新后重试",
            412: "账号已更新，请刷新后重试",
            503: "平台核验服务暂不可用，请重新加载账号列表",
        }
        raise HTTPException(
            reply.status if reply.status != 200 else 503,
            messages.get(reply.status, "未收到有效回执"),
        )

    @router.post("/creators/{creator_id}/accounts", dependencies=writes)
    async def bind_account(creator_id: UUID, body: AccountWrite, key: Key) -> AccountView:
        try:
            profile_id(body.platform, body.profile_url)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from exc
        return await execute(
            Bind(
                creator_id=creator_id,
                body=body,
                key=digest(b"bind:" + key.encode()),
                checksum=digest(creator_id.bytes + body.model_dump_json().encode()),
            )
        )

    @router.post("/accounts/{account_id}/room-binding/refresh", dependencies=writes)
    async def refresh_binding(
        request: Request, account_id: UUID, key: Key, if_match: Match = None
    ) -> AccountView:
        async for chunk in request.stream():
            if chunk:
                raise HTTPException(422, "自动解析不接受自定义房间参数")
        match = re.fullmatch(r'"account-revision-(0|[1-9][0-9]{0,18})"', if_match or "")
        if not match or int(match[1]) >= 2**63:
            raise HTTPException(400, "需要有效的账号 If-Match")
        return await execute(
            Refresh(
                account_id=account_id,
                revision=int(match[1]),
                key=digest(b"refresh:" + key.encode()),
                checksum=digest(account_id.bytes + match[0].encode()),
            )
        )

    @router.get("/creators")
    async def list_creators(limit: Limit = 50, cursor: UUID | None = None) -> CreatorPage:
        query = creator_query().order_by(Creator.id).limit(limit + 1)
        if cursor:
            query = query.where(Creator.id > cursor)
        # 先按博主分页，再连接本页账号，避免双平台账号拆页或逐行读取。
        page = query.subquery()
        joined = (
            select(page, PlatformAccount)
            .outerjoin(PlatformAccount, PlatformAccount.creator_id == page.c.id)
            .order_by(page.c.id, PlatformAccount.platform)
        )
        async with database.session() as db:
            items: dict[UUID, CreatorView] = {}
            accounts: list[PlatformAccount] = []
            cursor_out = None
            for row in (await db.execute(joined)).mappings():
                if row["id"] not in items:
                    if len(items) == limit:
                        cursor_out = str(next(reversed(items)))
                        break
                    items[row["id"]] = CreatorView.model_validate(row)
                if row[PlatformAccount] is not None:
                    accounts.append(row[PlatformAccount])
            return CreatorPage(
                items=list(items.values()),
                accounts=await account_views(db, accounts),
                next_cursor=cursor_out,
            )

    @router.get("/creators/{creator_id}")
    async def get_creator(creator_id: UUID, response: Response) -> CreatorView:
        async with database.session() as db:
            return tagged(response, await detail(db, creator_id))

    @router.post("/creators", dependencies=writes)
    async def create_creator(body: CreatorWrite, key: Key, response: Response) -> CreatorView:
        identity = ("local", "createCreator", digest(b"creator:key:" + key.encode()))
        checksum = digest(b"creator:body:" + body.model_dump_json().encode())
        async with database.session() as db, db.begin():
            claimed = await db.scalar(
                insert(ApiIdempotency)
                .values(
                    actor_scope=identity[0],
                    operation_id=identity[1],
                    idempotency_key=identity[2],
                    request_digest=checksum,
                    expires_at=datetime.now(UTC) + timedelta(days=7),
                )
                .on_conflict_do_nothing()
                .returning(ApiIdempotency.idempotency_key)
            )
            receipt = await db.get(ApiIdempotency, identity, with_for_update=True)
            if receipt is None or receipt.request_digest != checksum:
                raise HTTPException(409, "幂等键已用于其他请求")
            if not claimed:
                if receipt.response_body is None:
                    raise HTTPException(409, "创建尚未完成")
                return tagged(response, CreatorView.model_validate(receipt.response_body))
            row = Creator(name=body.name, active=body.active)
            db.add(row)
            await db.flush()
            db.add(AuditLog(actor="local", operation="creator.created", object_id=row.id))
            await notify_creator(db, row.id)
            view = await detail(db, row.id)
            receipt.response_status = 200
            receipt.response_body = view.model_dump(mode="json")
            return tagged(response, view)

    @router.patch("/creators/{creator_id}", dependencies=writes)
    async def update_creator(
        creator_id: UUID, body: CreatorPatch, response: Response, if_match: Match = None
    ) -> CreatorView:
        async with database.session() as db, db.begin():
            creator = await lock_creator(db, creator_id)
            check_match(if_match, "creator", (await detail(db, creator_id)).revision)
            if body.active is False and creator.active:
                try:
                    await check_sealed(db, creator_id)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
            if body.active is not None:
                creator.active = body.active
            if body.name is not None:
                creator.name = body.name
            await bump_creator(db, creator_id)
            db.add(
                AuditLog(
                    actor="local",
                    operation="creator.updated",
                    object_id=creator_id,
                    changes={"fields": sorted(body.model_fields_set)},
                )
            )
            return tagged(response, await detail(db, creator_id))

    @router.get("/creators/{creator_id}/accounts")
    async def accounts(
        creator_id: UUID, limit: Limit = 50, cursor: UUID | None = None
    ) -> Page[AccountView]:
        async with database.session() as db:
            await detail(db, creator_id)
            query = (
                select(PlatformAccount)
                .where(PlatformAccount.creator_id == creator_id)
                .order_by(PlatformAccount.id)
                .limit(limit + 1)
            )
            if cursor:
                query = query.where(PlatformAccount.id > cursor)
            rows = (await db.scalars(query)).all()
            return Page(
                items=await account_views(db, rows[:limit]),
                next_cursor=str(rows[limit - 1].id) if len(rows) > limit else None,
            )

    @router.patch("/creators/{creator_id}/live-platform", dependencies=writes)
    async def set_live(
        creator_id: UUID, body: LivePlatformWrite, response: Response, if_match: Match = None
    ) -> CreatorView:
        async with database.session() as db, db.begin():
            creator = await lock_creator(db, creator_id)
            check_match(if_match, "creator", (await detail(db, creator_id)).revision)
            await switch(db, creator, body.account_id)
            return tagged(response, await detail(db, creator_id))

    @router.patch("/accounts/{account_id}", dependencies=writes)
    async def update_account(
        account_id: UUID, body: AccountPatch, response: Response, if_match: Match = None
    ) -> AccountView:
        async with database.session() as db, db.begin():
            owner = await db.scalar(
                select(PlatformAccount.creator_id).where(PlatformAccount.id == account_id)
            )
            if not owner:
                raise HTTPException(404, "账号不存在")
            creator = await lock_creator(db, owner)
            row = await db.get(PlatformAccount, account_id, with_for_update=True)
            if not row or row.creator_id != owner:
                raise HTTPException(404, "账号不存在")
            check_match(if_match, "account", row.room_binding_revision)
            switching = body.live_enabled is not None and body.live_enabled != row.live_enabled
            if switching:
                if body.live_enabled and (await detail(db, owner)).live_platform:
                    raise HTTPException(409, "请使用博主直播平台切换操作")
                await switch(db, creator, account_id if body.live_enabled else None)
            if body.publication_enabled is not None:
                row.publication_enabled = body.publication_enabled
                row.room_binding_revision += 1
                db.add(
                    AuditLog(
                        actor="local",
                        operation="account.publication",
                        object_id=row.id,
                        changes={"publication_enabled": row.publication_enabled},
                    )
                )
                if not switching:
                    await notify_creator(db, owner)
            response.headers["ETag"] = f'"account-revision-{row.room_binding_revision}"'
            return (await account_views(db, [row]))[0]

    return router
