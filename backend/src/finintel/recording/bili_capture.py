"""对已匹配的 B 站合成场次演练两次观测和启动前复核。仅输入本地 TS 字节。"""

import asyncio
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_sessions import PlatformSessions
from finintel.db.models import LiveSession, PlatformAccount
from finintel.db.session import Database

from .bili import BiliAdapter
from .lease import PgLeaseStore, Ticket
from .monitor import observe_bili_account
from .preflight import PreflightBlocked, preflight_bili, recheck_bili
from .session import Session
from .supervisor import Capture, FeedGuard, RecorderSupervisor


async def capture_bili_fixture(
    database: Database,
    sessions: PlatformSessions,
    adapter: BiliAdapter,
    root: Path,
    session: Session,
    creator_id: UUID,
    source: bytes,
    *,
    start_ms: int,
    resume: bool = False,
) -> Capture:
    """首次观测用于筛选，录制租约内再次确认。两次均不传递媒体 URL。"""
    session.begin_run(resume=resume)
    # 首次轮询也只能访问该场次当前绑定的账号，不接受另传的目标账号。
    async with database.session() as db:
        account_id = await db.scalar(
            select(LiveSession.account_id)
            .join(PlatformAccount, PlatformAccount.id == LiveSession.account_id)
            .where(
                LiveSession.id == session.session_id,
                LiveSession.creator_id == creator_id,
                LiveSession.state == "ACTIVE",
                LiveSession.platform_state == "LIVE",
                LiveSession.ended_at.is_(None),
                LiveSession.room_id == PlatformAccount.room_id,
                PlatformAccount.creator_id == creator_id,
            )
        )
    if not account_id:
        raise PreflightBlocked("SESSION_UNAVAILABLE")
    previous = await observe_bili_account(
        database, sessions, adapter, account_id, datetime.now(UTC)
    )
    if (
        previous.at < session.observed_at
        or previous.observation.status != "LIVE"
        or previous.candidates.status != "READY"
    ):
        raise PreflightBlocked("INITIAL_CHECK_FAILED")

    async def verify(ticket: Ticket) -> FeedGuard:
        try:
            # 录制租约为 30 秒，预留失败收尾时间。最终仍核对数据库时钟。
            async with asyncio.timeout(25):
                current = await preflight_bili(database, sessions, adapter, ticket, previous)
        except TimeoutError:
            raise PreflightBlocked("START_CHECK_TIMEOUT") from None

        async def before_feed() -> None:
            await recheck_bili(database, sessions, ticket, previous, current)

        return before_feed

    supervisor = RecorderSupervisor(root, PgLeaseStore(database))
    return await supervisor.capture(
        session, creator_id, source, start_ms=start_ms, resume=resume, before_start=verify
    )
