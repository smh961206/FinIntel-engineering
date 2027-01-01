"""录制短事务。外层必须持有传给 FFmpeg 的同一平台账号排他锁。"""

import asyncio
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, Protocol
from uuid import UUID, uuid4

from sqlalchemy import func, or_, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.exc import OperationalError
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.auth.platform_sessions import SessionLease
from finintel.db.models import (
    Creator,
    LiveSession,
    MediaArtifact,
    MediaBlob,
    MediaSegment,
    MonitorCursor,
    PlatformAccount,
    PlatformCredential,
    RecordingGap,
    RecordingLease,
    RecordingRun,
    ResourceRevision,
)
from finintel.db.session import Database
from finintel.runtime.events import DomainEventWriter
from finintel.runtime.models import EventTopic

from .retirement import recording_is_retired
from .retry import AuthRecovery, AutoRetry, automatic_retry, capture_identity


async def auth_observation(
    db: AsyncSession,
    live: LiveSession,
    run: RecordingRun,
    identity: str,
    lease: SessionLease | None,
    *,
    lock: bool,
) -> AuthRecovery | None:
    """只有同一凭据重新通过授权且之后直接探测到原场，才可接续。"""
    if (
        not lease
        or lease.platform != "douyin"
        or not lease.direct
        or not lease.issued <= time.monotonic() < lease.deadline
    ):
        return None
    statement = (
        select(PlatformAccount, PlatformCredential.checked_at, MonitorCursor)
        .select_from(PlatformAccount)
        .join(PlatformCredential, PlatformCredential.platform == PlatformAccount.platform)
        .join(MonitorCursor, MonitorCursor.account_id == PlatformAccount.id)
        .where(
            PlatformAccount.id == live.account_id,
            PlatformAccount.creator_id == live.creator_id,
            PlatformAccount.platform == "douyin",
            PlatformAccount.archived_at.is_(None),
            PlatformAccount.live_enabled.is_(True),
            PlatformAccount.room_binding_state == "VERIFIED",
            PlatformAccount.web_rid == live.room_id,
            PlatformCredential.id == lease.credential_id,
            PlatformCredential.revoked_at.is_(None),
            PlatformCredential.state == "VALID",
            MonitorCursor.kind == "live",
            MonitorCursor.state == "LIVE",
        )
    )
    if lock:
        statement = statement.with_for_update(
            read=True, skip_locked=True, of=(PlatformAccount, MonitorCursor)
        )
    result = (await db.execute(statement)).one_or_none()
    if result is None or await recording_is_retired(db, run.id):
        return None
    account, checked, cursor = result
    data = cursor.cursor_data
    observed = cursor.last_success_at
    if (
        not checked
        or not observed
        or live.ended_at
        or run.session_id != live.id
        or not live.external_session_key
        or not live.room_id
        or data.get("session_id") != str(live.id)
        or type(data.get("revision")) is not int
        or data.get("revision") != account.room_binding_revision
        or data.get("provider_room_id") != live.external_session_key
        or data.get("reason") is not None
        or type(data.get("errors")) is not int
        or data.get("errors") != 0
        or data.get("limited_until") is not None
        or data.get("direct_credential")
        != {"id": str(lease.credential_id), "checked_at": checked.isoformat()}
        or capture_identity(account, live, lease) != identity
    ):
        return None
    started = data.get("probe_started_at")
    if not isinstance(started, str):
        return None
    try:
        return AuthRecovery(checked, datetime.fromisoformat(started), observed, lease)
    except ValueError:
        return None


class LeaseConflict(RuntimeError):
    """旧进程、租约或场次不允许本轮接管。"""


class RecordingLockBusy(LeaseConflict):
    """录制文件锁仍在使用，未进入解码或登记，允许下轮重新核验。"""


class RecordingDatabaseBusy(RuntimeError):
    """录制短事务因数据库争用连续回滚，不能继续以旧租约写入。"""


def _transaction_aborted(exc: OperationalError) -> bool:
    # 不重放断连、提交结果未知或人工取消的写入。57014 同时涵盖用户取消和语句超时。
    code = getattr(exc.orig, "sqlstate", None)
    return not exc.connection_invalidated and (
        code in ("40001", "40P01", "55P03")
        or (
            code == "57014"
            and getattr(getattr(exc.orig, "diag", None), "message_primary", None)
            == "canceling statement due to statement timeout"
        )
    )


