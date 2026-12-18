"""按账号保留当前场次重连状态。跨进程排重由 PgLeaseStore 在事务内完成。"""

from collections.abc import Awaitable, Callable
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionLease
from finintel.db.models import LiveSession, PlatformAccount, RecordingRun
from finintel.db.session import Database

from .bili_trial import BiliTrial
from .reconcile import recover_real_prefix


class AutoRecorder:
    def __init__(
        self,
        db: Database,
        sessions: PlatformSessions,
        read: Callable[[str, bytes], Awaitable[dict[str, object]]],
        root: Path,
        socket: Path,
        platform: Platform,
        restart_failed_run: UUID | None = None,
        recover_interrupted_run: UUID | None = None,
        retry_precheck_run: UUID | None = None,
    ):
        self.db = db
        self.sessions = sessions
        self.read = read
        self.root = root
        self.socket = socket
        self.platform = platform
        self.restart_failed_run = restart_failed_run
        self.recover_interrupted_run = recover_interrupted_run
        self.retry_precheck_run = retry_precheck_run
        self.current: dict[UUID, BiliTrial] = {}

    async def __call__(
        self, account: PlatformAccount, lease: SessionLease, session_id: UUID
    ) -> None:
        if account.platform != self.platform or lease.platform != self.platform:
            return
        active = self.current.get(account.id)
        if active and active.scope == session_id and active.used:
            return
        # 抖音首轮 reflow 可能刚更新绑定与版本。使用提交后的快照。
        async with self.db.session() as db:
            row = await db.get(PlatformAccount, account.id)
            live = await db.get(LiveSession, session_id)
            if (
                not row
                or not live
                or live.account_id != row.id
                or live.ended_at
                or live.state != "ACTIVE"
                or row.archived_at
                or not row.live_enabled
                or row.platform != self.platform
                or row.room_binding_state != "VERIFIED"
                or live.platform_state != "LIVE"
                or live.room_id != (row.web_rid if self.platform == "douyin" else row.room_id)
            ):
                return
            restart = recovery = retry = None
            if not active or active.scope != session_id:
                prior = await db.scalar(
                    select(RecordingRun.id)
                    .where(RecordingRun.session_id == session_id)
                    .order_by(RecordingRun.run_no.desc())
                    .limit(1)
                )
                restart = (
                    prior
                    if self.platform == "bilibili" and prior == self.restart_failed_run
                    else None
                )
                recovery = (
                    prior
                    if self.platform == "bilibili" and prior == self.recover_interrupted_run
                    else None
                )
                if (
                    prior
                    and self.platform == "bilibili"
                    and prior == self.retry_precheck_run
                    and self.recover_interrupted_run
                ):
                    retry = prior
                    recovery = self.recover_interrupted_run
                if prior and not restart and not recovery:
                    return
        if not active or active.scope != session_id:
            if recovery and not retry:
                await recover_real_prefix(self.db, self.root, session_id, recovery)
            active = BiliTrial(
                session_id,
                self.db,
                self.sessions,
                self.read,
                self.root,
                self.socket,
                direct=recovery is None,
                platform=self.platform,
                provider_room_id=live.external_session_key,
                restart_failed_run=restart,
                continue_from=recovery,
                retry_precheck_run=retry,
            )
            self.current[account.id] = active
        await active(row, lease, session_id)
