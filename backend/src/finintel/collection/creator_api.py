"""博主档案与本地监控配置。此处不访问平台、不投递回溯任务。"""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request, Response
from sqlalchemy import ColumnElement, and_, exists, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.auth.channel import call_collector
from finintel.auth.profile_links import profile_target
from finintel.collection.accounts import (
    archive_account,
    bump_creator,
    can_edit_room,
    change_live,
    notify_creator,
    set_account_live,
)
from finintel.collection.after_live import configure, tracked
from finintel.collection.binding import Bind, Refresh, Replacement
from finintel.collection.creator_models import (
    AccountDetail,
    AccountPatch,
    AccountReplacement,
    AccountView,
    AccountWrite,
    AfterLive,
    CreatorDetail,
    CreatorPage,
    CreatorPatch,
    CreatorView,
    CreatorWrite,
    LivePlatformWrite,
    Page,
    RecordingStop,
)
from finintel.collection.creator_query import (
    AFTER_LIVE_EVENTS,
    account_views,
    creator_query,
    load_history,
)
from finintel.collection.delete_checks import delete_blocker, require_deletable
from finintel.collection.live_control import release_monitor, request_stop
from finintel.db.models import ApiIdempotency, AuditLog, Creator, PlatformAccount
from finintel.db.pagination import count_matches, page_snapshot
from finintel.db.session import Database
from finintel.live_policy import (
    CreatorLiveAI,
    CreatorLiveAIWrite,
    GlobalLiveAI,
    LiveAISettings,
    lock_policy,
    read_policies,
    save_policy,
)
from finintel.runtime.api import Dependency
from finintel.search import contains, label_selected, search_terms

Limit = Annotated[int, Query(ge=1, le=100)]
Match = Annotated[str | None, Header(alias="If-Match")]
Key = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


def creator_search_filter(q: str | None) -> ColumnElement[bool] | None:
    """搜索档案名、编号以及当前有效账号的公开标识。"""
    terms = search_terms(q)
    if not terms:
        return None
    clauses: list[ColumnElement[bool]] = []
    for term in terms:
        account_clauses: list[ColumnElement[bool]] = [
            contains(PlatformAccount.external_uid, term),
            contains(PlatformAccount.platform_user_id, term),
            contains(PlatformAccount.profile["nickname"].astext, term),
            contains(PlatformAccount.profile["unique_id"].astext, term),
            contains(PlatformAccount.platform, term),
        ]
        for platform, label in (("bilibili", "B站"), ("douyin", "抖音")):
            if label_selected(term, platform, label):
                account_clauses.append(PlatformAccount.platform == platform)
        binding = exists(
            select(PlatformAccount.id)
            .where(
                PlatformAccount.creator_id == Creator.id,
                PlatformAccount.archived_at.is_(None),
                or_(*account_clauses),
            )
            .correlate(Creator)
        )
        clauses.append(
            or_(
                contains(Creator.id, term),
                contains(Creator.name, term),
                binding,
            )
        )
    return and_(*clauses)


async def detail(db: AsyncSession, creator_id: UUID, *, history: bool = False) -> CreatorView:
    row = (
        (await db.execute(creator_query().where(Creator.id == creator_id))).mappings().one_or_none()
    )
    if row is None:
        raise HTTPException(404, "博主不存在")
    result = CreatorView.model_validate(row)
    live = await tracked(db, creator_id)
    result.active_session_id = live.id if live else None
    await load_history(db, {creator_id: result}, detail=history)
    return result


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


async def lock_account(
    db: AsyncSession, account_id: UUID, if_match: str | None
) -> tuple[Creator, PlatformAccount]:
    owner = await db.scalar(
        select(PlatformAccount.creator_id).where(PlatformAccount.id == account_id)
    )
    if not owner:
        raise HTTPException(404, "账号不存在")
    creator = await lock_creator(db, owner)
    row = await db.get(PlatformAccount, account_id, with_for_update=True)
    if not row or row.creator_id != owner or row.archived_at is not None:
        raise HTTPException(404, "账号不存在")
    check_match(if_match, "account", row.room_binding_revision)
    return creator, row


async def release_for_management(
    db: AsyncSession, creator_id: UUID, account_id: UUID | None = None
) -> None:
    try:
        await release_monitor(db, creator_id, account_id)
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc


def account_version(if_match: str | None) -> int:
    match = re.fullmatch(r'"account-revision-(0|[1-9][0-9]{0,18})"', if_match or "")
    if not match or int(match[1]) >= 2**63:
        raise HTTPException(400, "需要有效的账号 If-Match")
    return int(match[1])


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


async def binding_conflict(database: Database, cmd: Bind, external: str) -> str | None:
    """只检查当前绑定。已提交请求仍交给 Collector 校验幂等回执。"""
    platform = cmd.body.platform
    async with database.session() as db:
        owner = (
            await db.execute(
                select(Creator.id, Creator.name)
                .join(PlatformAccount, PlatformAccount.creator_id == Creator.id)
                .where(
                    PlatformAccount.platform == platform,
                    PlatformAccount.external_uid == external,
                    PlatformAccount.archived_at.is_(None),
                    Creator.archived_at.is_(None),
                )
            )
        ).one_or_none()
        if owner is None or await db.get(ApiIdempotency, cmd.identity) is not None:
            return None
    label = f"B站 UID {external}" if platform == "bilibili" else "该抖音账号"
    if owner.id == cmd.creator_id:
        if cmd.replacement:
            return f"{label} 已绑定到当前博主，请填写其他账号的主页。"
        return f"{label} 已绑定到当前博主，无需重复添加。"
    return f"{label} 已绑定到博主「{owner.name}」。如需转移，请先在该博主详情页解除绑定。"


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

    @router.put(
        "/live-sessions/{session_id}/recording-stop",
        dependencies=writes,
        operation_id="stopLiveRecording",
    )
    async def stop_recording(session_id: UUID) -> RecordingStop:
        async with database.session() as db, db.begin():
            try:
                return await request_stop(db, session_id)
            except LookupError as exc:
                raise HTTPException(404, str(exc)) from exc
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc

    async def execute(cmd: Bind | Refresh) -> AccountView:
        external = None
        if isinstance(cmd, Bind):
            try:
                external = profile_target(cmd.body.platform, cmd.body.profile_url)
            except ValueError as exc:
                raise HTTPException(422, str(exc)) from exc
        if socket is None:
            raise HTTPException(503, "平台核验服务未启用，无法绑定或刷新账号")
        if isinstance(cmd, Bind) and external is not None:
            conflict = await binding_conflict(database, cmd, external)
            if conflict:
                raise HTTPException(409, conflict)
        reply = await call_collector(socket, cmd)
        if reply.status == 200 and reply.account:
            return reply.account
        # 核验期间其他请求可能先完成绑定，数据库唯一约束仍是最终保障。
        if reply.status == 409 and isinstance(cmd, Bind) and external is not None:
            conflict = await binding_conflict(database, cmd, external)
            if conflict:
                raise HTTPException(409, conflict)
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
        revision = account_version(if_match)
        return await execute(
            Refresh(
                account_id=account_id,
                revision=revision,
                key=digest(b"refresh:" + key.encode()),
                checksum=digest(account_id.bytes + f'"account-revision-{revision}"'.encode()),
            )
        )

    @router.get("/creators")
    async def list_creators(
        limit: Limit = 50,
        cursor: UUID | None = None,
        q: Annotated[str | None, Query(max_length=200)] = None,
        status: Literal["enabled", "disabled", "unbound", "expired"] | None = None,
    ) -> CreatorPage:
        filtered = creator_query()
        if status in ("enabled", "disabled"):
            filtered = filtered.where(Creator.active.is_(status == "enabled"))
        elif status == "unbound":
            filtered = filtered.where(
                ~exists()
                .where(
                    PlatformAccount.creator_id == Creator.id, PlatformAccount.archived_at.is_(None)
                )
                .correlate(Creator)
            )
        elif status == "expired":
            # 与 load_history 取最新一次下播操作的排序和范围一致。
            last = (
                select(AuditLog.operation)
                .where(AuditLog.object_id == Creator.id, AuditLog.operation.in_(AFTER_LIVE_EVENTS))
                .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
                .limit(1)
                .correlate(Creator)
                .scalar_subquery()
            )
            filtered = filtered.where(last == "after_live.expired")
        if (search := creator_search_filter(q)) is not None:
            filtered = filtered.where(search)
        query = filtered.order_by(Creator.id).limit(limit + 1)
        if cursor:
            query = query.where(Creator.id > cursor)
        # 先按博主分页，再连接本页账号，避免双平台账号拆页或逐行读取。
        page = query.subquery()
        joined = (
            select(page, PlatformAccount)
            .outerjoin(
                PlatformAccount,
                and_(
                    PlatformAccount.creator_id == page.c.id, PlatformAccount.archived_at.is_(None)
                ),
            )
            .order_by(page.c.id, PlatformAccount.platform)
        )
        async with database.session() as db:
            await page_snapshot(db)
            total = await count_matches(db, filtered)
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
            await load_history(db, items)
            return CreatorPage(
                items=list(items.values()),
                accounts=await account_views(db, accounts),
                next_cursor=cursor_out,
                total_count=total,
            )

    @router.get("/creators/{creator_id}")
    async def get_creator(creator_id: UUID, response: Response) -> CreatorDetail:
        async with database.session() as db:
            view = tagged(response, await detail(db, creator_id, history=True))
            return CreatorDetail(
                **view.model_dump(), delete_blocker=await delete_blocker(db, creator_id)
            )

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
                await release_for_management(db, creator_id)
                # 重新启用后也不能接纳停用前发出的旧轮询。
                for account in await db.scalars(
                    select(PlatformAccount)
                    .where(PlatformAccount.creator_id == creator_id, PlatformAccount.live_enabled)
                    .with_for_update()
                ):
                    account.room_binding_revision += 1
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
    ) -> Page[AccountDetail]:
        async with database.session() as db:
            await detail(db, creator_id)
            query = (
                select(PlatformAccount)
                .where(
                    PlatformAccount.creator_id == creator_id, PlatformAccount.archived_at.is_(None)
                )
                .order_by(PlatformAccount.id)
                .limit(limit + 1)
            )
            if cursor:
                query = query.where(PlatformAccount.id > cursor)
            rows = (await db.scalars(query)).all()
            views = await account_views(db, rows[:limit])
            return Page[AccountDetail](
                items=[
                    AccountDetail(
                        **view.model_dump(),
                        delete_blocker=await delete_blocker(db, creator_id, view.id),
                    )
                    for view in views
                ],
                next_cursor=str(rows[limit - 1].id) if len(rows) > limit else None,
            )

    def tag_ai[T: (GlobalLiveAI, CreatorLiveAI)](response: Response, value: T) -> T:
        response.headers["ETag"] = f'"live-ai-revision-{value.revision}"'
        return value

    @router.get("/settings/live-ai", operation_id="getGlobalLiveAI")
    async def global_live_ai(response: Response) -> GlobalLiveAI:
        async with database.session() as db:
            return tag_ai(response, (await read_policies(db)).global_view())

    @router.put("/settings/live-ai", dependencies=writes, operation_id="putGlobalLiveAI")
    async def update_global_live_ai(
        body: LiveAISettings, response: Response, if_match: Match = None
    ) -> GlobalLiveAI:
        async with database.session() as db, db.begin():
            await lock_policy(db, None)
            prior = await read_policies(db)
            check_match(if_match, "live-ai", prior.base.revision)
            saved = await save_policy(db, None, prior, body)
            return tag_ai(response, saved.global_view())

    @router.get("/creators/{creator_id}/live-ai", operation_id="getCreatorLiveAI")
    async def creator_live_ai(creator_id: UUID, response: Response) -> CreatorLiveAI:
        async with database.session() as db:
            creator = await db.get(Creator, creator_id)
            if not creator or creator.archived_at is not None:
                raise HTTPException(404, "博主不存在")
            return tag_ai(response, (await read_policies(db, creator_id)).creator_view())

    @router.put(
        "/creators/{creator_id}/live-ai", dependencies=writes, operation_id="putCreatorLiveAI"
    )
    async def update_creator_live_ai(
        creator_id: UUID, body: CreatorLiveAIWrite, response: Response, if_match: Match = None
    ) -> CreatorLiveAI:
        async with database.session() as db, db.begin():
            await lock_creator(db, creator_id)
            await lock_policy(db, creator_id)
            prior = await read_policies(db, creator_id)
            check_match(if_match, "live-ai", prior.local.revision)
            if (prior.local.settings is None or body.custom is None) and (
                body.global_revision != prior.base.revision
            ):
                raise HTTPException(412, "全局设置已更新，请重新加载后再修改")
            saved = await save_policy(db, creator_id, prior, body.custom)
            await notify_creator(db, creator_id)
            return tag_ai(response, saved.creator_view())

    @router.put(
        "/creators/{creator_id}/after-live", dependencies=writes, operation_id="setAfterLive"
    )
    async def set_after_live(
        creator_id: UUID, body: AfterLive, response: Response, if_match: Match = None
    ) -> CreatorView:
        async with database.session() as db, db.begin():
            creator = await lock_creator(db, creator_id)
            check_match(if_match, "creator", (await detail(db, creator_id)).revision)
            try:
                await configure(db, creator, body)
            except ValueError as exc:
                raise HTTPException(409, str(exc)) from exc
            return tagged(response, await detail(db, creator_id))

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
            creator, row = await lock_account(db, account_id, if_match)
            owner = creator.id
            if body.manual_room_id is not None:
                if not creator.active or not can_edit_room(row):
                    raise HTTPException(409, "仅已启用且未自动绑定的账号可手动添加直播间")
                if row.platform == "bilibili":
                    row.room_id = body.manual_room_id
                else:
                    row.web_rid = body.manual_room_id
                row.room_id_source = "MANUAL"
                row.room_binding_state = "UNRESOLVED"
                row.room_binding_revision += 1
                db.add(
                    AuditLog(
                        actor="local",
                        operation="account.room_manual",
                        object_id=row.id,
                        changes={"platform": row.platform, "revision": row.room_binding_revision},
                    )
                )
                await notify_creator(db, owner)
            switching = body.live_enabled is not None and body.live_enabled != row.live_enabled
            if switching:
                if body.live_enabled and not creator.active:
                    raise HTTPException(409, "请先启用博主")
                assert body.live_enabled is not None
                try:
                    await set_account_live(db, row, body.live_enabled)
                except ValueError as exc:
                    raise HTTPException(409, str(exc)) from exc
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

    @router.delete("/creators/{creator_id}", dependencies=writes, status_code=204)
    async def archive_creator(creator_id: UUID, if_match: Match = None) -> Response:
        async with database.session() as db, db.begin():
            creator = await lock_creator(db, creator_id)
            check_match(if_match, "creator", (await detail(db, creator_id)).revision)
            await require_deletable(db, creator_id)
            await release_for_management(db, creator_id)
            rows = await db.scalars(
                select(PlatformAccount)
                .where(
                    PlatformAccount.creator_id == creator_id, PlatformAccount.archived_at.is_(None)
                )
                .with_for_update()
            )
            for row in rows:
                await archive_account(db, row)
            creator.active = False
            creator.archived_at = datetime.now(UTC)
            db.add(AuditLog(actor="local", operation="creator.archived", object_id=creator_id))
            await bump_creator(db, creator_id)
        return Response(status_code=204)

    @router.delete("/accounts/{account_id}", dependencies=writes, status_code=204)
    async def unlink_account(account_id: UUID, if_match: Match = None) -> Response:
        async with database.session() as db, db.begin():
            creator, row = await lock_account(db, account_id, if_match)
            await require_deletable(db, creator.id, row.id)
            await release_for_management(db, creator.id, row.id)
            await archive_account(db, row)
            await bump_creator(db, creator.id)
        return Response(status_code=204)

    @router.post("/creators/{creator_id}/accounts/{account_id}/replace", dependencies=writes)
    async def replace_account(
        creator_id: UUID,
        account_id: UUID,
        body: AccountReplacement,
        key: Key,
        if_match: Match = None,
    ) -> AccountView:
        revision = account_version(if_match)
        return await execute(
            Bind(
                creator_id=creator_id,
                body=AccountWrite(
                    platform=body.platform,
                    profile_url=body.profile_url,
                    live_enabled=False,
                    publication_enabled=False,
                ),
                replacement=Replacement(account_id=account_id, revision=revision),
                key=digest(b"replace:" + key.encode()),
                checksum=digest(
                    creator_id.bytes
                    + account_id.bytes
                    + revision.to_bytes(8, "big")
                    + body.model_dump_json().encode()
                ),
            )
        )

    return router