@dataclass(frozen=True, slots=True)
class Ticket:
    creator_id: UUID
    session_id: UUID
    run_id: UUID
    run_no: int
    fence: int
    trial: bool = False


class LeaseStore(Protocol):
    async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket: ...

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class Video:
    name: str
    digest: str
    size: int
    start_ms: int
    end_ms: int


def matching_video_end(recorded: object, expected: object) -> bool:
    """空值相等、布尔和浮点数值相等均不能证明录像终点一致。"""
    return type(recorded) is int and recorded > 0 and type(expected) is int and recorded == expected


# 首个 MKV 尚未封存时，人工恢复使用独立文件，保留原 video-000000.mkv。
TS_VIDEO = "video-999999.mkv"


async def _register_video(
    db: AsyncSession,
    ticket: Ticket,
    items: tuple[Video, ...],
    now: datetime,
    *,
    registered: int = 0,
    from_spool: bool = False,
) -> None:
    live = await db.get(LiveSession, ticket.session_id)
    if not live or live.creator_id != ticket.creator_id:
        raise LeaseConflict("缺少录制场次")
    for seq, video in enumerate(items[registered:], start=registered):
        expected = TS_VIDEO if from_spool and seq == 0 else f"video-{seq:06d}.mkv"
        if video.name not in (expected, f"recovered-tail-{seq:06d}.mkv"):
            raise ValueError("封存片序号不匹配")
        await db.execute(
            insert(MediaBlob)
            .values(
                sha256=video.digest,
                relative_path=f"{ticket.run_id.hex}/{video.name}",
                size_bytes=video.size,
                mime_type="video/x-matroska",
                state="ready",
                sealed_at=now,
            )
            .on_conflict_do_nothing()
        )
        blob = await db.scalar(
            select(MediaBlob)
            .where(
                MediaBlob.sha256 == video.digest,
                MediaBlob.state == "ready",
                MediaBlob.deleted_at.is_(None),
            )
            .with_for_update()
        )
        if not blob or blob.size_bytes != video.size or blob.mime_type != "video/x-matroska":
            raise ValueError("封存录像摘要冲突")
        artifact = MediaArtifact(
            content_id=live.content_id,
            blob_id=blob.id,
            kind="video",
            part_no=1,
            duration_ms=video.end_ms - video.start_ms,
            retention_class="seven_days",
        )
        db.add(artifact)
        await db.flush()
        db.add(
            MediaSegment(
                run_id=ticket.run_id,
                artifact_id=artifact.id,
                track="video",
                sequence_no=seq,
                start_ms=video.start_ms,
                end_ms=video.end_ms,
                precision="PTS",
                source_pts={
                    "source": "ffmpeg_segment_csv",
                    "run_start_ms": video.start_ms - items[0].start_ms,
                    "run_end_ms": video.end_ms - items[0].start_ms,
                },
            )
        )


async def register_capture(
    db: AsyncSession,
    ticket: Ticket,
    videos: tuple[Video, ...],
    gaps: list[dict[str, Any]],
    now: datetime,
    *,
    from_spool: bool = False,
) -> None:
    if not videos:
        raise ValueError("缺少封存录像")
    await _register_video(db, ticket, videos, now, from_spool=from_spool)
    for gap in gaps:
        db.add(RecordingGap(session_id=ticket.session_id, **gap))


async def _sealed_end(db: AsyncSession, session_id: UUID) -> int | None:
    """失败的短录制没有可信尾片。最新可恢复运行元数据损坏时禁止退回更早位置。"""
    last = await db.scalar(
        select(RecordingRun)
        .where(
            RecordingRun.session_id == session_id,
            RecordingRun.state.in_(("RECONNECT_WAIT", "INTERRUPTED")),
        )
        .order_by(RecordingRun.run_no.desc())
        .limit(1)
    )
    if last is None:
        return None
    info = last.process_info
    end = info.get("last_end_ms")
    batches = info.get("audio_batches")
    if (
        info.get("synthetic") is not True
        or type(batches) is not int
        or batches <= 0
        or type(end) is not int
        or end <= 0
    ):
        raise LeaseConflict("无可信封存终点")
    return end


