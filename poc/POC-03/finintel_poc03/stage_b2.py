from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlencode, urljoin, urlsplit

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from .auth import EncryptedStorageStateStore
from .budget_guard import CHROMIUM_NETWORK_SAFETY_ARGS
from .capture_security import redact_sensitive_text, scope_storage_state
from .douyin_web import (
    DouyinLiveRoomIdentity,
    DouyinUserLiveStatus,
    DouyinWebStreamData,
    normalize_douyin_live_url,
    parse_douyin_reflow_payload,
    parse_douyin_user_live_status_payload,
    parse_douyin_web_enter_payload,
    select_douyin_media_candidate,
    summarize_douyin_reflow_payload,
    summarize_douyin_user_live_status_payload,
    validate_douyin_stream_owner,
)
from .egress_security import browser_egress_proxy
from .live_monitor import (
    LiveMonitorPolicy,
    LiveMonitorPoller,
    LivePollMetrics,
    LivePollResult,
    LiveSessionTracker,
)
from .live_recorder import (
    LiveRecordingRun,
    MediaSource,
    run_live_recording,
    validate_external_url,
)
from .models import ErrorCode, LiveSnapshot, LiveState, Platform, PlatformError
from .platform_session import (
    LoginRun,
    SessionResult,
    authorize_with_qr,
    ensure_authorized_session,
)
from .stage_b import (
    MEDIA_SUFFIXES,
    RequestMeter,
    _as_dict,
    _as_list,
    _bilibili_creator_summary,
    _safe_route,
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


@dataclass(frozen=True)
class PlatformRun:
    platform: Platform
    target_url: str
    output_dir: Path
    media_dir: Path
    approval_reference: str
    state_dir: Path | None = None
    key_file: Path | None = None
    credential_id: str | None = None
    duration_s: int = 180
    media_preference: str = "auto"
    douyin_media_preference: str = "flv"
    douyin_status_cookie_compare: bool = False
    auto_login: bool = False
    login_timeout_s: int = 900
    monitor_poll_interval_s: float = 30.0
    monitor_offline_confirmation_s: float = 120.0
    monitor_max_polls: int = 0
    monitor_max_duration_s: int = 3600
    monitor_record_on_live: bool = True


def _new_context(
    browser: Browser,
    storage_state: Any = None,
) -> BrowserContext:
    context = browser.new_context(
        service_workers="block",
        accept_downloads=False,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        viewport={"width": 1440, "height": 1100},
        device_scale_factor=1,
        storage_state=storage_state,
    )
    context.route(
        "**/*",
        lambda route: (
            route.abort("blockedbyclient")
            if route.request.resource_type == "media"
            or urlsplit(route.request.url).path.lower().endswith(MEDIA_SUFFIXES)
            else route.continue_()
        ),
    )
    return context


def _launch_browser(playwright: Playwright) -> Browser:
    return playwright.chromium.launch(
        headless=True,
        args=[
            *CHROMIUM_NETWORK_SAFETY_ARGS,
            "--disable-quic",
        ],
        proxy={
            "server": browser_egress_proxy().url,
            "bypass": "<-loopback>",
        },
    )


MAX_API_REDIRECTS = 5
_REDIRECT_STATUSES = frozenset({301, 302, 303, 307, 308})
_CROSS_ORIGIN_HEADERS = frozenset({"authorization", "cookie", "proxy-authorization"})


def _origin(url: str) -> tuple[str, str, int]:
    parsed = urlsplit(url)
    default_port = 443 if parsed.scheme == "https" else 80
    return (
        parsed.scheme.lower(),
        (parsed.hostname or "").lower().rstrip("."),
        parsed.port or default_port,
    )


def _validated_api_url(url: str) -> None:
    validate_external_url(url)


def _get_json(
    context: BrowserContext,
    url: str,
    *,
    headers: dict[str, str],
) -> tuple[dict[str, Any], int]:
    current_url = url
    current_headers = dict(headers)
    redirects = 0
    while True:
        _validated_api_url(current_url)
        response = context.request.get(
            current_url,
            headers=current_headers,
            max_redirects=0,
            max_retries=0,
            timeout=30_000,
        )
        status = response.status
        if status in _REDIRECT_STATUSES:
            location = response.headers.get("location") or response.headers.get("Location")
            response.dispose()
            if not location:
                raise ValueError("platform API redirect omitted Location")
            redirected_url = urljoin(current_url, location)
            if _origin(redirected_url) != _origin(current_url):
                current_headers = {
                    key: value
                    for key, value in current_headers.items()
                    if key.lower() not in _CROSS_ORIGIN_HEADERS
                }
            current_url = redirected_url
            redirects += 1
            if redirects > MAX_API_REDIRECTS:
                raise ValueError("platform API redirect limit exceeded")
            continue
        body = response.body()
        response.dispose()
        if not 200 <= status < 300:
            raise ValueError(f"platform API request failed with status {status}")
        payload = json.loads(body)
        if not isinstance(payload, dict):
            raise ValueError("platform API JSON response must be an object")
        return cast(dict[str, Any], payload), redirects


@dataclass(frozen=True)
class ResolvedSource:
    source: MediaSource
    evidence: dict[str, Any]


@dataclass(frozen=True)
class BilibiliMediaCandidate:
    priority: int
    qn: int
    protocol: str
    codec: str
    source_url: str
    host: str


@dataclass(frozen=True)
class DouyinProfileIdentity:
    sec_uid: str
    user_id: str
    web_rid: str | None
    evidence: dict[str, Any]


@dataclass(frozen=True)
class DouyinLiveProbe:
    status: DouyinUserLiveStatus
    room: DouyinLiveRoomIdentity | None
    evidence: dict[str, Any]


def _load_storage_state(
    *,
    platform: Platform,
    state_dir: Path | None,
    key_file: Path | None,
    credential_id: str | None,
) -> Any:
    if state_dir is None and key_file is None and credential_id is None:
        return None
    if state_dir is None or key_file is None or credential_id is None:
        raise ValueError("credential-id, state-dir and key-file must be supplied together")
    store = EncryptedStorageStateStore(
        root=state_dir,
        platform=platform,
        credential_id=credential_id,
        key_id="poc03-stage-b-v1",
        key=key_file.read_bytes(),
    )
    scoped = scope_storage_state(platform, store.load())
    if not scoped.has_platform_state:
        raise ValueError("storage state contains no platform-scoped authentication")
    return scoped.state


def _storage_state(run: PlatformRun) -> Any:
    return _load_storage_state(
        platform=run.platform,
        state_dir=run.state_dir,
        key_file=run.key_file,
        credential_id=run.credential_id,
    )


def _bootstrap_session(run: PlatformRun) -> SessionResult | None:
    credential_values = (run.state_dir, run.key_file, run.credential_id)
    if all(value is None for value in credential_values):
        return None
    if any(value is None for value in credential_values):
        raise ValueError("credential-id, state-dir and key-file must be supplied together")
    if not run.auto_login:
        return None
    login_run = LoginRun(
        platform=run.platform,
        target_url=run.target_url,
        credential_id=cast(str, run.credential_id),
        state_dir=cast(Path, run.state_dir),
        key_file=cast(Path, run.key_file),
        output_dir=run.output_dir,
        approval_reference=run.approval_reference,
        timeout_s=run.login_timeout_s,
    )
    return ensure_authorized_session(
        login_run,
        validate=lambda: _auth_preflight(
            platform=run.platform,
            target_url=run.target_url,
            state_dir=run.state_dir,
            key_file=run.key_file,
            credential_id=run.credential_id,
        ),
        authorize_with_qr=lambda: authorize_with_qr(login_run),
    )


def _session_evidence(session: SessionResult | None) -> dict[str, Any]:
    if session is None:
        return {
            "auth_source": "STORED",
            "state_reused": True,
            "qr_scan_used": False,
        }
    return {
        "auth_source": session.source.value,
        "state_reused": session.state_reused,
        "qr_scan_used": session.qr_scan_used,
        "initial_state_status": session.initial_state_status.value,
    }


def _bilibili_auth_preflight(context: BrowserContext) -> dict[str, Any]:
    try:
        payload, redirects = _get_json(
            context,
            "https://api.bilibili.com/x/web-interface/nav",
            headers={"Referer": "https://www.bilibili.com/"},
        )
    except ValueError as exc:
        message = str(exc)
        if "status 401" in message:
            raise PlatformError(
                ErrorCode.AUTH_EXPIRED,
                "Bilibili authorized session has expired",
                retryable=False,
            ) from exc
        if "status 403" in message:
            raise PlatformError(
                ErrorCode.PERMISSION_DENIED,
                "Bilibili authorized session is not permitted",
                retryable=False,
            ) from exc
        raise PlatformError(
            ErrorCode.NETWORK_ERROR,
            "Bilibili auth check failed before a valid response",
            retryable=True,
        ) from exc
    code = payload.get("code")
    if code == -101:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "Bilibili authorized session has expired",
            retryable=False,
        )
    if code == -403:
        raise PlatformError(
            ErrorCode.PERMISSION_DENIED,
            "Bilibili authorized session is not permitted",
            retryable=False,
        )
    if code != 0:
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            "Bilibili auth check returned a non-success code",
            retryable=False,
        )
    data = _as_dict(payload.get("data"))
    if data.get("isLogin") is not True:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "Bilibili authorized session requires a new QR scan",
            retryable=False,
        )
    return {
        "status": "VALID",
        "platform": "bilibili",
        "auth_verified_by": "official_web_nav_api",
        "platform_creator_id": str(data.get("mid", "")),
        "identity_label": str(data.get("uname", ""))[:120],
        "auth_check_redirects": redirects,
        "credential_values_logged": False,
    }


