"""常态录制的重连依据，仅由最近一次已落库的录制决定。"""

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from uuid import UUID

from finintel.auth.bili_media import MAX_RECONNECTS
from finintel.auth.platform_sessions import SessionLease
from finintel.auth.poll_errors import ENTER_RECOVERABLE, POLL_TEMPORARY_REASONS
from finintel.db.models import LiveSession, PlatformAccount, RecordingRun

_TRANSIENT_REFLOW = (
    frozenset(
        {
            "LEASE_STALE",
            "STATUS_STALE",
            "STATUS_UNAVAILABLE",
            "TARGET_STALE",
            "NETWORK",
            "REFLOW_UNAVAILABLE",
            "REFLOW_NOT_LIVE",
            "REFLOW_STREAM_MISSING",
            "ENTER_STREAM_MISSING",
            "ENTER_NOT_LIVE",
            "FLV_UNAVAILABLE",
        }
    )
    | POLL_TEMPORARY_REASONS
)


def capture_identity(account: PlatformAccount, live: LiveSession, lease: SessionLease) -> str:
    """场次隔离的不可重放指纹，重登、换绑或切换场次后自动失配。"""
    values = (
        str(live.id),
        str(live.creator_id),
        str(account.id),
        account.platform,
        account.external_uid,
        account.room_binding_revision,
        live.room_id,
        live.external_session_key,
        str(lease.credential_id),
    )
    return hashlib.sha256(json.dumps(values).encode() + lease.digest).hexdigest()


@dataclass(frozen=True)
class AuthRecovery:
    """只在后继运行留存时间证据，沿用 auto_identity 绑定原凭据和房间。"""

    checked: datetime
    started: datetime
    observed: datetime
    # 仅取锁前持有内存租约；归档时只读时间证据。
    lease: SessionLease | None = field(default=None, repr=False)

    def valid(self, ended: datetime, now: datetime) -> bool:
        return (
            all(
                t.tzinfo is not None
                for t in (ended, self.checked, self.started, self.observed, now)
            )
            and ended < self.checked < self.started <= self.observed <= now
            and now - self.observed <= timedelta(seconds=75)
        )

    def times(self) -> list[str]:
        return [t.isoformat() for t in (self.checked, self.started, self.observed)]

    @classmethod
    def read(cls, times: object) -> "AuthRecovery | None":
        if not isinstance(times, list) or len(times) != 3:
            return None
        try:
            checked, started, observed = times
            return cls(
                datetime.fromisoformat(checked),
                datetime.fromisoformat(started),
                datetime.fromisoformat(observed),
            )
        except (TypeError, ValueError):
            return None


@dataclass(frozen=True)
class AutoRetry:
    prior_id: UUID
    anchor: UUID | None
    attempt: int
    since: datetime
    observed_after: datetime
    reviewed_redirect: UUID | None = None
    reviewed_douyin: UUID | None = None
    reviewed_auth: UUID | None = None
    auth_recovery: AuthRecovery | None = None


STABLE_RETRY_POLICIES = frozenset({"bili_incident_v1", "douyin_enter_v1"})
RECOVERABLE_CAPTURE_FAILURES = (
    "RecorderProcessFailed",
    "SpoolTimelineError",
    "RecordingDatabaseBusy",
)
TRANSIENT_PREFLIGHT_STATUS = frozenset(
    {"STATUS_STALE", "STATUS_UNAVAILABLE", "LEASE_STALE", "TARGET_STALE"}
)


def retryable_preflight_status(run: RecordingRun) -> bool:
    info = run.process_info
    reason = info.get("precheck_transient")
    return (
        run.state == "FAILED"
        and info.get("retry_policy") in STABLE_RETRY_POLICIES
        and info.get("stop_reason") == "PRECHECK"
        and isinstance(reason, str)
        and reason in TRANSIENT_PREFLIGHT_STATUS
        and not any(
            key in info
            for key in (
                "pid",
                "media_started",
                "manifest",
                "pending_final_sha256",
                "audio_batches",
                "last_end_ms",
            )
        )
        and info.get("media_failure") in (None, "NETWORK")
    )