class PgLeaseStore:
    """每平台账号保留租约行，释放只缩短到期时间，接管递增 fence。"""

    def __init__(
        self,
        database: Database,
        *,
        rejected_preflight: UUID | None = None,
        reviewed_run: UUID | None = None,
        continue_from: UUID | None = None,
        restart_failed_run: UUID | None = None,
        retry_precheck_run: UUID | None = None,
        auto_identity: str | None = None,
        resume: AutoRetry | None = None,
        defer_archive: bool = False,
    ) -> None:
        self.rejected_preflight = rejected_preflight
        self.continue_from = continue_from
        self.reviewed_run = reviewed_run
        self.restart_failed_run = restart_failed_run
        self.retry_precheck_run = retry_precheck_run
        self.auto_identity = auto_identity
        self.resume = resume
        self.defer_archive = defer_archive
        self.database = database
        self.ttl = timedelta(seconds=30)

    async def _continued_end(self, db: AsyncSession, session_id: UUID) -> tuple[int, datetime]:
        prior = await db.scalar(
            select(RecordingRun)
            .where(RecordingRun.session_id == session_id)
            .order_by(RecordingRun.run_no.desc())
            .limit(1)
        )
        if self.resume and prior and self.resume.prior_id != self.continue_from:
            if prior.id != self.resume.prior_id or not self.continue_from:
                raise LeaseConflict("启动故障已有后继运行")
            prior = await db.get(RecordingRun, self.continue_from)
        if self.retry_precheck_run:
            if (
                not prior
                or prior.id != self.retry_precheck_run
                or prior.state != "FAILED"
                or not prior.ended_at
                or prior.process_info.get("synthetic") is not False
                or prior.process_info.get("continuous") is not True
                or prior.process_info.get("stop_reason") != "PRECHECK"
                or prior.process_info.get("media_requested") is not True
                or prior.process_info.get("continued_from") != str(self.continue_from)
                or any(
                    key in prior.process_info
                    for key in (
                        "pid",
                        "media_started",
                        "manifest",
                        "pending_final_sha256",
                        "manual_stop",
                        "retry_precheck_run",
                        "error_code",
                    )
                )
            ):
                raise LeaseConflict("复核启动失败的授权不适用或已使用")
            previous_run = await db.get(RecordingRun, self.continue_from)
            if (
                not previous_run
                or previous_run.session_id != session_id
                or previous_run.run_no + 1 != prior.run_no
            ):
                raise LeaseConflict("复核前的可信录像不匹配")
            prior = previous_run
        if (
            not prior
            or prior.id != self.continue_from
            or not prior.ended_at
            or prior.process_info.get("synthetic") is not False
        ):
            raise LeaseConflict("必须从本场最近的真实封存运行继续")
        deferred = prior.process_info.get("deferred_archive")
        if deferred is not None:
            from .input_reservation import valid_reservation

            if prior.state != "STOPPED" or not valid_reservation(prior.process_info, deferred):
                raise LeaseConflict("待封存录像预约终点不符")
            return deferred["end_ms"], prior.ended_at
        recovered = prior.state == "INTERRUPTED" and prior.process_info.get(
            "recovered_video_end_ms"
        )
        if not recovered and (
            prior.state != "STOPPED" or prior.process_info.get("manifest") != "manifest.json"
        ):
            raise LeaseConflict("必须从本场最近的真实封存运行继续")
        end = await db.scalar(
            select(func.max(MediaSegment.end_ms)).where(
                MediaSegment.run_id == prior.id, MediaSegment.track == "video"
            )
        )
        if end is None or not matching_video_end(
            end, recovered or prior.process_info.get("last_end_ms")
        ):
            raise LeaseConflict("录像登记终点不一致")
        if recovered:
            live = await db.get(LiveSession, session_id)
            if not live:
                raise LeaseConflict("缺少恢复场次")
            # 恢复前缀可能早于停录时间，按会话原点估算缺失区间。
            return end, live.clock_origin_at + timedelta(milliseconds=end)
        return end, prior.ended_at

    async def continuation(self, session_id: UUID) -> tuple[int, int]:
        async with self.database.session() as db:
            end, ended = await self._continued_end(db, session_id)
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            return end, end + max(0, (now - ended) // timedelta(milliseconds=1))

    async def reserve_deferred(self, ticket: Ticket, reservation: dict[str, Any]) -> bool:
        """仅自动续录的真实已关闭输入可以预约旧运行封存边界。"""
        from .input_reservation import INPUT_KIND, input_boundary

        if not self.defer_archive:
            return False
        async with self.database.session() as db:
            run = await db.get(RecordingRun, ticket.run_id)
            if (
                not run
                or run.process_info.get("stop_reason")
                not in ("STREAM_ENDED", "NETWORK", "TIMEOUT", "STATUS_STALE", "AUTH_UNKNOWN")
                or run.process_info.get("manual_stop")
            ):
                return False
            if reservation.get("kind") == INPUT_KIND:
                if reservation.get("input") != run.process_info.get("input_capture"):
                    raise LeaseConflict("原件预约与本代输入证据不符")
                try:
                    reservation = input_boundary(run.process_info)
                except ValueError:
                    # 没有可信时间轴不能猜测后继位置，保留同步核验路径。
                    return False
        # 失效 fence、过期租约或证据冲突必须立即停止，不以旧代执行耗时恢复。
        await self.update(
            ticket,
            {"deferred_archive": reservation, "media_validation_state": "PENDING"},
            terminal="STOPPED",
        )
        return True

    async def _failed_restart_origin(self, db: AsyncSession, live: LiveSession) -> datetime:
        prior = await db.get(RecordingRun, self.restart_failed_run)
        if (
            not prior
            or prior.session_id != live.id
            or prior.run_no != 1
            or prior.state != "FAILED"
            or not prior.ended_at
            or prior.process_info.get("synthetic") is not False
            or prior.process_info.get("continuous") is not True
            or prior.process_info.get("media_started") is not True
            or prior.process_info.get("stop_reason") != "FAILURE"
            or any(
                key in prior.process_info
                for key in ("manifest", "pending_final_sha256", "audio_batches", "manual_stop")
            )
            or await db.scalar(
                select(RecordingRun.id)
                .where(RecordingRun.session_id == live.id, RecordingRun.run_no > 1)
                .limit(1)
            )
            or await db.scalar(
                select(MediaSegment.id).where(MediaSegment.run_id == prior.id).limit(1)
            )
            or await db.scalar(
                select(PlatformAccount.platform).where(PlatformAccount.id == live.account_id)
            )
            != "bilibili"
        ):
            raise LeaseConflict("本场首次失败重录授权不适用或已消费")
        return live.clock_origin_at

    async def failed_restart_offset(self, session_id: UUID) -> int:
        async with self.database.session() as db:
            live = await db.get(LiveSession, session_id)
            if not live:
                raise LeaseConflict("缺少本场会话")
            origin = (
                live.clock_origin_at if self.resume else await self._failed_restart_origin(db, live)
            )
            now: datetime = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            return max(0, (now - origin) // timedelta(milliseconds=1))

    async def lock_scope(self, creator_id: UUID, session_id: UUID) -> UUID:
        async with self.database.session() as db:
            account_id = await db.scalar(
                select(LiveSession.account_id).where(
                    LiveSession.id == session_id,
                    LiveSession.creator_id == creator_id,
                )
            )
            if account_id is None:
                raise LeaseConflict("录制场次归属不符")
            return account_id

    async def recovery_point(self, creator_id: UUID, session_id: UUID) -> int | None:
        """只读合成场次的最后可恢复偏移。接管时仍须重新检查文件锁、租约和起点。"""
        async with self.database.session() as db:
            live = await db.get(LiveSession, session_id)
            if not live or live.creator_id != creator_id:
                raise LeaseConflict("恢复场次归属不符")
            active = await db.scalar(
                select(
                    or_(
                        select(RecordingLease.id)
                        .where(
                            RecordingLease.account_id == live.account_id,
                            RecordingLease.expires_at > func.clock_timestamp(),
                        )
                        .exists(),
                        select(RecordingRun.id)
                        .join(LiveSession, LiveSession.id == RecordingRun.session_id)
                        .where(
                            LiveSession.account_id == live.account_id,
                            RecordingRun.ended_at.is_(None),
                        )
                        .exists(),
                    ),
                )
            )
            if active:
                raise LeaseConflict("上个录制租约仍有效或尚未对账")
            return await _sealed_end(db, session_id)

    async def acquire(self, creator_id: UUID, session_id: UUID, info: dict[str, Any]) -> Ticket:
        async with self.database.session() as db, db.begin():
            creator = await db.get(Creator, creator_id, with_for_update=True)
            live = await db.get(LiveSession, session_id, with_for_update=True)
            if (
                not creator
                or not creator.active
                or creator.archived_at
                or not live
                or live.creator_id != creator_id
                or live.state != "ACTIVE"
                or live.platform_state != "LIVE"
            ):
                raise LeaseConflict("博主或直播场次不可录制")
            if info.get("lock_account_id") is not None and info["lock_account_id"] != str(
                live.account_id
            ):
                raise LeaseConflict("录制锁账号不匹配")
            if await db.scalar(
                select(RecordingRun.id).where(
                    RecordingRun.session_id == session_id,
                    RecordingRun.process_info.contains({"manual_stop": True}),
                )
            ):
                raise LeaseConflict("用户已停止本场录制")
            lease = await db.scalar(
                select(RecordingLease)
                .where(RecordingLease.account_id == live.account_id)
                .with_for_update()
            )
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            if lease and lease.expires_at > now:
                raise LeaseConflict("上个录制租约仍有效")
            if await db.scalar(
                select(RecordingRun.id)
                .join(LiveSession, LiveSession.id == RecordingRun.session_id)
                .where(LiveSession.account_id == live.account_id, RecordingRun.ended_at.is_(None))
                .limit(1)
            ):
                raise LeaseConflict("旧录制尚未对账")
            previous: int | None
            if self.auto_identity:
                if info.get("synthetic") is not False or info.get("continuous") is not True:
                    raise LeaseConflict("常态录制类型不符")
                info = {**info, "auto_identity": self.auto_identity, "reconnect_attempt": 0}
                platform = await db.scalar(
                    select(PlatformAccount.platform).where(PlatformAccount.id == live.account_id)
                )
                if platform == "bilibili":
                    info["retry_policy"] = "bili_incident_v1"
                elif platform == "douyin":
                    info["retry_policy"] = "douyin_enter_v1"
            if self.resume:
                last = await db.scalar(
                    select(RecordingRun)
                    .where(RecordingRun.session_id == session_id)
                    .order_by(RecordingRun.run_no.desc())
                    .limit(1)
                    .with_for_update()
                )
                if (
                    not self.auto_identity
                    or not last
                    or self.restart_failed_run
                    or self.retry_precheck_run
                    or self.reviewed_run
                    or self.rejected_preflight
                    or self.continue_from != self.resume.anchor
                    or automatic_retry(
                        last,
                        self.auto_identity,
                        now,
                        reviewed_redirect=self.resume.reviewed_redirect,
                        reviewed_douyin=self.resume.reviewed_douyin,
                        reviewed_auth=self.resume.reviewed_auth,
                        auth_recovery=self.resume.auth_recovery,
                    )
                    != self.resume
                ):
                    raise LeaseConflict("常态录制恢复依据已变化")
                if self.resume.auth_recovery:
                    proof = await auth_observation(
                        db,
                        live,
                        last,
                        self.auto_identity,
                        self.resume.auth_recovery.lease,
                        lock=True,
                    )
                    now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
                    if (
                        not proof
                        or proof != self.resume.auth_recovery
                        or not last.ended_at
                        or not proof.valid(last.ended_at, now)
                        or info.get("gap_reason") != "DISCONNECT"
                        or info.get("gap_precision") != "WALL_CLOCK_ESTIMATE"
                    ):
                        raise LeaseConflict("授权或同场直播观测已变化")
                    info["auth_recovery"] = proof.times()
                info["reconnect_attempt"] = self.resume.attempt
                if self.resume.reviewed_redirect:
                    if info.get("retry_policy") != "bili_incident_v1":
                        raise LeaseConflict("媒体跳转复核仅限 B 站")
                    info["reviewed_redirect_run"] = str(last.id)
                elif self.resume.reviewed_douyin:
                    if info.get("retry_policy") != "douyin_enter_v1":
                        raise LeaseConflict("抖音首录复核不能用于其他平台")
                    if self.resume.anchor:
                        info["reviewed_spool_run"] = str(last.id)
                    elif last.process_info.get("media_failure") == "REDIRECT_REJECTED":
                        info["reviewed_redirect_run"] = str(last.id)
                    else:
                        info["restart_failed_run"] = str(last.id)
                elif self.resume.reviewed_auth:
                    if info.get("retry_policy") != "douyin_enter_v1":
                        raise LeaseConflict("抖音身份恢复复核仅限抖音")
                    info["reviewed_auth_run"] = str(last.id)
                    info["retry_since"] = self.resume.since.isoformat()
                    if last.state == "FAILED":
                        info["network_retry_run"] = str(last.id)
                else:
                    info["retry_since"] = self.resume.since.isoformat()
                    if last.state == "FAILED":
                        info["network_retry_run"] = str(last.id)
            if self.resume and not self.continue_from:
                if (info.get("gap_reason"), info.get("gap_precision")) not in (
                    (None, None),
                    # 已登记的旧运行可能带有首录前墙钟暂停；保留读取兼容。
                    ("CAPTURE_PAUSE", "WALL_CLOCK_ESTIMATE"),
                ) or await db.scalar(
                    select(MediaSegment.id)
                    .join(RecordingRun, RecordingRun.id == MediaSegment.run_id)
                    .where(RecordingRun.session_id == session_id)
                    .limit(1)
                ):
                    raise LeaseConflict("首次取流故障不得越过已有录像")
                previous = (
                    0
                    if info.get("gap_reason") == "CAPTURE_PAUSE"
                    and info.get("gap_precision") == "WALL_CLOCK_ESTIMATE"
                    else None
                )
            elif self.restart_failed_run:
                if (
                    self.continue_from
                    or self.reviewed_run
                    or self.rejected_preflight
                    or info.get("synthetic") is not False
                    or info.get("continuous") is not True
                    or info.get("gap_reason") != "CAPTURE_PAUSE"
                    or info.get("gap_precision") != "WALL_CLOCK_ESTIMATE"
                ):
                    raise LeaseConflict("失败重录授权冲突")
                origin = await self._failed_restart_origin(db, live)
                start = info.get("start_ms")
                if type(start) is not int or not 0 < start <= (now - origin) // timedelta(
                    milliseconds=1
                ):
                    raise LeaseConflict("重录时间偏移无效")
                previous = 0
                info = {**info, "restart_failed_run": str(self.restart_failed_run)}
            elif self.continue_from:
                if (
                    self.reviewed_run
                    or self.rejected_preflight
                    or info.get("synthetic") is not False
                ):
                    raise LeaseConflict("持续录制授权冲突")
                previous, _ = await self._continued_end(db, session_id)
                info = {**info, "continued_from": str(self.continue_from)}
                if self.retry_precheck_run:
                    info = {**info, "retry_precheck_run": str(self.retry_precheck_run)}
            else:
                previous = await _sealed_end(db, session_id)
            claimed = info.get("previous_end_ms")
            start = info.get("start_ms")
            if claimed != previous or (claimed is not None and type(claimed) is not int):
                raise LeaseConflict("会话封存位置已变化，须先恢复时间轴")
            if type(start) is not int or (previous is None and start != 0):
                raise LeaseConflict("无可信封存位置时必须从零开始")
            if previous is not None and start < previous:
                raise LeaseConflict("会话起点早于上次封存位置")
            number = await db.scalar(
                select(func.max(RecordingRun.run_no)).where(RecordingRun.session_id == session_id)
            )
            trial = info.get("synthetic") is False
            if trial and self.reviewed_run:
                # 一次人工复核仅适用于指定场次最后一条已结束、从未启动媒体进程的旧失败。
                denied = await db.get(RecordingRun, self.reviewed_run, with_for_update=True)
                if (
                    self.rejected_preflight
                    or not denied
                    or denied.session_id != session_id
                    or denied.run_no != number
                    or denied.state != "FAILED"
                    or not denied.ended_at
                    or denied.process_info.get("synthetic") is not False
                    or denied.process_info.get("media_requested") is not True
                    or (
                        info.get("continuous") is True
                        and denied.process_info.get("continuous") is not True
                    )
                    or any(
                        k in denied.process_info
                        for k in ("reviewed_run", "pid", "media_started", "manifest")
                    )
                    or previous is not None
                ):
                    raise LeaseConflict("复核授权不适用或已使用")
                info = {**info, "reviewed_run": str(denied.id)}
            elif (
                trial
                and number
                and not self.continue_from
                and not self.restart_failed_run
                and not self.resume
            ):
                # 仅允许显式核对过、从未交付媒体请求的首次预检失败。禁止自动重试。
                rejected = (
                    await db.get(RecordingRun, self.rejected_preflight)
                    if self.rejected_preflight and number == 1
                    else None
                )
                if (
                    not rejected
                    or rejected.session_id != session_id
                    or rejected.state != "FAILED"
                    or not rejected.ended_at
                    or rejected.process_info.get("synthetic") is not False
                    or any(
                        key in rejected.process_info
                        for key in ("media_requested", "pid", "media_started", "manifest")
                    )
                ):
                    raise LeaseConflict("该场次已使用试录机会")
            if not lease:
                lease = RecordingLease(creator_id=creator_id, account_id=live.account_id, fence=0)
                db.add(lease)
            ticket = Ticket(
                creator_id, session_id, uuid4(), (number or 0) + 1, lease.fence + 1, trial
            )
            lease.session_id = session_id
            lease.fence = ticket.fence
            lease.owner_id = str(ticket.run_id)
            lease.heartbeat_at = now
            lease.expires_at = now + self.ttl
            db.add(
                RecordingRun(
                    id=ticket.run_id,
                    session_id=session_id,
                    run_no=ticket.run_no,
                    fence=ticket.fence,
                    state="STARTING",
                    started_at=now,
                    process_info=info,
                )
            )
        return ticket

    async def update(
        self, ticket: Ticket, info: dict[str, Any], *, terminal: str | None = None
    ) -> None:
        # 每次重入都是新事务，重新锁定、读数据库时钟并复核 owner、fence 和有效期。
        for attempt in range(2):
            try:
                await self._update_once(ticket, info, terminal, retry=attempt > 0)
                return
            except OperationalError as exc:
                if not _transaction_aborted(exc):
                    raise
                if attempt:
                    raise RecordingDatabaseBusy from exc
                await asyncio.sleep(0.05)

    async def _update_once(
        self, ticket: Ticket, info: dict[str, Any], terminal: str | None, *, retry: bool
    ) -> None:
        async with self.database.session() as db, db.begin():
            # 默认语句时限 15 秒，租约 30 秒。第二次争用不能再等满 15 秒。
            # 仅收紧本事务的时限，保留更短的数据库配置。
            if retry and self.database.settings.statement_timeout_ms > 2000:
                await db.execute(text("SET LOCAL statement_timeout = '2000ms'"))
            lease = await db.scalar(
                select(RecordingLease)
                .where(
                    RecordingLease.session_id == ticket.session_id,
                    RecordingLease.creator_id == ticket.creator_id,
                )
                .with_for_update()
            )
            run = await db.get(RecordingRun, ticket.run_id, with_for_update=True)
            now = (await db.execute(select(func.clock_timestamp()))).scalar_one()
            if (
                not lease
                or lease.fence != ticket.fence
                or lease.expires_at <= now
                or lease.owner_id != str(ticket.run_id)
                or lease.session_id != ticket.session_id
                or not run
                or run.ended_at is not None
                or run.fence != ticket.fence
                or run.session_id != ticket.session_id
                or run.run_no != ticket.run_no
            ):
                raise LeaseConflict("录制租约已失效")
            lease.heartbeat_at = now
            lease.expires_at = now if terminal else now + self.ttl
            info = dict(info)
            videos = info.pop("videos", ())
            previous_state = run.state
            deferred = info.get("deferred_archive")
            if deferred is not None:
                from .input_reservation import valid_reservation

                if (
                    set(info) != {"deferred_archive", "media_validation_state"}
                    or info.get("media_validation_state") != "PENDING"
                    or videos
                    or run.process_info.get("synthetic") is not False
                    or not valid_reservation(run.process_info, deferred)
                ):
                    raise LeaseConflict("异步封存预约证据不符")
            if deferred is not None and (
                not self.defer_archive
                or terminal != "STOPPED"
                or not ticket.trial
                or not isinstance(deferred, dict)
                or run.process_info.get("manual_stop")
                or not run.process_info.get("auto_identity")
                or run.process_info.get("continuous") is not True
                or run.process_info.get("stop_reason")
                not in ("STREAM_ENDED", "NETWORK", "TIMEOUT", "STATUS_STALE", "AUTH_UNKNOWN")
            ):
                raise LeaseConflict("异步封存预约不适用")
            run.process_info = {**run.process_info, **info}
            if (
                terminal == "FAILED"
                and run.process_info.get("manual_stop")
                and not run.process_info.get("pid")
                and not run.process_info.get("input_capture")
                and not run.process_info.get("input_checkpoint")
            ):
                # 用户取消尚未启动 FFmpeg 的录制，没有媒体需要封存。
                terminal = "STOPPED"
            elif deferred is None and (
                terminal == "RECONNECT_WAIT" or (ticket.trial and terminal == "STOPPED")
            ):
                await register_capture(db, ticket, videos, info.get("gaps", []), now)
                run.process_info = {
                    k: v
                    for k, v in run.process_info.items()
                    if k not in ("pending_final_sha256", "sealed_videos")
                }
            if terminal:
                run.ended_at = now
                run.state = (
                    "INTERRUPTED"
                    if terminal == "FAILED"
                    and (
                        run.process_info.get("audio_batches")
                        or (
                            run.process_info.get("auto_identity")
                            and run.process_info.get("hls_tail")
                        )
                        or (
                            run.process_info.get("auto_identity")
                            and run.process_info.get("media_validation_state") == "PENDING"
                        )
                        or run.process_info.get("input_capture")
                        or run.process_info.get("input_checkpoint")
                    )
                    else terminal
                )
                if ticket.trial:
                    version = await db.get(
                        ResourceRevision,
                        ("live_session", str(ticket.session_id)),
                        with_for_update=True,
                    )
                    if version:
                        version.revision += 1
                        version.updated_at = now
                    await DomainEventWriter().append(
                        db,
                        topic=EventTopic.LIVE_RECORDING_UPDATED,
                        object_id=ticket.session_id,
                        payload={
                            "session_id": ticket.session_id,
                            "recording_state": run.state,
                            "session_state": await db.scalar(
                                select(LiveSession.state).where(LiveSession.id == ticket.session_id)
                            ),
                            "recorded_ms": sum(v.end_ms - v.start_ms for v in videos),
                        },
                    )
            elif info.get("media_started") and not run.process_info.get("manual_stop"):
                run.state = "RECORDING"
                if previous_state != "RECORDING" and ticket.trial:
                    # 页面先收到 live.started 时运行尚可能处于 STARTING；进入真实
                    # 媒体录制时提交一次更新，不能等下一次 30 秒详情轮询或手工刷新。
                    version = await db.get(
                        ResourceRevision,
                        ("live_session", str(ticket.session_id)),
                        with_for_update=True,
                    )
                    if version:
                        version.revision += 1
                        version.updated_at = now
                    await DomainEventWriter().append(
                        db,
                        topic=EventTopic.LIVE_RECORDING_UPDATED,
                        object_id=ticket.session_id,
                        payload={
                            "session_id": ticket.session_id,
                            "recording_state": run.state,
                            "session_state": await db.scalar(
                                select(LiveSession.state).where(LiveSession.id == ticket.session_id)
                            ),
                            "recorded_ms": 0,
                        },
                    )