def _douyin_auth_preflight(
    context: BrowserContext,
    page: Page,
    target_url: str,
    *,
    navigation_status: int | None = None,
    authenticated_profile_seen: bool = False,
) -> dict[str, Any]:
    if navigation_status == 401:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "Douyin authorized session has expired",
            retryable=False,
        )
    if navigation_status == 403:
        raise PlatformError(
            ErrorCode.PERMISSION_DENIED,
            "Douyin authorized session is not permitted",
            retryable=False,
        )
    cookies = context.cookies(["https://www.douyin.com/"])
    cookie_names = {
        str(cookie.get("name", ""))
        for cookie in cookies
        if str(cookie.get("domain", "")).lstrip(".").endswith("douyin.com")
    }
    if "sessionid" not in cookie_names:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "Douyin authorized session requires a new QR scan",
            retryable=False,
        )
    if not authenticated_profile_seen:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            "Douyin authorized session has no current-user profile",
            retryable=False,
        )
    title = page.title().strip()
    if not title or title.lower().startswith("loading "):
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            "Douyin auth check could not verify the target profile",
            retryable=True,
        )
    creator_id = target_url.rstrip("/").rsplit("/", 1)[-1]
    return {
        "status": "VALID",
        "platform": "douyin",
        "auth_verified_by": "official_web_session_and_profile_page",
        "platform_creator_id": creator_id,
        "identity_label": re.sub(r"的抖音(?:\s*-\s*抖音)?$", "", title).strip()[:120],
        "credential_values_logged": False,
    }


def _auth_preflight(
    *,
    platform: Platform,
    target_url: str,
    state_dir: Path | None,
    key_file: Path | None,
    credential_id: str | None,
) -> dict[str, Any]:
    try:
        storage_state = _load_storage_state(
            platform=platform,
            state_dir=state_dir,
            key_file=key_file,
            credential_id=credential_id,
        )
    except (OSError, ValueError) as exc:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            f"{platform.value} authorized session could not be loaded",
            retryable=False,
        ) from exc
    if storage_state is None:
        raise PlatformError(
            ErrorCode.AUTH_EXPIRED,
            f"{platform.value} authorized session is not configured",
            retryable=False,
        )
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        context = _new_context(browser, storage_state)
        page = context.new_page()
        try:
            if platform == Platform.BILIBILI:
                return _bilibili_auth_preflight(context)
            authenticated_profile_seen = False

            def capture_douyin_self_profile(response: Any) -> None:
                nonlocal authenticated_profile_seen
                if (
                    urlsplit(response.url).path != "/aweme/v1/web/user/profile/self/"
                    or not 200 <= response.status < 300
                ):
                    return
                try:
                    payload = response.json()
                except Exception:
                    return
                payload_dict = _as_dict(payload)
                user = _as_dict(payload_dict.get("user")) or _as_dict(
                    _as_dict(payload_dict.get("data")).get("user")
                )
                authenticated_profile_seen = bool(
                    user.get("sec_uid") or user.get("uid") or user.get("nickname")
                )

            context.on("response", capture_douyin_self_profile)
            response = page.goto(target_url, wait_until="domcontentloaded", timeout=90_000)
            deadline = time.monotonic() + 10
            while time.monotonic() < deadline and not authenticated_profile_seen:
                page.wait_for_timeout(500)
            return _douyin_auth_preflight(
                context,
                page,
                target_url,
                navigation_status=response.status if response is not None else None,
                authenticated_profile_seen=authenticated_profile_seen,
            )
        finally:
            context.close()
            browser.close()


def _bilibili_expected_uid(target_url: str) -> str:
    parsed = urlsplit(target_url)
    parts = [part for part in parsed.path.split("/") if part]
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower().rstrip(".") != "space.bilibili.com"
        or parsed.username is not None
        or parsed.password is not None
        or len(parts) != 1
        or not parts[0].isdigit()
        or int(parts[0]) <= 0
    ):
        raise PlatformError(
            ErrorCode.INVALID_INPUT,
            "Bilibili target must be one numeric space.bilibili.com profile URL",
            retryable=False,
        )
    return parts[0]


def _positive_room_int(value: Any, field: str) -> int:
    if isinstance(value, bool):
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            f"Bilibili {field} is invalid",
            retryable=False,
        )
    try:
        result = int(value)
    except (TypeError, ValueError) as exc:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            f"Bilibili {field} is invalid",
            retryable=False,
        ) from exc
    if result <= 0:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            f"Bilibili {field} must be positive",
            retryable=False,
        )
    return result


def _bilibili_media_candidates(
    playurl: dict[str, Any],
) -> tuple[list[BilibiliMediaCandidate], list[dict[str, Any]], set[str]]:
    candidates: dict[str, BilibiliMediaCandidate] = {}
    summaries: list[dict[str, Any]] = []
    observed_hosts: set[str] = set()
    for stream_raw in _as_list(playurl.get("stream")):
        stream = _as_dict(stream_raw)
        protocol_name = str(stream.get("protocol_name") or "").lower()
        for format_raw in _as_list(stream.get("format")):
            format_info = _as_dict(format_raw)
            format_name = str(format_info.get("format_name") or "").lower()
            for codec_raw in _as_list(format_info.get("codec")):
                codec = _as_dict(codec_raw)
                codec_name = str(codec.get("codec_name") or "").lower()
                hosts = [_as_dict(item) for item in _as_list(codec.get("url_info"))]
                host_names = sorted(
                    {
                        str(urlsplit(str(item.get("host", ""))).hostname or "").lower()
                        for item in hosts
                    }
                    - {""}
                )
                observed_hosts.update(host_names)
                is_non_drm_avc = codec_name == "avc" and not bool(codec.get("drm"))
                selected_protocol: str | None = None
                selected_format: str | None = None
                priority: int | None = None
                if is_non_drm_avc and protocol_name == "http_stream" and format_name == "flv":
                    selected_protocol = "FLV"
                    selected_format = "flv"
                    priority = 0
                elif is_non_drm_avc and protocol_name == "http_hls" and format_name == "ts":
                    selected_protocol = "HLS_TS"
                    selected_format = "ts"
                    priority = 1
                elif is_non_drm_avc and protocol_name == "http_hls" and format_name == "fmp4":
                    selected_protocol = "HLS_FMP4"
                    selected_format = "fmp4"
                    priority = 2
                summaries.append(
                    {
                        "protocol": stream.get("protocol_name"),
                        "format": format_info.get("format_name"),
                        "codec": codec.get("codec_name"),
                        "current_qn": codec.get("current_qn"),
                        "drm": bool(codec.get("drm")),
                        "supported": priority is not None,
                        "hosts": host_names,
                    }
                )
                if priority is None or selected_protocol is None or selected_format is None:
                    continue
                qn = int(codec.get("current_qn") or 0)
                base_url = str(codec.get("base_url") or "")
                if not base_url:
                    continue
                for host_info in hosts:
                    host = str(host_info.get("host") or "").rstrip("/")
                    if not host.startswith("https://"):
                        continue
                    source_url = f"{host}/{base_url.lstrip('/')}{host_info.get('extra', '')}"
                    candidates.setdefault(
                        source_url,
                        BilibiliMediaCandidate(
                            priority=priority,
                            qn=qn,
                            protocol=selected_protocol,
                            codec="H.264",
                            source_url=source_url,
                            host=(urlsplit(source_url).hostname or "").lower(),
                        ),
                    )
    return (
        sorted(
            candidates.values(),
            key=lambda item: (item.priority, item.qn if item.qn > 0 else 2**31, item.source_url),
        ),
        summaries,
        observed_hosts,
    )


