"""平台授权界面边界。只通过受限通道访问 Collector。"""

import base64
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Response
from sqlalchemy.dialects.postgresql import insert

from finintel.auth.channel import (
    AuthStart,
    AuthView,
    Avatar,
    Command,
    Credential,
    CredentialPage,
    Reply,
    call_collector,
)
from finintel.auth.platform_credentials import Platform
from finintel.db.models import ApiIdempotency
from finintel.db.session import Database
from finintel.runtime.api import Dependency
from finintel.runtime.models import Ack

WriteKey = Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=128)]


def build_platform_router(
    db: Database,
    socket: Path,
    digest: Callable[[bytes], str],
    *,
    require_session: Dependency,
    require_csrf: Dependency,
) -> APIRouter:
    router = APIRouter(tags=["auth"], dependencies=[Depends(require_session)])
    writes = [Depends(require_csrf)]

    async def execute(cmd: Command, key: str | None = None) -> Reply:
        if key is not None:
            identity = ("local", "auth." + cmd.action, digest(b"key:" + key.encode()))
            checksum = digest(cmd.model_dump_json(exclude={"receipt_key", "checksum"}).encode())
            async with db.session() as session, session.begin():
                claimed = await session.scalar(
                    insert(ApiIdempotency)
                    .values(
                        actor_scope=identity[0],
                        operation_id=identity[1],
                        idempotency_key=identity[2],
                        request_digest=checksum,
                        expires_at=datetime.now(UTC) + timedelta(days=7),
                    )
                    .on_conflict_do_nothing()
                    .returning(ApiIdempotency.request_digest)
                )
                if not claimed:
                    existing = await session.get(ApiIdempotency, identity)
                    if (
                        not existing
                        or existing.request_digest != checksum
                        or not existing.response_body
                    ):
                        raise HTTPException(409, "请求冲突或结果待核对")
                    return Reply.model_validate(existing.response_body)
            cmd = cmd.model_copy(update={"receipt_key": identity[2], "checksum": checksum})
        result = await call_collector(socket, cmd)
        if result.status != 200:
            raise HTTPException(result.status, "平台授权操作暂不可用")
        return result

    @router.get(
        "/accounts/{account_id}/avatar",
        operation_id="getAccountAvatar",
        response_class=Response,
        responses={
            200: {"content": {"image/png": {"schema": {"type": "string", "format": "binary"}}}}
        },
    )
    async def avatar(account_id: UUID) -> Response:
        reply = await call_collector(socket, Avatar(action="avatar", account_id=account_id))
        if reply.status != 200 or not reply.png:
            raise HTTPException(reply.status if reply.status != 200 else 503, "头像暂不可用")
        image = base64.b64decode(reply.png, validate=True)
        if not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise HTTPException(503, "头像格式无效")
        return Response(
            image,
            media_type="image/png",
            headers={
                "Cache-Control": "no-store",
                "Cross-Origin-Resource-Policy": "same-origin",
                "X-Content-Type-Options": "nosniff",
            },
        )

    @router.get("/credentials", operation_id="listCredentials")
    async def credentials(limit: int = 50, cursor: str | None = None) -> CredentialPage:
        next_token = digest(b"credentials:after:bilibili")
        if cursor not in (None, next_token):
            raise HTTPException(409, "授权列表游标已失效")
        if not 1 <= limit <= 100:
            raise HTTPException(422, "无效分页")
        page = (await execute(Command(action="credentials"))).credentials
        if page is None:
            raise HTTPException(503, "平台授权状态暂不可用")
        items = page.items if cursor is None else page.items[1:]
        return CredentialPage(
            items=items[:limit], next_cursor=next_token if len(items) > limit else None
        )

    @router.post("/auth-sessions", operation_id="startAuth", dependencies=writes)
    async def start(body: AuthStart, key: WriteKey) -> AuthView | Credential:
        reply = await execute(Command(action="start", **body.model_dump()), key)
        if reply.session:
            return reply.session
        if reply.credential:
            return reply.credential
        raise HTTPException(503, "授权结果不可用")

    @router.get("/auth-sessions/{session_id}", operation_id="getAuth")
    async def status(session_id: UUID) -> AuthView:
        reply = await execute(Command(action="status", session_id=session_id))
        if not reply.session:
            raise HTTPException(404, "授权会话不存在")
        return reply.session

    @router.get("/auth-sessions/{session_id}/qr", operation_id="getQr")
    async def qr(session_id: UUID) -> Response:
        reply = await execute(Command(action="qr", session_id=session_id))
        if not reply.png:
            raise HTTPException(404, "二维码不可用")
        image = base64.b64decode(reply.png, validate=True)
        if not image.startswith(b"\x89PNG\r\n\x1a\n"):
            raise HTTPException(503, "二维码格式无效")
        return Response(
            image,
            media_type="image/png",
            headers={"Cache-Control": "no-store", "Cross-Origin-Resource-Policy": "same-origin"},
        )

    @router.post(
        "/auth-sessions/{session_id}/cancel", operation_id="cancelAuth", dependencies=writes
    )
    async def cancel(session_id: UUID, key: WriteKey) -> Ack:
        await execute(Command(action="cancel", session_id=session_id), key)
        return Ack()

    @router.post(
        "/credentials/{platform}/revoke", operation_id="revokeCredential", dependencies=writes
    )
    async def revoke(platform: Platform, key: WriteKey) -> Ack:
        await execute(Command(action="revoke", platform=platform), key)
        return Ack()

    return router
