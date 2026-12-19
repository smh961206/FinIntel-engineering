"""平台授权界面边界。只通过受限通道访问 Collector。"""

import asyncio
import base64
import re
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import aclosing
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from fastapi.responses import StreamingResponse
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
    stream_collector,
)
from finintel.auth.handoff import Binding, HandoffFrame, Pointer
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
    validate_connection: Callable[[Request], Awaitable[bool]],
) -> APIRouter:
    router = APIRouter(tags=["auth"], dependencies=[Depends(require_session)])
    writes = [Depends(require_csrf)]

    def binding(request: Request, *, required: bool = False) -> Binding | None:
        values = request.headers.getlist("x-handoff-lease")
        if not values and not required:
            return None
        if (
            len(values) != 1
            or not re.fullmatch(r"[a-f0-9]{64}", values[0])
            or request.headers.get("sec-fetch-site", "same-origin") != "same-origin"
        ):
            raise HTTPException(403, "操作权无效")
        owner = request.state.session_record.id
        return Binding(owner=owner, proof=digest(b"handoff:" + owner.bytes + values[0].encode()))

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
    async def avatar(account_id: UUID, refresh: bool = False) -> Response:
        reply = await call_collector(
            socket, Avatar(action="avatar", account_id=account_id, refresh=refresh)
        )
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
    async def start(request: Request, body: AuthStart, key: WriteKey) -> AuthView | Credential:
        reply = await execute(
            Command(
                action="start",
                binding=binding(request) if body.platform == "douyin" else None,
                **body.model_dump(),
            ),
            key,
        )
        if reply.session:
            return reply.session
        if reply.credential:
            return reply.credential
        raise HTTPException(503, "授权结果不可用")

    @router.get("/auth-sessions/verification", operation_id="waitForVerification")
    async def verification(request: Request) -> AuthView | None:
        result = await execute(Command(action="verification"))
        if result.session and not await validate_connection(request):
            raise HTTPException(401, "本地会话已失效")
        return result.session

    @router.get("/auth-sessions/{session_id}", operation_id="getAuth")
    async def status(request: Request, session_id: UUID) -> AuthView:
        reply = await execute(
            Command(action="status", session_id=session_id, binding=binding(request))
        )
        if not reply.session:
            raise HTTPException(404, "授权会话不存在")
        return reply.session

    async def handoff_call(cmd: Command) -> Reply:
        try:
            async with asyncio.timeout(1.5):
                return await execute(cmd)
        except TimeoutError:
            raise HTTPException(503, "本人操作通道超时") from None

    @router.get(
        "/auth-sessions/{session_id}/handoff",
        operation_id="readHandoff",
        response_model=HandoffFrame,
    )
    async def frame(request: Request, session_id: UUID) -> HandoffFrame | Response:
        if request.headers.get("accept") == "text/event-stream":
            cmd = Command(
                action="manual_stream",
                session_id=session_id,
                binding=binding(request, required=True),
            )
            source = stream_collector(socket, cmd)
            try:
                first = await anext(source)
            except (OSError, ValueError, StopAsyncIteration):
                raise HTTPException(503, "本人操作通道不可用") from None
            if first.status != 200:
                await source.aclose()
                raise HTTPException(first.status, "本人操作通道不可用")

            async def events() -> AsyncIterator[str]:
                async with aclosing(source):
                    reply = first
                    loop = asyncio.get_running_loop()
                    check_at = loop.time() + 0.5
                    while True:
                        if loop.time() >= check_at:
                            if not await validate_connection(request):
                                return
                            check_at = loop.time() + 0.5
                        if reply.status == 410:
                            yield "event: done\ndata: null\n\n"
                            return
                        if reply.status != 200:
                            return
                        if reply.frame:
                            yield f"event: frame\ndata: {reply.frame.model_dump_json()}\n\n"
                        elif reply.valid_until:
                            yield f'event: valid\ndata: "{reply.valid_until.isoformat()}"\n\n'
                        else:
                            yield "event: hold\ndata: null\n\n"
                        try:
                            reply = await anext(source)
                        except (OSError, ValueError, StopAsyncIteration):
                            return

            return StreamingResponse(
                events(),
                media_type="text/event-stream",
                headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no", "Vary": "Accept"},
            )
        reply = await handoff_call(
            Command(
                action="manual_frame",
                session_id=session_id,
                binding=binding(request, required=True),
            )
        )
        if not reply.frame:
            return Response(status_code=204)
        return reply.frame

    @router.post(
        "/auth-sessions/{session_id}/handoff",
        operation_id="submitHandoffPointer",
        dependencies=writes,
        status_code=204,
    )
    async def pointer(
        request: Request, session_id: UUID, event: Pointer, key: WriteKey
    ) -> Response:
        await handoff_call(
            Command(
                action="manual_pointer",
                session_id=session_id,
                binding=binding(request, required=True),
                pointer=event,
                input_key=digest(b"input:" + key.encode()),
            )
        )
        return Response(status_code=204)

    @router.get("/auth-sessions/{session_id}/qr", operation_id="getQr")
    async def qr(request: Request, session_id: UUID) -> Response:
        reply = await execute(Command(action="qr", session_id=session_id, binding=binding(request)))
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
    async def cancel(request: Request, session_id: UUID, key: WriteKey) -> Ack:
        await execute(
            Command(action="cancel", session_id=session_id, binding=binding(request)), key
        )
        return Ack()

    @router.post(
        "/credentials/{platform}/recheck", operation_id="recheckCredential", dependencies=writes
    )
    async def recheck(platform: Platform, key: WriteKey) -> Credential:
        reply = await execute(Command(action="recheck", platform=platform), key)
        if reply.credential is None:
            raise HTTPException(503, "平台授权检查结果暂不可用")
        return reply.credential

    @router.post(
        "/credentials/{platform}/revoke", operation_id="revokeCredential", dependencies=writes
    )
    async def revoke(platform: Platform, key: WriteKey) -> Ack:
        await execute(Command(action="revoke", platform=platform), key)
        return Ack()

    return router