def _select_bilibili_media_candidate(
    candidates: list[BilibiliMediaCandidate],
    preference: str,
) -> tuple[BilibiliMediaCandidate, tuple[str, ...]]:
    if preference not in {"auto", "flv", "hls"}:
        raise PlatformError(
            ErrorCode.INVALID_INPUT,
            "Bilibili media preference must be auto, flv or hls",
            retryable=False,
        )
    if preference == "flv":
        compatible = [item for item in candidates if item.protocol == "FLV"]
    elif preference == "hls":
        compatible = [item for item in candidates if item.protocol.startswith("HLS_")]
    else:
        compatible = candidates
    if not compatible:
        raise PlatformError(
            ErrorCode.UNSUPPORTED_LIVE_FORMAT,
            f"Bilibili live API did not expose a {preference.upper()} media source",
            retryable=False,
        )
    selected = compatible[0]
    family = "FLV" if selected.protocol == "FLV" else "HLS"
    fallback_urls = tuple(
        item.source_url for item in compatible[1:] if (item.protocol == "FLV") == (family == "FLV")
    )
    return selected, fallback_urls


def _validate_bilibili_room_payload(
    payload: dict[str, Any],
    *,
    requested_room_id: int,
    profile: dict[str, Any],
    live_url: str,
    api_redirects: int,
    api_latency_ms: float,
    approval_reference: str,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    if payload.get("code") != 0:
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            "Bilibili room API returned a non-success code",
            retryable=False,
        )
    data = _as_dict(payload.get("data"))
    canonical_room_id = _positive_room_int(data.get("room_id"), "room_id")
    requested_room_id = _positive_room_int(requested_room_id, "requested_room_id")
    expected_uid = str(profile.get("expected_uid") or "")
    actual_uid = str(data.get("uid") or "")
    evidence: dict[str, Any] = {
        "status": "ROOM_RESOLVED",
        "platform": "bilibili",
        "completed_at": _now(),
        "profile": profile,
        "live_url": live_url,
        "api_redirects": api_redirects,
        "api_latency_ms": api_latency_ms,
        "platform_code": payload.get("code"),
        "requested_room_id": requested_room_id,
        "room": {
            "room_id": canonical_room_id,
            "binding_mode": "AUTO",
            "room_id_source": "BILIBILI_PROFILE_API",
            "uid": actual_uid,
            "live_status": data.get("live_status"),
            "is_hidden": data.get("is_hidden"),
            "is_locked": data.get("is_locked"),
            "encrypted": data.get("encrypted"),
            "pwd_verified": data.get("pwd_verified"),
        },
        "target_uid_recheck": {
            "expected_uid": expected_uid,
            "actual_uid": actual_uid,
            "matches": expected_uid == actual_uid,
        },
        "remote_media_urls_logged": False,
        "request_telemetry": {
            "approval_reference": approval_reference,
            "request_limits": None,
            "host_allowlist": None,
        },
    }
    if expected_uid != actual_uid:
        raise PlatformError(
            ErrorCode.TARGET_MISMATCH,
            "Bilibili live room uid does not match the target profile",
            retryable=False,
        )
    evidence["room"]["binding_state"] = "VERIFIED"
    return data, evidence, f"https://live.bilibili.com/{canonical_room_id}"


def _require_bilibili_recordable(data: dict[str, Any]) -> None:
    if data.get("live_status") != 1:
        raise PlatformError(
            ErrorCode.NOT_LIVE,
            "Bilibili target is not currently live",
            retryable=False,
        )
    if (
        bool(data.get("is_hidden"))
        or bool(data.get("is_locked"))
        or (bool(data.get("encrypted")) and data.get("pwd_verified") is not True)
    ):
        raise PlatformError(
            ErrorCode.PERMISSION_DENIED,
            "Bilibili live room cannot be accessed without authorization",
            retryable=False,
        )


def _bilibili_live_state(live_status: Any) -> LiveState:
    if live_status == 1:
        return LiveState.LIVE
    if live_status in {0, 2}:
        return LiveState.OFFLINE
    return LiveState.UNKNOWN


def _bilibili_room_id(run: PlatformRun) -> tuple[int, dict[str, Any]]:
    expected_uid = _bilibili_expected_uid(run.target_url)
    storage_state = _storage_state(run)
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        context = _new_context(browser, storage_state=storage_state)
        meter = RequestMeter()
        context.on("request", meter.request)
        context.on("response", meter.response)
        page = context.new_page()
        try:
            page.goto(run.target_url, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_timeout(8_000)
            summary = _bilibili_creator_summary(meter)
            live = _as_dict(summary.get("live"))
            room_id_text = str(live.get("room_id") or "")
            if not room_id_text.isdigit() or int(room_id_text) <= 0:
                raise PlatformError(
                    ErrorCode.NO_ROOM,
                    "Bilibili profile did not expose a standard live room id",
                    retryable=False,
                )
            return int(room_id_text), {
                "target_url": _safe_route(run.target_url),
                "final_route": _safe_route(page.url),
                "expected_uid": expected_uid,
                "profile_live_hint": live,
                "live_room_url": f"https://live.bilibili.com/{room_id_text}",
                "room_id_requires_api_uid_recheck": True,
                "network": meter.payload(),
                "request_telemetry": {
                    "approval_reference": run.approval_reference,
                    "request_limits": None,
                    "host_allowlist": None,
                },
            }
        finally:
            context.close()
            browser.close()


def _bilibili_room_data(
    run: PlatformRun,
) -> tuple[dict[str, Any], dict[str, Any], str]:
    requested_room_id, profile = _bilibili_room_id(run)
    return _bilibili_room_play_info(
        run,
        requested_room_id=requested_room_id,
        profile=profile,
    )


def _bilibili_room_play_info(
    run: PlatformRun,
    *,
    requested_room_id: int,
    profile: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], str]:
    live_url = f"https://live.bilibili.com/{requested_room_id}"
    query = urlencode(
        {
            "room_id": requested_room_id,
            "protocol": "0,1",
            "format": "0,1,2",
            "codec": "0,1",
            "qn": 150,
            "platform": "web",
            "ptype": 8,
        }
    )
    endpoint = "https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo?" + query
    storage_state = _storage_state(run)
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        context = _new_context(browser, storage_state=storage_state)
        try:
            started = time.perf_counter()
            payload, redirects = _get_json(
                context,
                endpoint,
                headers={
                    "Referer": live_url,
                    "Origin": "https://live.bilibili.com",
                },
            )
            latency_ms = (time.perf_counter() - started) * 1000
        finally:
            context.close()
            browser.close()
    return _validate_bilibili_room_payload(
        payload,
        requested_room_id=requested_room_id,
        profile=profile,
        live_url=live_url,
        api_redirects=redirects,
        api_latency_ms=latency_ms,
        approval_reference=run.approval_reference,
    )


def _resolve_bilibili(run: PlatformRun) -> ResolvedSource:
    data, evidence, live_url = _bilibili_room_data(run)
    try:
        _require_bilibili_recordable(data)
    except PlatformError as exc:
        evidence["status"] = "NOT_LIVE" if exc.code == ErrorCode.NOT_LIVE else "ROOM_NOT_RECORDABLE"
        raise
    playurl = _as_dict(_as_dict(data.get("playurl_info")).get("playurl"))
    candidates, summaries, observed_hosts = _bilibili_media_candidates(playurl)
    if not candidates:
        evidence["status"] = "NO_NON_DRM_AVC_SOURCE"
        raise PlatformError(
            ErrorCode.UNSUPPORTED_LIVE_FORMAT,
            "Bilibili live API did not expose a non-DRM AVC FLV or HLS source",
            retryable=False,
        )
    selected, fallback_urls = _select_bilibili_media_candidate(
        candidates,
        run.media_preference,
    )
    evidence.update(
        {
            "status": "LIVE_API_OBSERVED",
            "streams": summaries,
            "observed_media_hosts": sorted(observed_hosts),
            "media_preference": run.media_preference,
            "selected_protocol": selected.protocol,
            "selected_codec": selected.codec,
            "selected_media_host": selected.host,
            "selected_quality_qn": selected.qn,
            "media_candidate_count": 1 + len(fallback_urls),
            "media_reference": {
                "kind": "in_memory_loopback_relay",
                "remote_url_logged": False,
            },
        }
    )
    return ResolvedSource(
        source=MediaSource(
            remote_url=selected.source_url,
            referer=live_url,
            origin="https://live.bilibili.com",
            alternate_urls=fallback_urls,
        ),
        evidence=evidence,
    )


