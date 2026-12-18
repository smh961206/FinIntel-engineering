"""每次新 LIVE 从数据库重建同场重连状态。跨进程排重由 PgLeaseStore 在事务内完成。"""

import os
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionLease
from finintel.db.models import LiveSession, PlatformAccount, RecordingRun
from finintel.db.session import Database

from .bili_sources import PlayReader
from .bili_trial import BiliTrial
from .reconcile import recover_real_prefix
from .retry import automatic_retry, capture_identity


class AutoRecorder:
    def __init__(
        self,
        db: Database,
        sessions: PlatformSessions,
        read: PlayReader,
        root: Path,
        socket: Path,
        platform: Platform,
        restart_failed_run: UUID | None = None,
        recover_interrupted_run: UUID | None = None,
        retry_precheck_run: UUID | None = None,
        *,
        backup: PlayReader | None = None,
    ):
        self.db = db
        self.sessions = sessions
        self.read = read
        self.backup = backup
        self.root = root
        self.socket = socket
        self.platform = platform
        self.restart_failed_run = restart_failed_run
        self.recover_interrupted_run = recover_interrupted_run
        self.retry_precheck_run = retry_precheck_run

    async def __call__(
        self, account: PlatformAccount, lease: SessionLease, session_id: UUID
    ) -> None:
        if account.platform != self.platform or lease.platform != self.platform:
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
            identity = capture_identity(row, live, lease)
            last = await db.scalar(
                select(RecordingRun)
                .where(RecordingRun.session_id == session_id)
                .order_by(RecordingRun.run_no.desc())
                .limit(1)
            )
        restart = recovery = retry = resume = None
        if last:
            if self.platform == "bilibili" and last.id == self.restart_failed_run:
                restart = last.id
            elif self.platform == "bilibili" and last.id == self.recover_interrupted_run:
                recovery = last.id
                await recover_real_prefix(self.db, self.root, session_id, recovery)
            elif (
                self.platform == "bilibili"
                and last.id == self.retry_precheck_run
                and self.recover_interrupted_run
            ):
                retry = last.id
                recovery = self.recover_interrupted_run
            else:
                review = os.getenv("AUTO_RECORD_REVIEW_REDIRECT_RUN")
                resume = automatic_retry(
                    last,
                    identity,
                    datetime.now(UTC),
                    reviewed_redirect=last.id
                    if self.platform == "bilibili" and review == str(last.id)
                    else None,
                    reviewed_douyin=last.id
                    if self.platform == "douyin"
                    and os.getenv("AUTO_RECORD_REVIEW_DOUYIN_RUN") == str(last.id)
                    else None,
                )
                if not resume:
                    return
                recovery = resume.anchor
        active = BiliTrial(
            session_id,
            self.db,
            self.sessions,
            self.read,
            self.root,
            self.socket,
            backup=self.backup,
            direct=recovery is None,
            platform=self.platform,
            provider_room_id=live.external_session_key,
            restart_failed_run=restart,
            continue_from=recovery,
            retry_precheck_run=retry,
            auto_identity=identity,
            resume=resume,
        )
        await active(row, lease, session_id)
