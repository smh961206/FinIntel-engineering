"""API 与 Collector 的私有短连接。白名单 DTO，禁止透传平台响应。"""

import asyncio
import base64
import fcntl
import os
import stat
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked, SessionLease
from finintel.auth.scan_sessions import ScanSessions
from finintel.db.models import PlatformCredential
from finintel.db.session import Database

SOCKET = Path("/run/finintel-auth/collector.sock")
MAX_REPLY = 1024 * 1024


class DTO(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class AuthStart(DTO):
    platform: Platform
    reauthorize: bool = False


class AuthView(DTO):
    id: UUID
    platform: Platform
    state: Literal["pending", "scanned", "confirmed", "cancelled", "expired", "failed"]
    expires_at: datetime
    qr_url: None = None


class Credential(DTO):
    platform: Platform
    state: Literal["valid", "expired", "missing", "unreadable", "revoked", "unknown"]
    checked_at: datetime | None
    display_name: None = None
    reusable: bool
    requires_scan: bool
    error_code: Literal["AUTH_EXPIRED", "CREDENTIAL_UNREADABLE", "AUTH_CHECK_UNKNOWN"] | None


class CredentialPage(DTO):
    items: list[Credential]
    next_cursor: str | None = None


class Command(DTO):
    action: Literal["ready", "start", "status", "qr", "cancel", "revoke"]
    platform: Platform | None = None
    session_id: UUID | None = None
    reauthorize: bool = False


class Reply(DTO):
    status: Literal[200, 404, 409, 503]
    session: AuthView | None = None
    credential: Credential | None = None
    png: str | None = Field(default=None, repr=False)


async def metadata(db: Database, platform: Platform) -> Credential:
    async with db.session() as session:
        row = (
            await session.execute(
                select(
                    PlatformCredential.state,
                    PlatformCredential.checked_at,
                    PlatformCredential.revoked_at,
                )
                .where(PlatformCredential.platform == platform)
                .order_by(
                    PlatformCredential.revoked_at.is_(None).desc(),
                    PlatformCredential.created_at.desc(),
                )
                .limit(1)
            )
        ).first()
    state = "missing" if not row else "revoked" if row.revoked_at else str(row.state).lower()
    if state not in ("valid", "expired", "missing", "revoked", "unreadable"):
        state = "unknown"
    return Credential.model_validate(
        dict(
            platform=platform,
            state=state,
            checked_at=row.checked_at if row else None,
            reusable=state == "valid",
            requires_scan=state in {"expired", "missing", "unreadable", "revoked"},
            error_code={
                "expired": "AUTH_EXPIRED",
                "unreadable": "CREDENTIAL_UNREADABLE",
                "unknown": "AUTH_CHECK_UNKNOWN",
            }.get(state),
        )
    )


class CollectorAuth:
    def __init__(self, db: Database, sessions: PlatformSessions, scans: ScanSessions):
        self.db = db
        self.sessions = sessions
        self.scans = scans

    async def dispatch(self, cmd: Command) -> Reply:
        if cmd.action == "ready":
            return Reply(status=200)
        if cmd.action == "revoke" and cmd.platform:
            await self.scans.revoke(cmd.platform)
            return Reply(status=200)
        if cmd.action == "start" and cmd.platform:
            result = await self.scans.start(
                cmd.platform, reauthorize=cmd.reauthorize, force_check=True
            )
            if isinstance(result, SessionLease):
                return Reply(status=200, credential=await metadata(self.db, cmd.platform))
            scan = result
        elif cmd.session_id and cmd.action in ("status", "cancel", "qr"):
            scan = await self.scans.lookup(cmd.session_id)
        else:
            return Reply(status=409)
        if cmd.action == "cancel":
            cancelled = await self.scans.cancel(scan)
            return Reply(
                status=200 if cancelled or await self.scans.status(scan) == "cancelled" else 409
            )
        if cmd.action == "qr":
            image = await self.scans.image(scan)
            if not image or len(image) > 512 * 1024:
                return Reply(status=404)
            return Reply(status=200, png=base64.b64encode(image).decode("ascii"))
        return Reply(
            status=200,
            session=AuthView.model_validate(
                dict(
                    id=scan.id,
                    platform=scan.platform,
                    state=await self.scans.status(scan),
                    expires_at=scan.expires_at,
                )
            ),
        )

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                async with asyncio.timeout(25):
                    cmd = Command.model_validate_json(await reader.readline())
                    reply = await self.dispatch(cmd)
            except LookupError:
                reply = Reply(status=404)
            except (ValueError, SessionBlocked):
                reply = Reply(status=409)
            except Exception:
                reply = Reply(status=503)
            writer.write(reply.model_dump_json().encode() + b"\n")
            await asyncio.wait_for(writer.drain(), 3)
        except (ConnectionError, TimeoutError):
            pass
        finally:
            writer.close()

    @staticmethod
    def _validate_path(path: Path) -> None:
        info = path.parent.lstat()
        if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise PermissionError("授权目录必须仅当前用户可访问")
        if path.is_symlink() or (path.exists() and not path.is_socket()):
            raise PermissionError("授权套接字路径冲突")

    async def _periodic(self) -> None:
        while True:
            await asyncio.sleep(1800)
            await self.sessions.recheck_all()

    @asynccontextmanager
    async def serve(self, path: Path = SOCKET) -> AsyncIterator[None]:
        await asyncio.to_thread(self._validate_path, path)
        # Python 3.12 默认会删除已有 socket。先独占目录，防止第二个服务抢走活动通道。
        directory = await asyncio.to_thread(
            os.open, path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
        )
        try:
            fcntl.flock(directory, fcntl.LOCK_EX | fcntl.LOCK_NB)
            server = await asyncio.start_unix_server(
                self.handle, path=path, limit=2048, start_serving=False
            )
            try:
                async with server:
                    await asyncio.to_thread(path.chmod, 0o600)
                    await self.scans.expire_orphans()
                    await self.sessions.recheck_all()
                    await server.start_serving()
                    async with asyncio.TaskGroup() as tasks:
                        periodic = tasks.create_task(self._periodic())
                        try:
                            yield
                        finally:
                            periodic.cancel()
            finally:
                await self.scans.close()
                await asyncio.to_thread(path.unlink, missing_ok=True)
        finally:
            os.close(directory)


async def call_collector(path: Path, cmd: Command) -> Reply:
    try:
        async with asyncio.timeout(28):
            reader, writer = await asyncio.open_unix_connection(path, limit=MAX_REPLY)
            try:
                writer.write(cmd.model_dump_json().encode() + b"\n")
                await writer.drain()
                return Reply.model_validate_json(await reader.readline())
            finally:
                writer.close()
    except (OSError, ValueError):
        return Reply(status=503)