def _douyin_expected_sec_uid(target_url: str) -> str:
    parsed = urlsplit(target_url)
    parts = [part for part in parsed.path.split("/") if part]
    if (
        parsed.scheme != "https"
        or (parsed.hostname or "").lower().rstrip(".") != "www.douyin.com"
        or parsed.username is not None
        or parsed.password is not None
        or len(parts) != 2
        or parts[0] != "user"
        or not parts[1]
    ):
        raise PlatformError(
            ErrorCode.INVALID_INPUT,
            "Douyin target must be one www.douyin.com/user/<sec_uid> profile URL",
            retryable=False,
        )
    return parts[1]


def _douyin_profile_web_rid(profile_payload: dict[str, Any]) -> str | None:
    user = _as_dict(profile_payload.get("user")) or _as_dict(
        _as_dict(profile_payload.get("data")).get("user")
    )

    def visit(value: Any) -> str | None:
        if isinstance(value, dict):
            for key in ("web_rid", "webRid", "webcast_id", "webcastId"):
                candidate = str(value.get(key) or "").strip()
                if candidate.isdigit() and int(candidate) > 0:
                    return candidate
            for child in value.values():
                found = visit(child)
                if found:
                    return found
        elif isinstance(value, list):
            for child in value:
                found = visit(child)
                if found:
                    return found
        elif isinstance(value, str) and value.lstrip().startswith(("{", "[")):
            try:
                decoded = json.loads(value)
            except json.JSONDecodeError:
                return None
            return visit(decoded)
        return None

    return visit(user)


def _douyin_profile_user(profile_payload: dict[str, Any]) -> dict[str, Any]:
    return _as_dict(profile_payload.get("user")) or _as_dict(
        _as_dict(profile_payload.get("data")).get("user")
    )


def _douyin_profile_uid(profile_payload: dict[str, Any]) -> str | None:
    user = _douyin_profile_user(profile_payload)
    for key in ("uid", "user_id", "userId"):
        candidate = str(user.get(key) or "").strip()
        if candidate.isdigit() and int(candidate) > 0:
            return candidate
    return None


