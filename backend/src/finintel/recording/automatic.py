"""每次新 LIVE 从数据库重建同场重连状态。跨进程排重由 PgLeaseStore 在事务内完成。"""

import asyncio
import logging
import os
import subprocess
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID

from sqlalchemy import select

from finintel.auth.platform_credentials import Platform
from finintel.auth.platform_sessions import PlatformSessions, SessionLease
from finintel.db.models import LiveSession, PlatformAccount, RecordingRun
from finintel.db.session import Database

from .bili_sources import DouyinReflowReader, PlayReader
from .bili_trial import BiliTrial
from .flv_transfer import FlvTransfer
from .lease import LeaseConflict, auth_observation
from .reconcile import recover_real_prefix
from .retirement import recording_is_retired
from .retry import RECOVERABLE_CAPTURE_FAILURES, automatic_retry, capture_identity
from .rolling import StoragePressure
from .route_feedback import HANDOFF_TTL, FlvHandoff, recent_failures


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
        reflow: DouyinReflowReader | None = None,
        defer_archive: bool = False,
    ):
        self.db = db
        self.sessions = sessions
        self.read = read
        self.backup = backup
        self.reflow = reflow
        self.defer_archive = defer_archive
        self.root = root
        self.socket = socket
        self.platform = platform
        self.restart_failed_run = restart_failed_run
        self.recover_interrupted_run = recover_interrupted_run
        self.retry_precheck_run = retry_precheck_run
        self.reflow_hints: dict[UUID, tuple[datetime, str, dict[str, object]]] = {}
        self.connections: dict[UUID, FlvTransfer] = {}
        self.standby: dict[UUID, FlvHandoff] = {}
        self.recheck: Callable[[PlatformAccount, UUID, datetime], Awaitable[None]] | None = None
        self.report_limit: Callable[[PlatformAccount, float | None], Awaitable[None]] | None = None

    def _expire_connection(self, session_id: UUID, transfer: FlvTransfer) -> None:
        if self.connections.get(session_id) is transfer:
            self.connections.pop(session_id)

    def _expire_standby(self, session_id: UUID, run_id: UUID) -> None:
        current = self.standby.get(session_id)
        if current and current.run_id == run_id:
            self.standby.pop(session_id)

    def prime_reflow(
        self, session_id: UUID, payload: dict[str, object], kind: str = "reflow"
    ) -> None:
        """缓存监控刚取得的官方响应；只在内存保留供同场首开复用。"""
        if kind not in ("reflow", "enter", "bili_play_info"):
            raise ValueError("无效直播响应类型")
        now = datetime.now(UTC)
        self.reflow_hints = {
            key: value
            for key, value in self.reflow_hints.items()
            if now - value[0] <= timedelta(seconds=30)
        }
        # 较新的同场官方响应替换旧签名，避免重连时优先使用即将过期的媒体地址。
        self.reflow_hints[session_id] = (now, kind, dict(payload))
        while len(self.reflow_hints) > 32:
            oldest = min(self.reflow_hints, key=lambda key: self.reflow_hints[key][0])
            self.reflow_hints.pop(oldest, None)

    def _reflow_hint(self, session_id: UUID) -> tuple[str, dict[str, object]] | None:
        entry = self.reflow_hints.pop(session_id, None)
        if entry is None:
            return None
        if datetime.now(UTC) - entry[0] > timedelta(seconds=30):
            return None
        return entry[1], entry[2]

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
            # 始终保留最新代次作为续录依据。已删除的目录不再参与文件恢复。
            retired = (
                last is not None
                and last.state == "INTERRUPTED"
                and await recording_is_retired(db, last.id)
            )
            proof = None
            if last and last.process_info.get("stop_reason") == "AUTH_BLOCKED":
                if self.platform != "douyin" or not lease.direct:
                    return
                proof = await auth_observation(db, live, last, identity, lease, lock=False)
                if not proof:
                    return
            prior_route = None
            if last is None or last.process_info.get("input_protocol") == "HLS":
                # 仅从当前账号、长期房间近期已自然封存的 FLV 取流记录提取偏好；
                # 不复用历史媒体地址、签名、租约或其他账号的线路。
                prior_route = await db.scalar(
                    select(RecordingRun)
                    .join(LiveSession, LiveSession.id == RecordingRun.session_id)
                    .where(
                        LiveSession.account_id == row.id,
                        LiveSession.room_id == live.room_id,
                        RecordingRun.state == "STOPPED",
                        RecordingRun.ended_at >= datetime.now(UTC) - timedelta(days=7),
                        RecordingRun.process_info["synthetic"].astext == "false",
                        RecordingRun.process_info["media_started"].astext == "true",
                        RecordingRun.process_info["input_protocol"].astext == "FLV",
                        RecordingRun.process_info["manual_stop"].astext.is_distinct_from("true"),
                    )
                    .order_by(RecordingRun.ended_at.desc())
                    .limit(1)
                )
        route_info = prior_route.process_info if prior_route else {}
        prior_source = route_info.get("connected_media_source", route_info.get("media_source"))
        prior_host = route_info.get("connected_route_key")
        restart = recovery = retry = resume = None
        if last:
            # 上一次对账可能因磁盘压力或事务中断失败。只对最新、已释放的同场运行再次核验。
            info = last.process_info
            if (
                last.state == "INTERRUPTED"
                and not retired
                and last.ended_at
                and datetime.now(UTC) - last.ended_at <= timedelta(minutes=5)
                and info.get("auto_identity") == identity
                and not info.get("manual_stop")
                and not info.get("recovered_video_end_ms")
                and (
                    info.get("stop_reason") == "STORAGE"
                    or info.get("recoverable_failure") in RECOVERABLE_CAPTURE_FAILURES
                )
            ):
                try:
                    await recover_real_prefix(self.db, self.root, session_id, last.id)
                except (
                    LeaseConflict,
                    StoragePressure,
                    OSError,
                    ValueError,
                    TypeError,
                    KeyError,
                    subprocess.SubprocessError,
                ) as exc:
                    logging.getLogger(__name__).warning(
                        "首段待恢复 run=%s error=%s", last.id, type(exc).__name__
                    )
                    return
                async with self.db.session() as db:
                    last = await db.get(RecordingRun, last.id)
                if not last:
                    return
            if self.platform == "bilibili" and last.id == self.restart_failed_run:
                restart = last.id
            elif self.platform == "bilibili" and last.id == self.recover_interrupted_run:
                if retired:
                    return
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
                    auth_recovery=proof,
                    reviewed_redirect=last.id
                    if self.platform == "bilibili" and review == str(last.id)
                    else None,
                    reviewed_douyin=last.id
                    if self.platform == "douyin"
                    and os.getenv("AUTO_RECORD_REVIEW_DOUYIN_RUN") == str(last.id)
                    else None,
                    reviewed_auth=last.id
                    if self.platform == "douyin"
                    and os.getenv("AUTO_RECORD_REVIEW_DOUYIN_AUTH_RUN") == str(last.id)
                    else None,
                )
                if not resume:
                    return
                recovery = resume.anchor
        # 中间的预检失败没有媒体。下一次 HLS 续录仍从上一次真实写入的位置继续。
        anchor = last
        if last and resume and resume.anchor and resume.anchor != last.id:
            async with self.db.session() as db:
                anchor = await db.get(RecordingRun, resume.anchor)
            if (
                not anchor
                or anchor.session_id != session_id
                or anchor.process_info.get("auto_identity") != identity
            ):
                return
        standby = self.standby.pop(session_id, None)
        now = datetime.now(UTC)
        if not resume or not standby or not standby.current(resume.prior_id, identity, now):
            standby = None
        active = BiliTrial(
            session_id,
            self.db,
            self.sessions,
            self.read,
            self.root,
            self.socket,
            backup=self.backup,
            douyin_reflow=self.reflow,
            media_hint=self._reflow_hint(session_id),
            standby=standby,
            failed_routes=recent_failures(last.process_info, now) if last and resume else None,
            preferred_source=prior_source
            if prior_source in ("PLAY_URL", "PLAY_INFO", "DOUYIN")
            else None,
            preferred_host=prior_host
            if isinstance(prior_host, str) and len(prior_host) == 64
            else None,
            recheck=self.recheck,
            report_limit=self.report_limit,
            direct=recovery is None,
            platform=self.platform,
            provider_room_id=live.external_session_key,
            restart_failed_run=restart,
            continue_from=recovery,
            retry_precheck_run=retry,
            auto_identity=identity,
            resume=resume,
            defer_archive=self.defer_archive,
            hls_previous=(
                anchor.process_info["hls_boundary"]
                if anchor
                and resume
                and anchor.process_info.get("input_capture")
                and isinstance(anchor.process_info.get("hls_boundary"), dict)
                else None
            ),
        )
        transfer = self.connections.pop(session_id, None)
        if transfer:
            if resume and recovery == transfer.prior_id and identity == transfer.identity:
                active.incoming = transfer
            else:
                transfer.close()
        try:
            await active(row, lease, session_id)
        finally:
            if transfer and not transfer.timer.cancelled():
                transfer.close()
        if active.outgoing:
            self.connections[session_id] = active.outgoing
            asyncio.get_running_loop().call_at(
                active.outgoing.expires, self._expire_connection, session_id, active.outgoing
            )
        if active.handoff:
            self.standby[session_id] = active.handoff
            asyncio.get_running_loop().call_later(
                HANDOFF_TTL.total_seconds(), self._expire_standby, session_id, active.handoff.run_id
            )
