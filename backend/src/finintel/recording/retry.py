"""常态录制的重连依据，仅由最近一次已落库的录制决定。"""

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from finintel.auth.bili_media import MAX_RECONNECTS
from finintel.auth.platform_sessions import SessionLease
from finintel.db.models import LiveSession, PlatformAccount, RecordingRun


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
class AutoRetry:
    prior_id: UUID
    anchor: UUID | None
    attempt: int
    since: datetime
    observed_after: datetime
    reviewed_redirect: UUID | None = None


def automatic_retry(
    run: RecordingRun, identity: str, now: datetime, *, reviewed_redirect: UUID | None = None
) -> AutoRetry | None:
    info = run.process_info
    attempt = info.get("reconnect_attempt")
    if (
        not run.ended_at
        or info.get("auto_identity") != identity
        or info.get("synthetic") is not False
        or info.get("continuous") is not True
        or info.get("media_requested") is not True
        or info.get("manual_stop")
        or info.get("error_code")
        or type(attempt) is not int
        or not 0 <= attempt < MAX_RECONNECTS
        or run.run_no >= 1 + MAX_RECONNECTS
    ):
        return None
    if reviewed_redirect is not None:
        if (
            run.id != reviewed_redirect
            or run.state != "FAILED"
            or info.get("stop_reason") != "PRECHECK"
            or info.get("media_failure") != "REDIRECT_REJECTED"
            or attempt != run.run_no - 1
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
            or not timedelta(0) <= now - run.ended_at <= timedelta(minutes=5)
        ):
            return None
        return AutoRetry(run.id, None, attempt + 1, run.ended_at, run.ended_at, reviewed_redirect)
    reason = info.get("stop_reason")
    anchor: UUID | None = run.id
    since = run.ended_at
    try:
        if run.state == "FAILED" and reason == "PRECHECK":
            if info.get("media_failure") != "NETWORK" or any(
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
            if reason not in ("NETWORK", "TIMEOUT", "STREAM_ENDED", "STATUS_STALE", "AUTH_UNKNOWN"):
                return None
            if "disconnected_at" in info:
                since = datetime.fromisoformat(str(info["disconnected_at"]))
        elif run.state == "INTERRUPTED":
            if not info.get("recovered_video_end_ms") or info.get("recoverable_failure") not in (
                "RecorderProcessFailed",
                "SpoolTimelineError",
            ):
                return None
        else:
            return None
        if not since <= run.ended_at <= now or now - since > timedelta(minutes=5):
            return None
    except (ValueError, TypeError):
        return None
    return AutoRetry(run.id, anchor, attempt + 1, since, run.ended_at)