def _douyin_profile_identity(run: PlatformRun) -> DouyinProfileIdentity:
    expected_sec_uid = _douyin_expected_sec_uid(run.target_url)
    storage_state = _storage_state(run)
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        context = _new_context(browser, storage_state=storage_state)
        meter = RequestMeter()
        context.on("request", meter.request)
        context.on("response", meter.response)
        page = context.new_page()
        try:
            page.goto(run.target_url, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_timeout(10_000)
            profile_payload = _as_dict(
                meter.json_documents.get("/aweme/v1/web/user/profile/other/")
            )
            user = _douyin_profile_user(profile_payload)
            actual_sec_uid = str(user.get("sec_uid") or "").strip()
            if not actual_sec_uid:
                raise PlatformError(
                    ErrorCode.SCHEMA_CHANGED,
                    "Douyin creator profile omitted sec_uid",
                    retryable=False,
                )
            if actual_sec_uid != expected_sec_uid:
                raise PlatformError(
                    ErrorCode.TARGET_MISMATCH,
                    "Douyin creator profile identity does not match the target",
                    retryable=False,
                )
            user_id = _douyin_profile_uid(profile_payload)
            if user_id is None:
                raise PlatformError(
                    ErrorCode.SCHEMA_CHANGED,
                    "Douyin creator profile omitted a numeric uid",
                    retryable=False,
                )
            web_rid = _douyin_profile_web_rid(profile_payload)
            anchors = sorted(
                set(
                    cast(
                        list[str],
                        page.locator("a[href*='live.douyin.com/']").evaluate_all(
                            "els => els.map(el => el.href)"
                        ),
                    )
                )
            )
            for anchor in anchors if web_rid is None else []:
                try:
                    web_rid = normalize_douyin_live_url(anchor)
                except PlatformError:
                    continue
                break
            evidence = {
                "target_url": _safe_route(run.target_url),
                "expected_sec_uid": expected_sec_uid,
                "actual_sec_uid": actual_sec_uid,
                "user_id": user_id,
                "final_route": _safe_route(page.url),
                "web_rid": web_rid,
                "web_rid_source": "DOUYIN_PROFILE" if web_rid else None,
                "network": meter.payload(),
                "request_telemetry": {
                    "approval_reference": run.approval_reference,
                    "request_limits": None,
                    "host_allowlist": None,
                },
            }
            return DouyinProfileIdentity(
                sec_uid=actual_sec_uid,
                user_id=user_id,
                web_rid=web_rid,
                evidence=evidence,
            )
        finally:
            context.close()
            browser.close()


DOUYIN_USER_LIVE_STATUS_URL = "https://live.douyin.com/webcast/distribution/check_user_live_status/"
DOUYIN_ROOM_REFLOW_URL = "https://webcast.amemv.com/webcast/room/reflow/info/"


def _attach_error_details(error: PlatformError, **details: Any) -> None:
    error.details = {**(error.details or {}), **details}


def _probe_douyin_live(
    run: PlatformRun,
    profile: DouyinProfileIdentity,
) -> DouyinLiveProbe:
    storage_state = _storage_state(run)
    evidence: dict[str, Any] = {
        "status_source": "DOUYIN_USER_LIVE_STATUS",
        "status_request_mode": "AUTHORIZED_BROWSER_CONTEXT_API",
        "remote_request_url_logged": False,
    }
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        context = _new_context(browser, storage_state=storage_state)

        def request_without_login_storage(
            url: str,
            headers: dict[str, str],
        ) -> tuple[dict[str, Any], int]:
            fresh_context = _new_context(browser)
            try:
                return _get_json(fresh_context, url, headers=headers)
            finally:
                fresh_context.close()

        try:
            status_query = urlencode(
                {
                    "user_ids": profile.user_id,
                    "aid": "6383",
                    "distribution_scenes": "254",
                    "channel": "test",
                }
            )
            status_started = time.perf_counter()
            status_url = f"{DOUYIN_USER_LIVE_STATUS_URL}?{status_query}"
            status_headers = {
                "Accept": "application/json, text/plain, */*",
                "Referer": _safe_route(run.target_url),
                "Origin": "https://www.douyin.com",
            }
            try:
                status_payload, status_redirects = _get_json(
                    context,
                    status_url,
                    headers=status_headers,
                )
            except (OSError, ValueError) as exc:
                raise PlatformError(
                    ErrorCode.NETWORK_ERROR,
                    "Douyin user live status request failed",
                    retryable=True,
                ) from exc
            status_latency_ms = (time.perf_counter() - status_started) * 1000
            status_shape = summarize_douyin_user_live_status_payload(
                status_payload,
                expected_user_id=profile.user_id,
            )
            evidence["status_response_shape"] = status_shape.model_dump(mode="json")
            status_cookie_comparison: dict[str, Any] | None = None
            if run.douyin_status_cookie_compare:
                comparison_started = time.perf_counter()
                try:
                    anonymous_payload, anonymous_redirects = request_without_login_storage(
                        status_url,
                        status_headers,
                    )
                    anonymous_shape = summarize_douyin_user_live_status_payload(
                        anonymous_payload,
                        expected_user_id=profile.user_id,
                    )
                    status_cookie_comparison = {
                        "status": "OBSERVED",
                        "authenticated_context": status_shape.model_dump(mode="json"),
                        "without_login_storage_state": anonymous_shape.model_dump(mode="json"),
                        "expected_user_presence_matches": (
                            status_shape.expected_user_id_present
                            == anonymous_shape.expected_user_id_present
                        ),
                        "live_status_matches": (
                            status_shape.matched_live_status == anonymous_shape.matched_live_status
                        ),
                        "room_id_presence_matches": (
                            status_shape.matched_room_id_present
                            == anonymous_shape.matched_room_id_present
                        ),
                        "without_login_redirect_count": anonymous_redirects,
                        "latency_ms": (time.perf_counter() - comparison_started) * 1000,
                    }
                except Exception as exc:
                    status_cookie_comparison = {
                        "status": "ERROR",
                        "error_type": type(exc).__name__,
                        "latency_ms": (time.perf_counter() - comparison_started) * 1000,
                    }
                evidence["status_cookie_context_comparison"] = status_cookie_comparison
            try:
                live_status = parse_douyin_user_live_status_payload(
                    status_payload,
                    expected_user_id=profile.user_id,
                )
            except PlatformError as exc:
                _attach_error_details(
                    exc,
                    status_query_evidence={
                        "response_shape": status_shape.model_dump(mode="json"),
                        "cookie_context_comparison": status_cookie_comparison,
                    },
                )
                raise
            evidence.update(
                {
                    "user_id": live_status.user_id,
                    "live_status": live_status.status,
                    "provider_room_id": live_status.provider_room_id,
                    "record_present": live_status.record_present,
                    "status_redirect_count": status_redirects,
                    "status_api_latency_ms": status_latency_ms,
                }
            )
            room: DouyinLiveRoomIdentity | None = None
            if live_status.status == 1:
                room_query = urlencode(
                    {
                        "room_id": cast(str, live_status.provider_room_id),
                        "verifyFp": "",
                        "type_id": "0",
                        "live_id": "1",
                        "sec_user_id": profile.sec_uid,
                        "version_code": "99.99.99",
                        "app_id": "1128",
                        "msToken": "",
                    }
                )
                reflow_started = time.perf_counter()
                reflow_url = f"{DOUYIN_ROOM_REFLOW_URL}?{room_query}"
                reflow_headers = {
                    "Accept": "application/json, text/plain, */*",
                    "Referer": "https://live.douyin.com/",
                    "Origin": "https://live.douyin.com",
                }
                try:
                    reflow_payload, reflow_redirects = _get_json(
                        context,
                        reflow_url,
                        headers=reflow_headers,
                    )
                except (OSError, ValueError) as exc:
                    raise PlatformError(
                        ErrorCode.NETWORK_ERROR,
                        "Douyin room reflow request failed",
                        retryable=True,
                    ) from exc
                reflow_shape = summarize_douyin_reflow_payload(
                    reflow_payload,
                    expected_provider_room_id=cast(str, live_status.provider_room_id),
                    expected_sec_uid=profile.sec_uid,
                )
                evidence["reflow_response_shape"] = reflow_shape.model_dump(mode="json")
                reflow_cookie_comparison: dict[str, Any] | None = None
                if run.douyin_status_cookie_compare:
                    comparison_started = time.perf_counter()
                    try:
                        anonymous_reflow_payload, anonymous_reflow_redirects = (
                            request_without_login_storage(reflow_url, reflow_headers)
                        )
                        anonymous_reflow_shape = summarize_douyin_reflow_payload(
                            anonymous_reflow_payload,
                            expected_provider_room_id=cast(
                                str,
                                live_status.provider_room_id,
                            ),
                            expected_sec_uid=profile.sec_uid,
                        )
                        reflow_cookie_comparison = {
                            "status": "OBSERVED",
                            "authenticated_context": reflow_shape.model_dump(mode="json"),
                            "without_login_storage_state": (
                                anonymous_reflow_shape.model_dump(mode="json")
                            ),
                            "room_id_match_matches": (
                                reflow_shape.room_id_matches
                                == anonymous_reflow_shape.room_id_matches
                            ),
                            "owner_match_matches": (
                                reflow_shape.owner_sec_uid_matches
                                == anonymous_reflow_shape.owner_sec_uid_matches
                            ),
                            "web_rid_presence_matches": (
                                reflow_shape.web_rid_present
                                == anonymous_reflow_shape.web_rid_present
                            ),
                            "without_login_redirect_count": anonymous_reflow_redirects,
                            "latency_ms": (time.perf_counter() - comparison_started) * 1000,
                        }
                    except Exception as exc:
                        reflow_cookie_comparison = {
                            "status": "ERROR",
                            "error_type": type(exc).__name__,
                            "latency_ms": (time.perf_counter() - comparison_started) * 1000,
                        }
                    evidence["reflow_cookie_context_comparison"] = reflow_cookie_comparison
                try:
                    room = parse_douyin_reflow_payload(
                        reflow_payload,
                        expected_provider_room_id=cast(str, live_status.provider_room_id),
                        expected_sec_uid=profile.sec_uid,
                    )
                except PlatformError as exc:
                    _attach_error_details(
                        exc,
                        reflow_query_evidence={
                            "response_shape": reflow_shape.model_dump(mode="json"),
                            "cookie_context_comparison": reflow_cookie_comparison,
                        },
                    )
                    raise
                evidence.update(
                    {
                        "room_id_source": "DOUYIN_REFLOW",
                        "reflow_status": room.status,
                        "reflow_redirect_count": reflow_redirects,
                        "reflow_api_latency_ms": (time.perf_counter() - reflow_started) * 1000,
                        "web_rid": room.web_rid,
                        "provider_room_id_matches": (
                            room.provider_room_id == live_status.provider_room_id
                        ),
                    }
                )
            return DouyinLiveProbe(
                status=live_status,
                room=room,
                evidence=evidence,
            )
        finally:
            context.close()
            browser.close()


def _douyin_cookie_header(run: PlatformRun) -> str | None:
    storage_state = _storage_state(run)
    if not isinstance(storage_state, dict):
        return None
    cookies = storage_state.get("cookies")
    if not isinstance(cookies, list):
        return None
    selected = [
        f"{cookie.get('name')}={cookie.get('value')}"
        for cookie in cookies
        if isinstance(cookie, dict)
        and str(cookie.get("domain", "")).lstrip(".").endswith("douyin.com")
        and cookie.get("name")
        and cookie.get("value")
    ]
    return "; ".join(selected) if selected else None


def _douyin_stream_data(
    run: PlatformRun,
    live_url: str,
    profile: dict[str, Any],
) -> tuple[DouyinWebStreamData, dict[str, Any], str | None]:
    web_rid = normalize_douyin_live_url(live_url)
    storage_state = _storage_state(run)
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        context = _new_context(browser, storage_state=storage_state)
        meter = RequestMeter()
        signed_request_observed = False

        def capture_response(response: Any) -> None:
            nonlocal signed_request_observed
            parsed = urlsplit(response.url)
            if (
                (parsed.hostname or "").lower().rstrip(".") == "live.douyin.com"
                and parsed.path == "/webcast/room/web/enter/"
                and 200 <= response.status < 300
            ):
                signed_request_observed = "a_bogus=" in (parsed.query or "")
            meter.response(response)

        page = context.new_page()
        page.on("request", meter.request)
        page.on("response", capture_response)
        try:
            page.goto(live_url, wait_until="domcontentloaded", timeout=90_000)
            deadline = time.monotonic() + 20
            history: list[Any] = []
            while time.monotonic() < deadline:
                history = meter.json_history.get("/webcast/room/web/enter/", [])
                if history:
                    break
                page.wait_for_timeout(500)
        finally:
            context.close()
            browser.close()
    if not history:
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            "Douyin live page did not expose a web/enter JSON response",
            retryable=True,
        )
    data = parse_douyin_web_enter_payload(_as_dict(history[-1]), web_rid=web_rid)
    cookie_header = _douyin_cookie_header(run)
    request_evidence: dict[str, Any] = {
        "web_enter_mode": "BROWSER_RESPONSE_INTERCEPTION",
        "web_enter_observed": True,
        "a_bogus_present": signed_request_observed,
        "chromium_used_for_web_enter": True,
        "cookie_source": "AUTHORIZED_BROWSER_CONTEXT",
        "media_cookie_reused_for_ffmpeg": bool(cookie_header),
        "remote_request_url_logged": False,
        "request_telemetry": meter.payload(),
    }
    expected_sec_uid = str(profile.get("expected_sec_uid") or "")
    validate_douyin_stream_owner(data, expected_sec_uid)
    evidence: dict[str, Any] = {
        "status": "ROOM_RESOLVED",
        "platform": "douyin",
        "completed_at": _now(),
        "profile": profile,
        "live_url": _safe_route(live_url),
        "web_rid": data.web_rid,
        "provider_room_id": data.provider_room_id,
        "anchor_name": data.anchor_name,
        "anchor_sec_uid": data.anchor_sec_uid,
        "provider_status": data.status,
        "title": data.title,
        "flv_quality_keys": sorted(item.quality for item in data.flv_candidates),
        "hls_quality_keys": sorted(item.quality for item in data.hls_candidates),
        "remote_media_urls_logged": False,
        **request_evidence,
        "request_telemetry": {
            "approval_reference": run.approval_reference,
            "request_limits": None,
            "host_allowlist": None,
        },
    }
    return data, evidence, cookie_header


