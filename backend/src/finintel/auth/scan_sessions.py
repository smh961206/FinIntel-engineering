"""按平台复用短时扫码会话。数据库只记录会话状态，图片由发起进程托管。"""

import asyncio
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol
from uuid import UUID

from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.auth.platform_credentials import ActiveCredential, Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionBlocked, SessionLease, Verdict
from finintel.db.models import AuthSession
from finintel.db.session import Database

ACTIVE = ("pending", "scanned")


class ScanAdapter(Protocol):
    async def scan(self, platform: Platform, publish: Callable[[bytes | None], None]) -> bytes:
        """仅发布官方二维码 PNG，None 撤图。返回登录态，退出时释放上下文。"""
        ...


@dataclass(frozen=True, slots=True)
class Scan:
    id: UUID
    platform: Platform
    expires_at: datetime


class ScanSessions:
    def __init__(self, database: Database, sessions: PlatformSessions, adapter: ScanAdapter):
        self._db = database
        self._sessions = sessions
        self._adapter = adapter
        self._images: dict[UUID, bytes] = {}
        self._tasks: dict[UUID, asyncio.Task[None]] = {}

    @asynccontextmanager
    async def _locked(self, platform: Platform) -> AsyncIterator[AsyncSession]:
        async with self._db.session() as db, db.begin():
            await db.execute(
                text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                {"key": f"finintel.scan.{platform}"},
            )
            await db.execute(
                update(AuthSession)
                .where(
                    AuthSession.platform == platform,
                    AuthSession.state.in_(ACTIVE),
                    AuthSession.expires_at <= func.clock_timestamp(),
                )
                .values(state="expired")
            )
            yield db

    async def expire_orphans(self) -> None:
        """仅在单实例 Collector 已独占本地通道、尚未接收请求时运行。"""
        async with self._db.session() as db, db.begin():
            await db.execute(
                update(AuthSession)
                .where(
                    AuthSession.state.in_(ACTIVE), AuthSession.platform.in_(("bilibili", "douyin"))
                )
                .values(state="expired", error_code="COLLECTOR_RESTARTED")
            )

    async def start(
        self,
        platform: Platform,
        *,
        reauthorize: bool = False,
        ttl: int = 300,
        force_check: bool = False,
    ) -> SessionLease | Scan:
        if not 1 <= ttl <= 300:
            raise ValueError("扫码会话有效期须为 1 到 300 秒")
        if not reauthorize:
            try:
                return await self._sessions.acquire(platform, force=force_check)
            except SessionBlocked as exc:
                if not exc.requires_scan:
                    raise
        async with self._locked(platform) as db:
            row = await db.scalar(
                select(AuthSession).where(
                    AuthSession.platform == platform, AuthSession.state.in_(ACTIVE)
                )
            )
            if row is not None:
                return Scan(row.id, platform, row.expires_at)
            expected = await self._sessions.store.active(platform)
            if expected and expected.state == "VALID" and not reauthorize:
                raise SessionBlocked("STALE")
            row = AuthSession(
                platform=platform,
                state="pending",
                expires_at=datetime.now(UTC) + timedelta(seconds=ttl),
            )
            db.add(row)
            await db.flush()
            scan = Scan(row.id, platform, row.expires_at)
        task = asyncio.create_task(self._run(scan, expected))
        self._tasks[scan.id] = task
        task.add_done_callback(lambda _: self._tasks.pop(scan.id, None))
        return scan

    async def _transition(self, scan: Scan, state: str, error: str | None = None) -> bool:
        async with self._locked(scan.platform) as db:
            return (
                await db.scalar(
                    update(AuthSession)
                    .where(
                        AuthSession.id == scan.id,
                        AuthSession.platform == scan.platform,
                        AuthSession.state.in_(ACTIVE),
                    )
                    .values(state=state, error_code=error)
                    .returning(AuthSession.id)
                )
                is not None
            )

    async def cancel(self, scan: Scan) -> bool:
        if not await self._transition(scan, "cancelled"):
            return False
        self._images.pop(scan.id, None)
        task = self._tasks.get(scan.id)
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return True

    async def lookup(self, session_id: UUID) -> Scan:
        async with self._db.session() as db:
            row = await db.get(AuthSession, session_id)
            if row is None or row.platform not in ("bilibili", "douyin"):
                raise LookupError("授权会话不存在")
            return Scan(
                row.id, "douyin" if row.platform == "douyin" else "bilibili", row.expires_at
            )

    async def revoke(self, platform: Platform) -> None:
        current = await self._sessions.store.active(platform)
        if not await self._sessions.store.commit_auth(platform, current):
            raise SessionBlocked("STALE")
        for session_id, task in list(self._tasks.items()):
            scan = await self.lookup(session_id)
            if scan.platform == platform and await self.status(scan) == "cancelled":
                self._images.pop(session_id, None)
                task.cancel()

    async def status(self, scan: Scan) -> str:
        async with self._locked(scan.platform) as db:
            row = await db.get(AuthSession, scan.id)
            if not row or row.platform != scan.platform:
                raise LookupError("授权会话不存在")
            return row.state

    async def image(self, scan: Scan) -> bytes | None:
        async with self._locked(scan.platform) as db:
            row = await db.get(AuthSession, scan.id)
            if row and row.platform == scan.platform and row.state == "pending":
                return self._images.get(scan.id)
        return None

    async def _run(self, scan: Scan, expected: ActiveCredential | None) -> None:
        def publish(png: bytes | None) -> None:
            if png is None:
                self._images.pop(scan.id, None)
                return
            if not png.startswith(b"\x89PNG\r\n\x1a\n"):
                raise ValueError("二维码图像格式不正确")
            self._images[scan.id] = png

        stage = "SCAN_PAGE"
        try:
            async with asyncio.timeout((scan.expires_at - datetime.now(UTC)).total_seconds()):
                state = await self._adapter.scan(scan.platform, publish)
                self._images.pop(scan.id, None)
                if not await self._transition(scan, "scanned"):
                    return
                stage = "SCAN_VERIFY"
                verdict, nickname = await self._sessions.verify(scan.platform, state)
            if verdict is not Verdict.VALID:
                await self._transition(scan, "failed", "SCAN_" + verdict.value)
                return
            stage = "SCAN_COMMIT"
            if not await self._sessions.store.commit_auth(
                scan.platform, expected, scan_id=scan.id, verified_state=state, nickname=nickname
            ):
                await self._transition(scan, "failed", stage)
        except TimeoutError:
            await self._transition(scan, "expired")
        except asyncio.CancelledError:
            await self._transition(scan, "cancelled")
            raise
        except Exception:
            # 平台异常可能含 Cookie、签名 URL，绝不透传。
            await self._transition(scan, "failed", stage)
        finally:
            self._images.pop(scan.id, None)

    async def close(self) -> None:
        for session_id in list(self._tasks):
            await self.cancel(await self.lookup(session_id))
        tasks = list(self._tasks.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        self._images.clear()
