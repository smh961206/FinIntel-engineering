"""API 与 Collector 的私有短连接。白名单 DTO，禁止透传平台响应。"""

import asyncio
import base64
import fcntl
import logging
import os
import stat
from collections.abc import AsyncGenerator, AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager, suppress
from datetime import datetime
from pathlib import Path
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, TypeAdapter
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from finintel.auth.avatars import Avatars
from finintel.auth.handoff import Binding, BusinessVerification, HandoffFrame, Pointer, Rejected
from finintel.auth.nickname import MASK
from finintel.auth.platform_credentials import Platform, PlatformCredentialStore
from finintel.auth.platform_sessions import (
    BILIBILI_IDENTITY_ATTEMPTS,
    BILIBILI_IDENTITY_TIMEOUT,
    DOUYIN_IDENTITY_TIMEOUT,
    PlatformSessions,
    SessionBlocked,
    SessionLease,
)
from finintel.auth.scan_failure import ScanFailure
from finintel.auth.scan_sessions import ScanSessions
from finintel.collection.accounts import AccountStore
from finintel.collection.binding import (
    AddProfile,
    Bind,
    LookupProfile,
    PreviewBinding,
    Refresh,
    StaleBinding,
)
from finintel.collection.creator_models import (
    AccountView,
    CreatorProfilePreview,
    ReplacementPreview,
)
from finintel.db.models import ApiIdempotency, PlatformCredential
from finintel.db.session import Database
from finintel.heartbeat import publish_activity
from finintel.runtime.bootstrap import runtime_config_from_environment
from finintel.runtime.service import TaskRuntime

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
    handoff_required: Literal[True] | None = Field(
        default=None, exclude_if=lambda value: value is None
    )
    failure_code: ScanFailure | None = Field(default=None, exclude_if=lambda value: value is None)


class Credential(DTO):
    platform: Platform
    state: Literal["valid", "expired", "missing", "unreadable", "revoked", "unknown"]
    checked_at: datetime | None
    display_name: str | None = Field(default=None, pattern=MASK)
    reusable: bool
    requires_scan: bool
    error_code: Literal["AUTH_EXPIRED", "CREDENTIAL_UNREADABLE", "AUTH_CHECK_UNKNOWN"] | None
    check_phase: Literal["checking", "retry_wait"] | None = Field(
        default=None, exclude_if=lambda v: v is None
    )
    check_reason: str | None = Field(default=None, exclude_if=lambda v: v is None)
    next_check_at: datetime | None = Field(default=None, exclude_if=lambda v: v is None)


class CredentialPage(DTO):
    items: list[Credential]
    next_cursor: str | None = None


class Command(DTO):
    action: Literal[
        "ready",
        "credentials",
        "recheck",
        "start",
        "status",
        "qr",
        "cancel",
        "revoke",
        "manual_stream",
        "verification",
        "manual_frame",
        "manual_pointer",
    ]
    binding: Binding | None = Field(default=None, repr=False, exclude_if=lambda v: v is None)
    pointer: Pointer | None = Field(default=None, repr=False, exclude_if=lambda v: v is None)
    input_key: str | None = Field(
        default=None, pattern=r"^[a-f0-9]{64}$", repr=False, exclude_if=lambda v: v is None
    )
    platform: Platform | None = None
    session_id: UUID | None = None
    reauthorize: bool = False
    receipt_key: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")
    checksum: str | None = Field(default=None, pattern="^[a-f0-9]{64}$")


class Avatar(DTO):
    action: Literal["avatar"]
    refresh: bool = False
    account_id: UUID


ChannelRequest = Command | Bind | Refresh | Avatar | PreviewBinding | LookupProfile | AddProfile
REQUEST = TypeAdapter(ChannelRequest)


class Reply(DTO):
    profile: CreatorProfilePreview | None = Field(default=None, exclude_if=lambda v: v is None)
    preview: ReplacementPreview | None = Field(default=None, exclude_if=lambda v: v is None)
    valid_until: datetime | None = Field(default=None, exclude_if=lambda v: v is None)
    status: Literal[200, 403, 404, 409, 410, 412, 503]
    frame: HandoffFrame | None = Field(
        default=None, repr=False, exclude_if=lambda value: value is None
    )
    account: AccountView | None = None
    session: AuthView | None = None
    credential: Credential | None = None
    credentials: CredentialPage | None = None
    png: str | None = Field(default=None, repr=False)