def _resolve_douyin(run: PlatformRun) -> ResolvedSource:
    profile = _douyin_profile_identity(run)
    probe = _probe_douyin_live(run, profile)
    if probe.status.status != 1:
        probe.evidence["status"] = "NOT_LIVE"
        raise PlatformError(
            ErrorCode.NOT_LIVE,
            "Douyin target is not currently live",
            retryable=False,
            details={"status_query": probe.evidence},
        )
    if probe.room is None or probe.room.status != 2:
        probe.evidence["status"] = "NOT_LIVE"
        raise PlatformError(
            ErrorCode.NOT_LIVE,
            "Douyin room reflow did not report a live room",
            retryable=False,
        )
    live_url = f"https://live.douyin.com/{probe.room.web_rid}"
    data, evidence, cookie_header = _douyin_stream_data(
        run,
        live_url,
        profile.evidence,
    )
    if data.status != 2:
        evidence["status"] = "NOT_LIVE"
        raise PlatformError(
            ErrorCode.NOT_LIVE,
            "Douyin target is not currently live",
            retryable=False,
        )
    if data.provider_room_id != probe.room.provider_room_id:
        evidence["status"] = "LIVE_SESSION_CHANGED"
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            "Douyin live session changed before web/enter validation",
            retryable=True,
        )
    if run.douyin_media_preference not in {"flv", "hls"}:
        raise PlatformError(
            ErrorCode.INVALID_INPUT,
            "Douyin media preference must be flv or hls",
            retryable=False,
        )
    candidate = select_douyin_media_candidate(
        data,
        preferred_protocol=cast("Literal['FLV', 'HLS']", run.douyin_media_preference.upper()),
    )
    if candidate is None:
        raise PlatformError(
            ErrorCode.UNSUPPORTED_LIVE_FORMAT,
            "Douyin live response contained no playable media candidate",
            retryable=False,
        )
    source_url = candidate.access_reference.get_secret_value()
    private_headers = (("Cookie", cookie_header),) if cookie_header else ()
    evidence.update(
        {
            "status": "LIVE_MEDIA_SOURCE_OBSERVED",
            "binding_state": "VERIFIED",
            "web_rid": probe.room.web_rid,
            "web_rid_source": "DOUYIN_REFLOW",
            "user_id": profile.user_id,
            "provider_room_id": probe.room.provider_room_id,
            "status_query": probe.evidence,
            "selected_protocol": candidate.protocol,
            "selected_quality": candidate.quality,
            "selected_media_scheme": urlsplit(source_url).scheme.lower(),
            "selected_media_host": (urlsplit(source_url).hostname or "").lower().rstrip("."),
        }
    )
    return ResolvedSource(
        source=MediaSource(
            remote_url=source_url,
            referer=live_url,
            private_headers=private_headers,
            allow_http=True,
        ),
        evidence=evidence,
    )


def _probe_bilibili_live_status(
    run: PlatformRun,
    *,
    room_id: int,
    profile: dict[str, Any],
) -> tuple[LiveSnapshot, dict[str, Any]]:
    data, evidence, live_url = _bilibili_room_play_info(
        run,
        requested_room_id=room_id,
        profile=profile,
    )
    live_status = data.get("live_status")
    state = _bilibili_live_state(live_status)
    observed_at = datetime.now(UTC)
    evidence.update(
        {
            "provider_state": state.value,
            "provider_state_reason": (
                "ROUND_PLAYBACK"
                if live_status == 2
                else state.value
                if state != LiveState.UNKNOWN
                else "UNRECOGNIZED_LIVE_STATUS"
            ),
            "canonical_url": live_url,
            "status_checked_at": observed_at.isoformat(),
        }
    )
    return (
        LiveSnapshot(
            platform=Platform.BILIBILI,
            account_id=str(profile.get("expected_uid") or room_id),
            room_id=str(room_id),
            state=state,
            observed_at=observed_at,
            title=(
                str(data.get("title"))[:200]
                if isinstance(data.get("title"), str) and data.get("title")
                else None
            ),
            evidence_kind="AUTHORIZED_BROWSER_CONTEXT_API",
        ),
        evidence,
    )


def _probe_douyin_live_status(
    run: PlatformRun,
    *,
    profile: DouyinProfileIdentity,
) -> tuple[LiveSnapshot, dict[str, Any]]:
    probe = _probe_douyin_live(run, profile)
    state = (
        LiveState.LIVE
        if probe.status.status == 1 and probe.room is not None and probe.room.status == 2
        else LiveState.OFFLINE
        if probe.status.status == 0
        else LiveState.UNKNOWN
    )
    web_rid = probe.room.web_rid if probe.room is not None else profile.web_rid
    evidence = {
        **probe.evidence,
        "provider_state": state.value,
        "status_checked_at": probe.status.observed_at.isoformat(),
    }
    return (
        LiveSnapshot(
            platform=Platform.DOUYIN,
            account_id=profile.user_id,
            web_rid=web_rid,
            state=state,
            observed_at=probe.status.observed_at,
            provider_session_id=(
                probe.status.provider_room_id if state == LiveState.LIVE else None
            ),
            title=(probe.room.title[:200] if probe.room and probe.room.title else None),
            evidence_kind="DOUYIN_USER_LIVE_STATUS",
        ),
        evidence,
    )


def _build_live_status_probe(
    run: PlatformRun,
) -> Callable[[], tuple[LiveSnapshot, dict[str, Any]]]:
    session = _bootstrap_session(run)
    auth_preflight = (
        session.auth
        if session is not None
        else _auth_preflight(
            platform=run.platform,
            target_url=run.target_url,
            state_dir=run.state_dir,
            key_file=run.key_file,
            credential_id=run.credential_id,
        )
    )
    session_evidence = _session_evidence(session)
    if run.platform == Platform.BILIBILI:
        room_id, bilibili_profile = _bilibili_room_id(run)

        def probe_bilibili() -> tuple[LiveSnapshot, dict[str, Any]]:
            snapshot, evidence = _probe_bilibili_live_status(
                run,
                room_id=room_id,
                profile=bilibili_profile,
            )
            evidence["auth_preflight"] = auth_preflight
            evidence["session"] = session_evidence
            return snapshot, evidence

        return probe_bilibili

    douyin_profile = _douyin_profile_identity(run)

    def probe_douyin() -> tuple[LiveSnapshot, dict[str, Any]]:
        snapshot, evidence = _probe_douyin_live_status(run, profile=douyin_profile)
        evidence["auth_preflight"] = auth_preflight
        evidence["session"] = session_evidence
        return snapshot, evidence

    return probe_douyin


class _CallbackLiveStatusAdapter:
    def __init__(
        self,
        probe: Callable[[], tuple[LiveSnapshot, dict[str, Any]]],
    ) -> None:
        self.probe = probe
        self.last_evidence: dict[str, Any] = {}

    async def get_live_status(
        self,
        account_id: str,
        *,
        room_id: str | None = None,
        web_rid: str | None = None,
    ) -> LiveSnapshot:
        del account_id, room_id, web_rid
        self.last_evidence = {}
        snapshot, evidence = await asyncio.to_thread(self.probe)
        self.last_evidence = evidence
        return snapshot


def _monitor_event(
    *,
    poll_index: int,
    result: LivePollResult,
    recording: dict[str, Any] | None,
) -> dict[str, Any]:
    event = {
        "poll_index": poll_index,
        "checked_at": _now(),
        "provider_state": result.transition.provider_state.value,
        "phase": result.transition.phase.value,
        "action": result.transition.action.value,
        "session_key": result.transition.session_key,
        "previous_session_key": result.transition.previous_session_key,
        "offline_elapsed_s": result.transition.offline_elapsed_s,
        "status_latency_ms": result.latency_ms,
        "error": result.error.to_public_dict() if result.error is not None else None,
    }
    if recording is not None:
        event["recording"] = recording
    return event


