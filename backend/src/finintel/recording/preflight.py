"""为本地已有场次复核开录条件，不传递媒体地址。"""

from datetime import UTC, datetime

from sqlalchemy import func, select

from finintel.auth.platform_credentials import ActiveCredential
from finintel.auth.platform_sessions import PlatformSessions
from finintel.db.models import Creator, LiveSession, PlatformAccount, RecordingLease, RecordingRun
from finintel.db.session import Database

from .bili import BiliAdapter, BiliPoll, poll_bili
from .lease import Ticket


class PreflightBlocked(RuntimeError):
    """仅包含固定失败码，调用方须放弃本次启动。"""


class ManualStop(PreflightBlocked):
    """停录时只结束进流，完整标签仍交给原进程收尾。"""


async def _target(
    database: Database,
    ticket: Ticket,
    previous: BiliPoll,
    *,
    final: bool = False,
    feeding: bool = False,
) -> PlatformAccount:
    binding = previous.binding
    if (
        not binding
        or binding.creator_id != ticket.creator_id
        or binding.room_id != previous.observation.binding
    ):
        raise PreflightBlocked("BINDING_UNAVAILABLE")
    query = (
        select(PlatformAccount)
        .join(Creator, Creator.id == PlatformAccount.creator_id)
        .join(LiveSession, LiveSession.account_id == PlatformAccount.id)
        .join(RecordingRun, RecordingRun.session_id == LiveSession.id)
        .join(RecordingLease, RecordingLease.session_id == LiveSession.id)
        .where(
            Creator.id == ticket.creator_id,
            Creator.active.is_(True),
            Creator.archived_at.is_(None),
            PlatformAccount.id == binding.account_id,
            PlatformAccount.external_uid == binding.mid,
            PlatformAccount.platform == binding.platform,
            PlatformAccount.archived_at.is_(None),
            PlatformAccount.live_enabled.is_(True),
            PlatformAccount.room_binding_state == "VERIFIED",
            # 持续进流时作品开关也会递增版本。归属、房间、会话和租约仍逐项校验。
            *(
                ()
                if feeding and ticket.trial and not final
                else (PlatformAccount.room_binding_revision == binding.revision,)
            ),
            *(
                (
                    PlatformAccount.web_rid == binding.room_id,
                    LiveSession.external_session_key == binding.provider_room_id,
                )
                if binding.platform == "douyin"
                else (PlatformAccount.room_id == binding.room_id,)
            ),
            LiveSession.id == ticket.session_id,
            LiveSession.room_id == binding.room_id,
            LiveSession.platform_state == "LIVE",
            LiveSession.state == "ACTIVE",
            LiveSession.detected_at <= previous.at,
            LiveSession.ended_at.is_(None),
            RecordingRun.id == ticket.run_id,
            RecordingRun.run_no == ticket.run_no,
            RecordingRun.fence == ticket.fence,
            RecordingRun.state.in_(
                ("STARTING", "RECORDING") if feeding and ticket.trial else ("STARTING",)
            ),
            RecordingRun.ended_at.is_(None),
            RecordingRun.process_info.contains({"synthetic": not ticket.trial}),
            RecordingLease.creator_id == ticket.creator_id,
            RecordingLease.account_id == binding.account_id,
            RecordingLease.owner_id == str(ticket.run_id),
            RecordingLease.fence == ticket.fence,
            RecordingLease.expires_at > func.clock_timestamp(),
        )
    )
    if final:
        # 停用、切换、场次变更或接管尚未提交时，普通快照仍可读到旧值。
        # 对全部关联行做非阻塞共享锁检查，事务在启动前释放。
        query = query.with_for_update(read=True, skip_locked=True)
    async with database.session() as db:
        account = await db.scalar(query)
        if (
            not account
            and feeding
            and ticket.trial
            and await db.scalar(
                select(RecordingRun.id).where(
                    RecordingRun.id == ticket.run_id,
                    RecordingRun.fence == ticket.fence,
                    RecordingRun.state == "STOPPING",
                    RecordingRun.ended_at.is_(None),
                    RecordingRun.process_info.contains({"manual_stop": True}),
                )
            )
        ):
            raise ManualStop("MANUAL_STOP")
    if not account:
        raise PreflightBlocked("TARGET_STALE")
    return account


async def _require_current(sessions: PlatformSessions, previous: BiliPoll) -> ActiveCredential:
    lease = previous.lease
    if not lease or not previous.binding or lease.platform != previous.binding.platform:
        raise PreflightBlocked("LEASE_STALE")
    record = await sessions.store.active(lease.platform)
    if not record or not sessions.current(lease, record):
        raise PreflightBlocked("LEASE_STALE")

    return record


def _check(poll: BiliPoll, now: datetime) -> None:
    if poll.at > now or poll.observation.status != "LIVE":
        raise PreflightBlocked("NOT_LIVE")
    if poll.candidates.status != "READY" or not poll.candidates.at_time(now).items:
        raise PreflightBlocked("MEDIA_UNAVAILABLE")


async def preflight_bili(
    database: Database,
    sessions: PlatformSessions,
    adapter: BiliAdapter,
    ticket: Ticket,
    previous: BiliPoll,
) -> BiliPoll:
    """前后独立短查询，校验期间不持有数据库事务。成功只对本次即时启动有效。"""
    _check(previous, datetime.now(UTC))
    account = await _target(database, ticket, previous)
    await _require_current(sessions, previous)
    current = await poll_bili(
        sessions, adapter, account, datetime.now(UTC), expected_lease=previous.lease
    )
    if current.lease is not previous.lease:
        raise PreflightBlocked("LEASE_STALE")
    await recheck_bili(database, sessions, ticket, previous, current)
    return current


async def recheck_bili(
    database: Database,
    sessions: PlatformSessions,
    ticket: Ticket,
    previous: BiliPoll,
    current: BiliPoll,
) -> None:
    """只复核本地授权、录制目标与两次观测的有效期，不再请求平台。"""
    record = await _require_current(sessions, previous)
    # 授权查询期间可能已经接管。最后一次异步操作必须复核录制代次。
    await _target(database, ticket, previous, final=True)
    if not previous.lease or not sessions.current(previous.lease, record):
        raise PreflightBlocked("LEASE_STALE")
    now = datetime.now(UTC)
    _check(previous, now)
    _check(current, now)