async def metadata(
    db: Database, platform: Platform, store: PlatformCredentialStore | None = None
) -> Credential:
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
    name = None
    if store and row and state == "valid":
        active = await store.active(platform)
        if active and active.state == "VALID" and active.checked_at == row.checked_at:
            name = store.display_name(platform, active.ciphertext)
    return Credential.model_validate(
        dict(
            platform=platform,
            state=state,
            checked_at=row.checked_at if row else None,
            display_name=name,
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
    def __init__(
        self,
        db: Database,
        sessions: PlatformSessions,
        scans: ScanSessions,
        *,
        accounts: AccountStore | None = None,
        avatars: Avatars | None = None,
        verification: BusinessVerification | None = None,
        reset_douyin: Callable[[], Awaitable[None]] | None = None,
    ):
        config = runtime_config_from_environment()
        self.runtime = TaskRuntime(db, limits=config.queues.limits, config=config)
        self.accounts = accounts
        self.avatars = avatars
        self.verification = verification or BusinessVerification()
        self.reset_douyin = reset_douyin
        self.db = db
        self.sessions = sessions
        self.scans = scans

    async def credential(self, platform: Platform) -> Credential:
        result = await metadata(self.db, platform, self.sessions.store)
        if self.sessions.checking(platform):
            return result.model_copy(update={"check_phase": "checking"})
        record = await self.sessions.store.active(platform)
        retry = self.sessions.retry_info(record) if record else None
        if retry and result.state == "unknown":
            reason, deadline = retry
            return result.model_copy(
                update={
                    "check_phase": "retry_wait",
                    "check_reason": reason,
                    "next_check_at": deadline,
                }
            )
        return result

    async def binding(self, cmd: Bind | AddProfile | Refresh) -> Reply:
        if self.accounts is None:
            return Reply(status=503)
        previous = await cmd.replay(self.db)
        if previous:
            return Reply(status=200, account=previous)
        try:
            if isinstance(cmd, (Bind, AddProfile)):
                body = cmd.body
                await self.accounts.attach(
                    cmd.creator_id,
                    body.platform,
                    body.profile_url,
                    live=body.live_enabled,
                    publications=body.publication_enabled,
                    command=cmd,
                )
            else:
                await self.accounts.refresh(cmd.account_id, cmd.revision, command=cmd)
        except (IntegrityError, StaleBinding) as exc:
            # 并发重放可能在第一次查询之后才完成提交。
            saved = await cmd.replay(self.db)
            if saved:
                return Reply(status=200, account=saved)
            if isinstance(exc, StaleBinding):
                return Reply(status=412)
            return Reply(status=409)
        receipt = await cmd.replay(self.db)
        if receipt is None:
            return Reply(status=503)
        return Reply(status=200, account=receipt)

    async def dispatch(self, cmd: ChannelRequest) -> Reply:
        if isinstance(cmd, LookupProfile):
            if not self.accounts:
                return Reply(status=503)
            return Reply(status=200, profile=await self.accounts.lookup_profile(cmd))
        if isinstance(cmd, PreviewBinding):
            if not self.accounts:
                return Reply(status=503)
            return Reply(status=200, preview=await self.accounts.preview(cmd))
        if isinstance(cmd, Avatar):
            if not self.avatars:
                return Reply(status=503)
            avatar_png = await self.avatars.get(cmd.account_id, refresh=cmd.refresh)
            return Reply(status=200, png=base64.b64encode(avatar_png).decode("ascii"))
        if isinstance(cmd, (Bind, AddProfile, Refresh)):
            return await self.binding(cmd)
        if cmd.action == "ready":
            publish_activity("collector")
            return Reply(status=200)
        if cmd.action == "verification":
            with suppress(TimeoutError):
                await asyncio.wait_for(self.verification.available.wait(), 20)
            if self.verification.available.is_set() and self.verification.id:
                return Reply(
                    status=200,
                    session=AuthView(
                        id=self.verification.id,
                        platform="douyin",
                        state="pending",
                        expires_at=self.verification.expires,
                        handoff_required=True,
                    ),
                )
            return Reply(status=200)
        if cmd.session_id and cmd.session_id == self.verification.id:
            current = self.verification.access(cmd.session_id, cmd.binding)
            if cmd.action == "cancel":
                current.close()
                return Reply(status=200)
            if cmd.action == "manual_pointer" and cmd.pointer and cmd.input_key:
                await current.send(cmd.input_key, cmd.pointer)
                return Reply(status=200)
            if cmd.action == "manual_frame":
                return Reply(status=200, frame=current.frame())
            return Reply(status=409)
        if cmd.action == "credentials":
            return Reply(
                status=200,
                credentials=CredentialPage(
                    items=[
                        await self.credential("bilibili"),
                        await self.credential("douyin"),
                    ]
                ),
            )
        if cmd.action == "recheck" and cmd.platform:
            await self.sessions.manual_recheck(cmd.platform)
            return Reply(status=200, credential=await self.credential(cmd.platform))
        if cmd.action == "revoke" and cmd.platform:
            await self.scans.revoke(cmd.platform)
            if cmd.platform == "douyin" and self.reset_douyin:
                await self.reset_douyin()
            return Reply(status=200)
        if cmd.action == "start" and cmd.platform:
            result = await self.scans.start(
                cmd.platform, reauthorize=cmd.reauthorize, force_check=True, binding=cmd.binding
            )
            if isinstance(result, SessionLease):
                return Reply(status=200, credential=await metadata(self.db, cmd.platform))
            scan = result
        elif cmd.session_id and cmd.action in (
            "status",
            "cancel",
            "qr",
            "manual_frame",
            "manual_pointer",
        ):
            scan = await self.scans.lookup(cmd.session_id)
        else:
            return Reply(status=409)
        try:
            manual = self.scans.manual(scan, cmd.binding)
        except Rejected as exc:
            if (
                cmd.action == "start"
                and scan.platform == "douyin"
                and cmd.binding
                and exc.status == 403
            ):
                return Reply(status=409)
            raise
        if cmd.action in ("manual_frame", "manual_pointer"):
            if (
                not manual
                or scan.platform != "douyin"
                or await self.scans.status(scan) != "pending"
            ):
                return Reply(status=410)
            if cmd.action == "manual_frame":
                frame = manual.frame()
                if frame is None and manual.checking:
                    # 同一控件刚松手时等一帧，避免把截图间隙当成撤图。
                    await asyncio.sleep(0.12)
                    manual.authorize(cmd.binding)
                    frame = manual.frame()
                return Reply(status=200, frame=frame)
            if not cmd.pointer or not cmd.input_key:
                return Reply(status=409)
            await manual.send(cmd.input_key, cmd.pointer)
            return Reply(status=200)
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
        state, failure = await self.scans.outcome(scan)
        return Reply(
            status=200,
            session=AuthView.model_validate(
                dict(
                    id=scan.id,
                    platform=scan.platform,
                    state=state,
                    failure_code=failure,
                    handoff_required=True
                    if manual and (manual.active or manual.checking) and state == "pending"
                    else None,
                    expires_at=scan.expires_at,
                )
            ),
        )

    async def confirmed(self, cmd: ChannelRequest) -> Reply:
        if not isinstance(cmd, Command) or not cmd.receipt_key:
            return await self.dispatch(cmd)
        if cmd.action not in ("start", "cancel", "revoke", "recheck") or not cmd.checksum:
            return Reply(status=409)
        identity = ("local", "auth." + cmd.action, cmd.receipt_key)
        async with self.db.session() as db:
            row = await db.get(ApiIdempotency, identity)
            if not row or row.request_digest != cmd.checksum:
                return Reply(status=409)
            if row.response_body:
                return Reply.model_validate(row.response_body)
        result = await self.dispatch(cmd)
        if result.status != 200:
            return result
        async with self.db.session() as db, db.begin():
            row = await db.get(ApiIdempotency, identity, with_for_update=True)
            if not row or row.request_digest != cmd.checksum:
                return Reply(status=409)
            if row.response_body:
                return Reply.model_validate(row.response_body)
            row.response_status = 200
            row.response_body = result.model_dump(mode="json", exclude={"png"})
        return result

    async def stream_frames(self, cmd: Command, writer: asyncio.StreamWriter) -> None:
        if not cmd.session_id or not cmd.binding:
            raise Rejected(403)
        if cmd.session_id == self.verification.id:
            business = self.verification.access(cmd.session_id, cmd.binding, claim=True)
            scan = None
        else:
            business = None
            scan = await self.scans.lookup(cmd.session_id)
            if scan.platform != "douyin" or await self.scans.status(scan) != "pending":
                raise Rejected(410)
        previous: HandoffFrame | None = None
        while True:
            manual = self.scans.manual(scan, cmd.binding) if scan else business
            if not manual or not (manual.active or manual.checking):
                raise Rejected(410)
            changed = manual.changed
            frame = manual.frame()
            if (
                frame
                and previous
                and frame.generation == previous.generation
                and frame.controls == previous.controls
                and frame.png == previous.png
            ):
                reply = Reply(status=200, valid_until=frame.expires_at)
            else:
                reply = Reply(status=200, frame=frame)
            previous = frame
            writer.write(reply.model_dump_json().encode() + b"\n")
            await asyncio.wait_for(writer.drain(), 1)
            # 画面变化立即通知，无变化时只发短期有效时间。慢接收方不积累旧帧。
            with suppress(TimeoutError):
                await asyncio.wait_for(changed.wait(), 0.8)

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            try:
                async with asyncio.timeout(25):
                    cmd = REQUEST.validate_json(await reader.readline())
                if isinstance(cmd, Command) and cmd.action == "manual_stream":
                    await self.stream_frames(cmd, writer)
                    return
                async with asyncio.timeout(command_timeout(cmd)):
                    reply = await self.confirmed(cmd)
            except Rejected as exc:
                reply = Reply.model_validate({"status": exc.status})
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

    async def _resume_waiters(self) -> None:
        while True:
            await asyncio.sleep(30)
            for platform in ("bilibili", "douyin"):
                await self.runtime.release_authorized_tasks(self.sessions, platform)

    async def _periodic(self, platform: Platform) -> None:
        while True:
            await asyncio.sleep(30)
            try:
                await self.sessions.recheck_due(platform)
            except Exception as exc:
                logging.getLogger(__name__).warning(
                    "平台授权复核暂不可用 platform=%s type=%s", platform, type(exc).__name__
                )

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
                    await server.start_serving()
                    async with asyncio.TaskGroup() as tasks:
                        # 各平台业务在首个请求前仍自行获取租约。慢身份页不能阻塞另一平台启动。
                        startup = tasks.create_task(self.sessions.recheck_all())
                        bilibili = tasks.create_task(self._periodic("bilibili"))
                        douyin = tasks.create_task(self._periodic("douyin"))
                        recovery = tasks.create_task(self._resume_waiters())
                        try:
                            yield
                        finally:
                            startup.cancel()
                            bilibili.cancel()
                            douyin.cancel()
                            recovery.cancel()
            finally:
                await self.scans.close()
                if self.reset_douyin:
                    await self.reset_douyin()
                await asyncio.to_thread(path.unlink, missing_ok=True)
        finally:
            os.close(directory)


def command_timeout(cmd: ChannelRequest) -> int:
    if isinstance(cmd, (Bind, Refresh, Avatar, PreviewBinding, LookupProfile, AddProfile)):
        return 150
    if cmd.action in ("start", "recheck"):
        # 允许一次完整身份复核（含已有重试）及本地状态和幂等回执提交。
        if cmd.platform == "douyin":
            return DOUYIN_IDENTITY_TIMEOUT + 10
        if cmd.platform == "bilibili":
            return BILIBILI_IDENTITY_ATTEMPTS * BILIBILI_IDENTITY_TIMEOUT + 10
    return 25


async def call_collector(path: Path, cmd: ChannelRequest) -> Reply:
    try:
        async with asyncio.timeout(command_timeout(cmd) + 3):
            reader, writer = await asyncio.open_unix_connection(path, limit=MAX_REPLY)
            try:
                writer.write(cmd.model_dump_json().encode() + b"\n")
                await writer.drain()
                return Reply.model_validate_json(await reader.readline())
            finally:
                writer.close()
    except (OSError, ValueError):
        return Reply(status=503)


async def stream_collector(path: Path, cmd: Command) -> AsyncGenerator[Reply, None]:
    async with asyncio.timeout(2):
        reader, writer = await asyncio.open_unix_connection(path, limit=MAX_REPLY)
    try:
        writer.write(cmd.model_dump_json().encode() + b"\n")
        await asyncio.wait_for(writer.drain(), 1)
        while True:
            line = await asyncio.wait_for(reader.readline(), 2)
            if not line:
                raise OSError("本人操作通道已断开")
            reply = Reply.model_validate_json(line)
            yield reply
            if reply.status != 200:
                return
    finally:
        writer.close()