def stable_run(run: RecordingRun) -> bool:
    """两平台稳定录满五分钟后解除连续故障退避，不计开录前或分片间缺口。"""
    info = run.process_info
    # 同场后继已取得采集权。异步核验完成后不可追溯修改当时的退避决策。
    if info.get("stable_at_handoff") is False:
        return False
    start = info.get("start_ms")
    # 关场后的补登不能追溯改变当时的重试计数。
    supplement = info.get("video_backfill")
    end = (
        supplement["original_end_ms"]
        if supplement
        else info.get("recovered_video_end_ms") or info.get("last_end_ms")
    )
    if not (
        info.get("retry_policy") in STABLE_RETRY_POLICIES
        and run.state in ("STOPPED", "INTERRUPTED")
        and info.get("media_started") is True
        and type(start) is int
        and type(end) is int
        and 0 <= start <= end - 300_000
    ):
        return False
    # 时间轴可能含分片之间的缺口。最近一次缺口结束后需连续五分钟。
    gaps = info.get("gaps")
    if not isinstance(gaps, list):
        return False
    for gap in gaps:
        if not isinstance(gap, dict) or type(gap.get("end_ms")) is not int:
            return False
        if not supplement or gap["end_ms"] <= end:
            start = max(start, gap["end_ms"])
    return end - start >= 300_000


def _enter_precheck(run: RecordingRun) -> bool:
    info = run.process_info
    return (
        run.state == "FAILED"
        and info.get("retry_policy") == "douyin_enter_v1"
        and info.get("stop_reason") == "PRECHECK"
        and not any(
            k in info
            for k in (
                "media_requested",
                "media_failure",
                "media_source",
                "media_attempts",
                "media_started",
                "pid",
                "manifest",
                "pending_final_sha256",
                "audio_batches",
                "manual_stop",
                "error_code",
                "last_end_ms",
            )
        )
    )


def retryable_enter(run: RecordingRun) -> bool:
    """只有新版抖音授权页的明确临时故障可以在没有媒体请求时自动重试。"""
    failure = run.process_info.get("douyin_enter_failure")
    return (
        _enter_precheck(run)
        and isinstance(failure, str)
        and failure in (ENTER_RECOVERABLE | POLL_TEMPORARY_REASONS)
    )


def retryable_reflow(run: RecordingRun) -> bool:
    """没有请求媒体的瞬时租约、状态或线路失败仍由已发现直播的热任务续试。"""
    failure = run.process_info.get("douyin_reflow_failure")
    return _enter_precheck(run) and isinstance(failure, str) and failure in _TRANSIENT_REFLOW


