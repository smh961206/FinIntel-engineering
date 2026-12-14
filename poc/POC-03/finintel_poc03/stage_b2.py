from __future__ import annotations

import argparse
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from urllib.parse import urlencode, urljoin, urlsplit

from playwright.sync_api import Browser, BrowserContext, Page, Playwright, sync_playwright

from .auth import EncryptedStorageStateStore
from .budget_guard import CHROMIUM_NETWORK_SAFETY_ARGS
from .douyin_web import (
    DouyinWebStreamData,
    normalize_douyin_live_url,
    parse_douyin_web_enter_payload,
    select_douyin_media_candidate,
    validate_douyin_stream_owner,
)
from .live_recorder import (
    LiveRecordingRun,
    MediaSource,
    run_live_recording,
    validate_external_url,
)
from .models import ErrorCode, Platform, PlatformError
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
    auto_login: bool = False
    login_timeout_s: int = 900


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
        args=list(CHROMIUM_NETWORK_SAFETY_ARGS),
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
    return store.load()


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


def _douyin_web_rid(run: PlatformRun) -> tuple[str, dict[str, Any]]:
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
            if web_rid is None:
                raise PlatformError(
                    ErrorCode.PLATFORM_UNAVAILABLE,
                    "Douyin creator profile did not expose a web_rid",
                    retryable=True,
                )
            live_url = f"https://live.douyin.com/{web_rid}"
            return web_rid, {
                "target_url": _safe_route(run.target_url),
                "expected_sec_uid": expected_sec_uid,
                "final_route": _safe_route(page.url),
                "live_url": _safe_route(live_url),
                "web_rid_source": "DOUYIN_PROFILE",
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


def _douyin_live_url(run: PlatformRun) -> tuple[str, dict[str, Any]]:
    web_rid, profile = _douyin_web_rid(run)
    return f"https://live.douyin.com/{web_rid}", profile


def _douyin_provider_state(status: int) -> str:
    if status == 2:
        return "LIVE"
    if status == 0:
        return "OFFLINE"
    return "UNKNOWN"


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
    live_url, profile = _douyin_live_url(run)
    data, evidence, cookie_header = _douyin_stream_data(run, live_url, profile)
    if data.status != 2:
        evidence["status"] = "NOT_LIVE"
        raise PlatformError(
            ErrorCode.NOT_LIVE,
            "Douyin target is not currently live",
            retryable=False,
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
                    "provider_state": (
                        "LIVE" if live_status == 1 else "OFFLINE" if live_status == 0 else "UNKNOWN"
                    ),
                    "canonical_url": canonical_url,
                }
            )
        else:
            web_rid, profile = _douyin_web_rid(run)
            canonical_url = f"https://live.douyin.com/{web_rid}"
            evidence = {
                **profile,
                "session": session_evidence,
                "status": "WEB_RID_RESOLVED",
                "completed_at": _now(),
                "binding_mode": "AUTO",
                "binding_state": "VERIFIED",
                "web_rid": web_rid,
                "room_id_source": "DOUYIN_PROFILE",
                "canonical_url": canonical_url,
                "provider_state": "UNKNOWN",
                "provider_room_id": None,
            }
            evidence["auth_preflight"] = auth_preflight
            _write_json(path, evidence)
            try:
                douyin_data, status_evidence, _cookie_header = _douyin_stream_data(
                    run,
                    canonical_url,
                    profile,
                )
            except PlatformError as exc:
                evidence.update(
                    {
                        "status": "WEB_RID_RESOLVED_STATUS_UNKNOWN",
                        "status_query_result": "UNKNOWN",
                        "status_query_error": exc.to_public_dict(),
                    }
                )
                if exc.code == ErrorCode.TARGET_MISMATCH:
                    evidence["binding_state"] = "INVALID"
            else:
                provider_state = _douyin_provider_state(douyin_data.status)
                evidence.update(
                    {
                        "status": "ROOM_RESOLVED",
                        "status_query_result": provider_state,
                        "provider_state": provider_state,
                        "provider_status": douyin_data.status,
                        "provider_room_id": douyin_data.provider_room_id,
                        "anchor_name": douyin_data.anchor_name,
                        "anchor_sec_uid": douyin_data.anchor_sec_uid,
                        "title": douyin_data.title,
                        "web_enter_mode": status_evidence.get("web_enter_mode"),
                        "web_enter_observed": status_evidence.get("web_enter_observed"),
                        "a_bogus_present": status_evidence.get("a_bogus_present"),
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
        _write_json(
            path,
            {
                "status": "BLOCKED_OR_FAILED",
                "platform": run.platform.value,
                "provider_state": "UNKNOWN",
                "completed_at": _now(),
                "error_type": type(exc).__name__,
                "error": (
                    exc.to_public_dict()
                    if isinstance(exc, PlatformError)
                    else {"message": str(exc)[:300]}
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
        description="POC-03 Stage B2 live room binding/discovery/recording"
    )
    parser.add_argument("--mode", choices=["auth", "bind", "discover", "record"], required=True)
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
    parser.add_argument("--auto-login", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--login-timeout-s", type=int, default=900)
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
        auto_login=args.auto_login,
        login_timeout_s=args.login_timeout_s,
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
    path = record(run)
    payload = json.loads(path.read_text(encoding="utf-8"))
    print(f"{payload['status']}: real live recording evidence={path}")
    return 0 if payload["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