def _run_live_monitor(
    run: PlatformRun,
    *,
    status_probe: Callable[[], tuple[LiveSnapshot, dict[str, Any]]],
    recorder: Callable[[PlatformRun], Path] | None = None,
    sleeper: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> Path:
    run.output_dir.mkdir(parents=True, exist_ok=True)
    path = run.output_dir / f"{run.platform.value}-live-monitor.json"
    policy = LiveMonitorPolicy(
        poll_interval_s=run.monitor_poll_interval_s,
        offline_confirmation_s=run.monitor_offline_confirmation_s,
    )
    adapter = _CallbackLiveStatusAdapter(status_probe)
    metrics = LivePollMetrics()
    poller = LiveMonitorPoller(
        adapter,
        account_id=run.credential_id or run.target_url,
        policy=policy,
        clock=clock,
        tracker=LiveSessionTracker(policy.offline_confirmation_s),
        metrics=metrics,
    )
    events: list[dict[str, Any]] = []
    recordings: list[dict[str, Any]] = []
    attempted_session_keys: set[str] = set()
    started = clock()
    stopped_reason = "MAX_POLLS" if run.monitor_max_polls > 0 else "MAX_DURATION"
    record_live = recorder or record
    last_provider_state = "UNKNOWN"
    while True:
        if run.monitor_max_polls > 0 and len(events) >= run.monitor_max_polls:
            stopped_reason = "MAX_POLLS"
            break
        if clock() - started >= run.monitor_max_duration_s:
            stopped_reason = "MAX_DURATION"
            break
        result = asyncio.run(poller.poll_once())
        recording: dict[str, Any] | None = None
        if (
            run.monitor_record_on_live
            and result.snapshot is not None
            and result.snapshot.state == LiveState.LIVE
            and result.transition.session_key is not None
            and result.transition.session_key not in attempted_session_keys
        ):
            attempted_session_keys.add(result.transition.session_key)
            recording = {
                "status": "STARTED",
                "session_key": result.transition.session_key,
                "attempted_at": _now(),
            }
            try:
                recording_path = record_live(run)
            except Exception as exc:
                recording.update(
                    {
                        "status": "FAILED",
                        "completed_at": _now(),
                        "error": (
                            exc.to_public_dict()
                            if isinstance(exc, PlatformError)
                            else {"message": redact_sensitive_text(exc)}
                        ),
                    }
                )
            else:
                recording_payload: dict[str, Any] = {}
                try:
                    decoded = json.loads(recording_path.read_text(encoding="utf-8"))
                    if isinstance(decoded, dict):
                        recording_payload = cast(dict[str, Any], decoded)
                except (OSError, json.JSONDecodeError):
                    recording_payload = {}
                recording_status = str(recording_payload.get("status", "UNKNOWN"))
                recording.update(
                    {
                        "status": "PASS" if recording_status == "PASS" else "FAILED",
                        "recording_status": recording_status,
                        "failed_checks": (
                            sorted(
                                key
                                for key, value in _as_dict(recording_payload.get("checks")).items()
                                if value is False
                            )
                            if recording_status != "PASS"
                            else []
                        ),
                        "completed_at": _now(),
                        "evidence": str(recording_path),
                    }
                )
            recordings.append(recording)
        events.append(
            _monitor_event(
                poll_index=len(events) + 1,
                result=result,
                recording=recording,
            )
        )
        last_provider_state = result.transition.provider_state.value
        _write_json(
            path,
            {
                "status": "RUNNING",
                "platform": run.platform.value,
                "approval_reference": run.approval_reference,
                "poll_interval_s": policy.poll_interval_s,
                "offline_confirmation_s": policy.offline_confirmation_s,
                "current_provider_state": result.transition.provider_state.value,
                "current_session_phase": result.transition.phase.value,
                "current_session_key": result.transition.session_key,
                "status_latency_p95_ms": metrics.p95_ms,
                "status_sample_count": len(metrics.status_latencies_ms),
                "poll_count": len(events),
                "events": events,
                "recordings": recordings,
                "last_status_evidence": adapter.last_evidence,
                "remote_media_urls_logged": False,
                "updated_at": _now(),
            },
        )
        if run.monitor_max_polls > 0 and len(events) >= run.monitor_max_polls:
            stopped_reason = "MAX_POLLS"
            break
        if clock() - started >= run.monitor_max_duration_s:
            stopped_reason = "MAX_DURATION"
            break
        sleeper(poller.next_delay_s(result))

    final_payload = {
        "status": "STOPPED",
        "stopped_reason": stopped_reason,
        "platform": run.platform.value,
        "approval_reference": run.approval_reference,
        "poll_interval_s": policy.poll_interval_s,
        "offline_confirmation_s": policy.offline_confirmation_s,
        "current_provider_state": last_provider_state,
        "current_session_phase": poller.tracker.phase.value,
        "current_session_key": poller.tracker.session_key,
        "status_latency_p95_ms": metrics.p95_ms,
        "status_sample_count": len(metrics.status_latencies_ms),
        "poll_count": len(events),
        "events": events,
        "recordings": recordings,
        "last_status_evidence": adapter.last_evidence,
        "remote_media_urls_logged": False,
        "completed_at": _now(),
    }
    _write_json(path, final_payload)
    return path


def monitor(run: PlatformRun) -> Path:
    if run.monitor_poll_interval_s <= 0:
        raise ValueError("monitor-poll-interval-s must be positive")
    if run.monitor_offline_confirmation_s <= 0:
        raise ValueError("monitor-offline-confirmation-s must be positive")
    if run.monitor_max_polls < 0:
        raise ValueError("monitor-max-polls must be non-negative")
    if run.monitor_max_duration_s <= 0:
        raise ValueError("monitor-max-duration-s must be positive")
    status_probe = _build_live_status_probe(run)
    return _run_live_monitor(run, status_probe=status_probe)


def resolve_source(run: PlatformRun) -> ResolvedSource:
    session = _bootstrap_session(run)
    auth_preflight = (
        session.auth
        if session is not None
        else _auth_preflight(
            platform=run.platform,
            target_url=run.target_url,
            state_dir=run.state_dir,
            key_file=run.key_file,
            credential_id=run.credential_id,
        )
    )
    resolved = _resolve_bilibili(run) if run.platform == Platform.BILIBILI else _resolve_douyin(run)
    resolved.evidence["auth_preflight"] = auth_preflight
    resolved.evidence["session"] = _session_evidence(session)
    return resolved


def auth_check(run: PlatformRun) -> Path:
    run.output_dir.mkdir(parents=True, exist_ok=True)
    path = run.output_dir / f"{run.platform.value}-auth-check.json"
    checked_at = _now()
    try:
        session = _bootstrap_session(run)
        evidence = (
            session.auth
            if session is not None
            else _auth_preflight(
                platform=run.platform,
                target_url=run.target_url,
                state_dir=run.state_dir,
                key_file=run.key_file,
                credential_id=run.credential_id,
            )
        )
        result = {
            **evidence,
            "status": "VALID",
            "credential_usable": True,
            "live_provider_state": "NOT_QUERIED",
            "checked_at": checked_at,
            "approval_reference": run.approval_reference,
            "session": _session_evidence(session),
        }
    except PlatformError as exc:
        result = {
            "status": exc.code.value,
            "platform": run.platform.value,
            "credential_usable": False,
            "live_provider_state": "UNKNOWN",
            "requires_rescan": exc.code == ErrorCode.AUTH_EXPIRED,
            "permission_review": exc.code == ErrorCode.PERMISSION_DENIED,
            "error": exc.to_public_dict(),
            "checked_at": checked_at,
            "approval_reference": run.approval_reference,
            "credential_values_logged": False,
        }
    _write_json(path, result)
    return path


def bind(run: PlatformRun) -> Path:
    run.output_dir.mkdir(parents=True, exist_ok=True)
    path = run.output_dir / f"{run.platform.value}-room-binding.json"
    evidence: dict[str, Any]
    canonical_url: str | None
    try:
        session = _bootstrap_session(run)
        auth_preflight = (
            session.auth
            if session is not None
            else _auth_preflight(
                platform=run.platform,
                target_url=run.target_url,
                state_dir=run.state_dir,
                key_file=run.key_file,
                credential_id=run.credential_id,
            )
        )
        session_evidence = _session_evidence(session)
        if run.platform == Platform.BILIBILI:
            bilibili_data, evidence, canonical_url = _bilibili_room_data(run)
            live_status = bilibili_data.get("live_status")
            room = _as_dict(evidence.get("room"))
            evidence.update(
                {
                    "session": session_evidence,
                    "binding_mode": "AUTO",
                    "binding_state": "VERIFIED",
                    "room_id": room.get("room_id"),
                    "room_id_source": room.get("room_id_source"),
                    "provider_state": (_bilibili_live_state(live_status).value),
                    "provider_state_reason": ("ROUND_PLAYBACK" if live_status == 2 else None),
                    "canonical_url": canonical_url,
                }
            )
        else:
            profile = _douyin_profile_identity(run)
            canonical_url = (
                f"https://live.douyin.com/{profile.web_rid}"
                if profile.web_rid is not None
                else None
            )
            evidence = {
                **profile.evidence,
                "session": session_evidence,
                "status": "IDENTITY_RESOLVED",
                "completed_at": _now(),
                "binding_mode": "AUTO",
                "binding_state": ("VERIFIED" if profile.web_rid is not None else "UNRESOLVED"),
                "identity_state": "VERIFIED",
                "user_id": profile.user_id,
                "web_rid": profile.web_rid,
                "room_id_source": ("DOUYIN_PROFILE" if profile.web_rid is not None else None),
                "canonical_url": canonical_url,
                "provider_state": "UNKNOWN",
                "provider_room_id": None,
            }
            evidence["auth_preflight"] = auth_preflight
            _write_json(path, evidence)
            try:
                probe = _probe_douyin_live(run, profile)
            except PlatformError as exc:
                evidence.update(
                    {
                        "status": "IDENTITY_RESOLVED_STATUS_UNKNOWN",
                        "status_query_result": "UNKNOWN",
                        "status_query_error": exc.to_public_dict(),
                    }
                )
                if exc.code == ErrorCode.TARGET_MISMATCH:
                    evidence["binding_state"] = "INVALID"
                elif profile.web_rid is not None:
                    evidence["binding_state"] = "VERIFIED"
            else:
                provider_state = (
                    "LIVE"
                    if probe.status.status == 1
                    and probe.room is not None
                    and probe.room.status == 2
                    else "OFFLINE"
                    if probe.status.status == 0
                    else "UNKNOWN"
                )
                if probe.room is not None:
                    canonical_url = f"https://live.douyin.com/{probe.room.web_rid}"
                    evidence["binding_state"] = "VERIFIED"
                    evidence["web_rid"] = probe.room.web_rid
                    evidence["room_id_source"] = "DOUYIN_REFLOW"
                    evidence["canonical_url"] = canonical_url
                evidence.update(
                    {
                        "status": (
                            "ROOM_RESOLVED"
                            if provider_state == "LIVE"
                            else "IDENTITY_RESOLVED_STATUS_QUERIED"
                        ),
                        "status_query_result": provider_state,
                        "provider_state": provider_state,
                        "status_live_flag": probe.status.status,
                        "provider_status": (probe.room.status if probe.room is not None else None),
                        "provider_room_id": probe.status.provider_room_id,
                        "anchor_name": (probe.room.anchor_name if probe.room is not None else None),
                        "anchor_sec_uid": (
                            probe.room.anchor_sec_uid if probe.room is not None else None
                        ),
                        "title": probe.room.title if probe.room is not None else None,
                        "status_query": probe.evidence,
                        "web_enter_queried_during_bind": False,
                        "remote_media_urls_logged": False,
                    }
                )
        evidence["auth_preflight"] = auth_preflight
    except PlatformError as exc:
        _write_json(
            path,
            {
                "status": "BLOCKED_OR_FAILED",
                "platform": run.platform.value,
                "binding_state": "UNRESOLVED",
                "provider_state": "UNKNOWN",
                "error": exc.to_public_dict(),
                "completed_at": _now(),
            },
        )
        raise
    _write_json(path, evidence)
    return path


def discover(run: PlatformRun) -> Path:
    run.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        resolved = resolve_source(run)
    except Exception as exc:
        path = run.output_dir / f"{run.platform.value}-live-discovery-failure.json"
        provider_state = (
            "OFFLINE"
            if isinstance(exc, PlatformError) and exc.code == ErrorCode.NOT_LIVE
            else "UNKNOWN"
        )
        _write_json(
            path,
            {
                "status": "BLOCKED_OR_FAILED",
                "platform": run.platform.value,
                "provider_state": provider_state,
                "completed_at": _now(),
                "error_type": type(exc).__name__,
                "error": (
                    exc.to_public_dict()
                    if isinstance(exc, PlatformError)
                    else {"message": redact_sensitive_text(exc)}
                ),
                "request_telemetry": {
                    "approval_reference": run.approval_reference,
                    "request_limits": None,
                    "host_allowlist": None,
                },
                "remote_media_url_logged": False,
            },
        )
        raise
    path = run.output_dir / f"{run.platform.value}-live-discovery.json"
    _write_json(path, resolved.evidence)
    return path


def record(run: PlatformRun) -> Path:
    run.output_dir.mkdir(parents=True, exist_ok=True)
    resolved = resolve_source(run)
    _write_json(
        run.output_dir / f"{run.platform.value}-live-discovery.json",
        resolved.evidence,
    )
    return run_live_recording(
        LiveRecordingRun(
            source=resolved.source,
            output_dir=run.output_dir,
            media_dir=run.media_dir,
            approval_reference=run.approval_reference,
            duration_s=run.duration_s,
        )
    )


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="POC-03 Stage B2 live room binding/discovery/monitoring/recording"
    )
    parser.add_argument(
        "--mode",
        choices=["auth", "bind", "discover", "monitor", "record"],
        required=True,
    )
    parser.add_argument("--platform", required=True, choices=[item.value for item in Platform])
    parser.add_argument("--target-url", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--media-dir", required=True, type=Path)
    parser.add_argument("--approval-reference", required=True)
    parser.add_argument("--credential-id")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--duration-s", type=int, default=180)
    parser.add_argument("--media-preference", choices=["auto", "flv", "hls"], default="auto")
    parser.add_argument("--douyin-media", choices=["flv", "hls"], default="flv")
    parser.add_argument(
        "--douyin-status-cookie-compare",
        action=argparse.BooleanOptionalAction,
        default=False,
    )
    parser.add_argument("--auto-login", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--login-timeout-s", type=int, default=900)
    parser.add_argument("--monitor-poll-interval-s", type=float, default=30.0)
    parser.add_argument("--monitor-offline-confirmation-s", type=float, default=120.0)
    parser.add_argument("--monitor-max-polls", type=int, default=0)
    parser.add_argument("--monitor-max-duration-s", type=int, default=3600)
    parser.add_argument(
        "--monitor-record-on-live",
        action=argparse.BooleanOptionalAction,
        default=True,
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.approval_reference.strip():
        raise SystemExit("approval-reference must not be empty")
    run = PlatformRun(
        platform=Platform(args.platform),
        target_url=args.target_url,
        output_dir=args.output_dir,
        media_dir=args.media_dir,
        approval_reference=args.approval_reference,
        state_dir=args.state_dir,
        key_file=args.key_file,
        credential_id=args.credential_id,
        duration_s=args.duration_s,
        media_preference=args.media_preference,
        douyin_media_preference=args.douyin_media,
        douyin_status_cookie_compare=args.douyin_status_cookie_compare,
        auto_login=args.auto_login,
        login_timeout_s=args.login_timeout_s,
        monitor_poll_interval_s=args.monitor_poll_interval_s,
        monitor_offline_confirmation_s=args.monitor_offline_confirmation_s,
        monitor_max_polls=args.monitor_max_polls,
        monitor_max_duration_s=args.monitor_max_duration_s,
        monitor_record_on_live=args.monitor_record_on_live,
    )
    if args.mode == "auth":
        path = auth_check(run)
        payload = json.loads(path.read_text(encoding="utf-8"))
        print(f"{payload['status']}: platform auth evidence={path}")
        return 0 if payload["status"] == "VALID" else 1
    if args.mode == "bind":
        path = bind(run)
        payload = json.loads(path.read_text(encoding="utf-8"))
        print(f"{payload['binding_state']}: live room binding evidence={path}")
        return 0 if payload["binding_state"] == "VERIFIED" else 1
    if args.mode == "discover":
        path = discover(run)
        print(f"PASS: live source discovery evidence={path}")
        return 0
    if args.mode == "monitor":
        path = monitor(run)
        payload = json.loads(path.read_text(encoding="utf-8"))
        print(f"{payload['status']}: live monitor evidence={path}")
        return 0
    path = record(run)
    payload = json.loads(path.read_text(encoding="utf-8"))
    print(f"{payload['status']}: real live recording evidence={path}")
    return 0 if payload["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