def automatic_retry(
    run: RecordingRun,
    identity: str,
    now: datetime,
    *,
    reviewed_redirect: UUID | None = None,
    reviewed_douyin: UUID | None = None,
    reviewed_auth: UUID | None = None,
    auth_recovery: AuthRecovery | None = None,
) -> AutoRetry | None:
    info = run.process_info
    enter = retryable_enter(run)
    reflow = retryable_reflow(run)
    preflight_status = retryable_preflight_status(run)
    attempt = info.get("reconnect_attempt")
    if (
        not run.ended_at
        or info.get("auto_identity") != identity
        or info.get("synthetic") is not False
        or info.get("continuous") is not True
        or info.get("manual_stop")
        or info.get("error_code")
        or info.get("precheck_terminal") not in (None, "REDIRECT_REJECTED")
        or type(attempt) is not int
        or attempt < 0
    ):
        return None
    if auth_recovery is not None or info.get("stop_reason") == "AUTH_BLOCKED":
        # 只接首段已正常封存的抖音真流。重用原预算，不能凭人工标志或普通热重试恢复。
        if (
            not auth_recovery
            or not auth_recovery.valid(run.ended_at, now)
            or any((reviewed_auth, reviewed_douyin, reviewed_redirect))
            or not identity
            or run.run_no != 1
            or attempt != 0
            or run.state != "STOPPED"
            or info.get("stop_reason") != "AUTH_BLOCKED"
            # 老运行只记录总类，仍须通过后置的同凭据、同场和直接探测复核。
            or ("auth_block_kind" in info and info["auth_block_kind"] != "IDENTITY_VERIFY")
            or info.get("retry_policy") != "douyin_enter_v1"
            or info.get("media_requested") is not True
            or info.get("media_started") is not True
            or info.get("manifest") != "manifest.json"
            or type(info.get("start_ms")) is not int
            or info["start_ms"] != 0
            or type(info.get("last_end_ms")) is not int
            or info["last_end_ms"] <= 0
            or any(
                k in info
                for k in (
                    "manual_stop",
                    "error_code",
                    "continued_from",
                    "pending_final_sha256",
                    "deferred_archive",
                    "orphaned_at",
                    "precheck_terminal",
                    "retry_since",
                )
            )
        ):
            return None
        return AutoRetry(
            run.id,
            run.id,
            attempt + 1,
            run.ended_at,
            auth_recovery.checked,
            auth_recovery=auth_recovery,
        )
    if reviewed_auth is not None:
        # 临时身份复核故障可能耗尽自动重连预算。人工确认当前在播场次后，
        # 只能复核最新一条已耗尽预算、尚未发出媒体请求的抖音预检失败。
        try:
            prior_anchor = UUID(str(info.get("continued_from")))
            prior_since = datetime.fromisoformat(str(info.get("retry_since")))
        except (TypeError, ValueError):
            return None
        if (
            reviewed_auth != run.id
            or run.state != "FAILED"
            or run.ended_at > now
            or prior_since.tzinfo is None
            or not prior_since <= run.ended_at <= now
            or info.get("retry_policy") != "douyin_enter_v1"
            or info.get("stop_reason") != "PRECHECK"
            or attempt != MAX_RECONNECTS
            or prior_anchor == run.id
            or any(
                key in info
                for key in (
                    "pid",
                    "media_requested",
                    "media_started",
                    "manifest",
                    "pending_final_sha256",
                    "manual_stop",
                    "error_code",
                )
            )
        ):
            # 身份临时不可用也可能在长时间正常录制后终止当前运行。此时不再
            # 追加自动预算，只允许对播放器已持有、已封存且耗尽预算的本次运行
            # 做一次绑定其标识的人工续录，从它的可信终点继续。
            if (
                reviewed_auth != run.id
                or run.state != "STOPPED"
                or info.get("retry_policy") != "douyin_enter_v1"
                or info.get("stop_reason") != "AUTH_UNKNOWN"
                or attempt != MAX_RECONNECTS
                or info.get("media_started") is not True
                or not isinstance(info.get("manifest"), str)
                or type(info.get("start_ms")) is not int
                or type(info.get("last_end_ms")) is not int
                or info["last_end_ms"] <= info["start_ms"]
                or info.get("manual_stop")
                or info.get("error_code")
            ):
                return None
            try:
                prior_since = datetime.fromisoformat(str(info.get("retry_since")))
                continued_from = UUID(str(info.get("continued_from")))
            except (TypeError, ValueError):
                return None
            if (
                prior_since.tzinfo is None
                or not prior_since <= run.ended_at <= now
                or continued_from == run.id
            ):
                return None
            return AutoRetry(
                run.id,
                run.id,
                attempt,
                prior_since,
                run.ended_at,
                reviewed_auth=run.id,
            )
        return AutoRetry(
            run.id,
            prior_anchor,
            attempt,
            prior_since,
            run.ended_at,
            reviewed_auth=run.id,
        )
    if reviewed_douyin is not None:
        if (
            reviewed_redirect is None
            and reviewed_douyin == run.id
            and run.state == "INTERRUPTED"
            and run.ended_at <= now
            and run.run_no == 1
            and attempt == 0
            and info.get("retry_policy") == "douyin_enter_v1"
            and info.get("recoverable_failure") == "SpoolTimelineError"
            and info.get("stop_reason") == "FAILURE"
            and info.get("media_requested") is True
            and info.get("recovered_video_end_ms")
            and info.get("ts_recovery")
        ):
            return AutoRetry(run.id, run.id, 1, run.ended_at, run.ended_at, reviewed_douyin=run.id)
        # ADR-091。人工复核仅授权最新未进流的跳转拒绝，不重置本场连接预算。
        if (
            reviewed_redirect is None
            and reviewed_douyin == run.id
            and run.state == "FAILED"
            and run.ended_at <= now
            and run.run_no == attempt + 1
            and attempt < MAX_RECONNECTS
            and info.get("retry_policy") == "douyin_enter_v1"
            and info.get("stop_reason") == "PRECHECK"
            and info.get("media_requested") is True
            and info.get("media_source") == "DOUYIN"
            and info.get("media_attempts") == 1
            and info.get("media_failure") == "REDIRECT_REJECTED"
            and info.get("media_failure_detail") == "REDIRECT_REJECTED"
            and not any(
                k in info
                for k in (
                    "pid",
                    "media_started",
                    "manifest",
                    "continued_from",
                    "pending_final_sha256",
                    "audio_batches",
                    "last_end_ms",
                    "douyin_enter_failure",
                    "reviewed_redirect_run",
                )
            )
        ):
            return AutoRetry(
                run.id, None, attempt + 1, run.ended_at, run.ended_at, reviewed_douyin=run.id
            )
        if (
            reviewed_redirect is not None
            or reviewed_douyin != run.id
            or run.run_no != 1
            or attempt != 0
            or run.ended_at > now
            or not _enter_precheck(run)
            or info.get("douyin_enter_failure") != "FLV_UNAVAILABLE"
            or any(k in info for k in ("continued_from", "retry_since", "restart_failed_run"))
        ):
            return None
        return AutoRetry(run.id, None, 1, run.ended_at, run.ended_at, reviewed_douyin=run.id)
    poll_temporary = (
        info.get("retry_policy") == "bili_incident_v1"
        and info.get("media_failure") == "NETWORK"
        and info.get("media_failure_detail") in POLL_TEMPORARY_REASONS
    )
    # 旧版本可能在同一次预检同时记录媒体网络失败和备用 enter 临时失败。
    # 临时备用接口结果不取消已确认在播场次的续录资格。
    enter_failure = info.get("douyin_enter_failure")
    transient_enter = (
        info.get("retry_policy") == "douyin_enter_v1"
        and isinstance(enter_failure, str)
        and enter_failure in ENTER_RECOVERABLE | POLL_TEMPORARY_REASONS
        and info.get("media_requested") is True
        and (
            (run.state == "FAILED" and info.get("media_failure") == "NETWORK")
            or (run.state in ("STOPPED", "INTERRUPTED") and info.get("media_started") is True)
        )
    )
    if (
        not enter
        and not reflow
        and not preflight_status
        and (
            (info.get("media_requested") is not True and not poll_temporary)
            or ("douyin_enter_failure" in info and not transient_enter)
        )
    ):
        return None
    if reviewed_redirect is not None:
        if (
            run.id != reviewed_redirect
            or run.state != "FAILED"
            or info.get("stop_reason") != "PRECHECK"
            or info.get("media_failure") != "REDIRECT_REJECTED"
            or run.ended_at > now
            or any(
                k in info
                for k in (
                    "pid",
                    "media_started",
                    "manifest",
                    "continued_from",
                    "pending_final_sha256",
                    "audio_batches",
                )
            )
        ):
            return None
        # 复核只适用于指定失败，本次从新的 LIVE 观测重新计连续故障。
        return AutoRetry(run.id, None, 0, run.ended_at, run.ended_at, reviewed_redirect)
    if stable_run(run):
        attempt = 0
    reason = info.get("stop_reason")
    anchor: UUID | None = run.id
    since = run.ended_at
    try:
        if (
            run.state == "FAILED"
            and reason == "FAILURE"
            and run.run_no == 1
            and info.get("orphaned_at")
            and info.get("recovered_videos") == 0
            and not info.get("manifest")
            and not info.get("hls_tail")
            and not info.get("pending_final_sha256")
        ):
            # 原进程已由对账确认退出，原文件保留且没有已确认录像。
            anchor = None
            since = datetime.fromisoformat(str(info["orphaned_at"]))
        elif run.state == "FAILED" and reason == "PRECHECK":
            if (
                not enter
                and not reflow
                and not preflight_status
                and info.get("media_failure") != "NETWORK"
            ) or any(
                k in info for k in ("pid", "media_started", "manifest", "pending_final_sha256")
            ):
                return None
            anchor = UUID(str(info["continued_from"])) if info.get("continued_from") else None
            if "retry_since" in info:
                since = datetime.fromisoformat(str(info["retry_since"]))
        elif info.get("orphaned_at") and run.state in ("INTERRUPTED", "STOPPED"):
            if reason != "FAILURE" or not info.get("recovered_videos"):
                return None
            since = datetime.fromisoformat(str(info["orphaned_at"]))
        elif run.state == "STOPPED":
            # OFFLINE 只结束这一份输入。若随后出现新的同场 LIVE，开录门禁
            # 仍须检查其新鲜时间、身份、场次及租约，允许继续原场次。
            if reason not in (
                "NETWORK",
                "TIMEOUT",
                "STREAM_ENDED",
                "STATUS_STALE",
                "AUTH_UNKNOWN",
                "OFFLINE",
            ):
                return None
            if "disconnected_at" in info:
                since = datetime.fromisoformat(str(info["disconnected_at"]))
        elif run.state == "INTERRUPTED":
            if not info.get("recovered_video_end_ms") or (
                reason != "STORAGE"
                and info.get("recoverable_failure") not in RECOVERABLE_CAPTURE_FAILURES
            ):
                return None
        else:
            return None
        if not since <= run.ended_at <= now:
            return None
    except (ValueError, TypeError):
        return None
    return AutoRetry(run.id, anchor, attempt + 1, since, run.ended_at)
