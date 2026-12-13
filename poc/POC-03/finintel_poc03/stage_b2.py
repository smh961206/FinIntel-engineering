from __future__ import annotations

import argparse
import json
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode, urljoin, urlsplit

from playwright.sync_api import Browser, BrowserContext, Playwright, sync_playwright

from .auth import EncryptedStorageStateStore
from .budget_guard import CHROMIUM_NETWORK_SAFETY_ARGS
from .live_recorder import (
    LiveRecordingRun,
    MediaSource,
    run_live_recording,
    validate_external_url,
)
from .models import Platform
from .stage_b import (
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
    live_url: str | None
    output_dir: Path
    media_dir: Path
    approval_reference: str
    state_dir: Path | None = None
    key_file: Path | None = None
    credential_id: str | None = None
    duration_s: int = 180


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


def _storage_state(run: PlatformRun) -> Any:
    if run.state_dir is None and run.key_file is None and run.credential_id is None:
        return None
    if run.state_dir is None or run.key_file is None or run.credential_id is None:
        raise ValueError("credential-id, state-dir and key-file must be supplied together")
    store = EncryptedStorageStateStore(
        root=run.state_dir,
        platform=run.platform,
        credential_id=run.credential_id,
        key_id="poc03-stage-b-v1",
        key=run.key_file.read_bytes(),
    )
    return store.load()


def _bilibili_room_id(run: PlatformRun) -> tuple[int, dict[str, Any]]:
    if run.live_url is not None:
        candidate = urlsplit(run.live_url).path.strip("/").split("/", 1)[0]
        if not candidate.isdigit() or int(candidate) <= 0:
            raise ValueError("explicit Bilibili live URL must contain a numeric room id")
        return int(candidate), {
            "live_url": _safe_route(run.live_url),
            "live_url_source": "explicit_user_authorized_room",
            "target_url": _safe_route(run.target_url),
            "room_id_requires_api_uid_recheck": True,
        }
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
            anchors = cast(
                list[str],
                page.locator("a[href*='live.bilibili.com/']").evaluate_all(
                    "els => els.map(el => el.href)"
                ),
            )
            if not room_id_text:
                for anchor in anchors:
                    candidate = urlsplit(anchor).path.strip("/").split("/", 1)[0]
                    if candidate.isdigit():
                        room_id_text = candidate
                        break
            if not room_id_text.isdigit() or int(room_id_text) <= 0:
                raise RuntimeError("creator profile did not expose a Bilibili live room id")
            return int(room_id_text), {
                "target_url": _safe_route(run.target_url),
                "final_route": _safe_route(page.url),
                "profile_live_hint": live,
                "live_room_url": f"https://live.bilibili.com/{room_id_text}",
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


def _resolve_bilibili(run: PlatformRun) -> ResolvedSource:
    room_id, profile = _bilibili_room_id(run)
    live_url = f"https://live.bilibili.com/{room_id}"
    query = urlencode(
        {
            "room_id": room_id,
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
            data = _as_dict(payload.get("data"))
            playurl = _as_dict(_as_dict(data.get("playurl_info")).get("playurl"))
            candidates: list[tuple[int, str, str]] = []
            summaries: list[dict[str, Any]] = []
            observed_hosts: set[str] = set()
            for stream_raw in _as_list(playurl.get("stream")):
                stream = _as_dict(stream_raw)
                for format_raw in _as_list(stream.get("format")):
                    format_info = _as_dict(format_raw)
                    for codec_raw in _as_list(format_info.get("codec")):
                        codec = _as_dict(codec_raw)
                        hosts = [_as_dict(item) for item in _as_list(codec.get("url_info"))]
                        host_names = sorted(
                            {
                                str(urlsplit(str(item.get("host", ""))).hostname or "").lower()
                                for item in hosts
                            }
                            - {""}
                        )
                        observed_hosts.update(host_names)
                        summaries.append(
                            {
                                "protocol": stream.get("protocol_name"),
                                "format": format_info.get("format_name"),
                                "codec": codec.get("codec_name"),
                                "current_qn": codec.get("current_qn"),
                                "drm": bool(codec.get("drm")),
                                "hosts": host_names,
                            }
                        )
                        if (
                            stream.get("protocol_name") == "http_stream"
                            and format_info.get("format_name") == "flv"
                            and codec.get("codec_name") == "avc"
                            and not bool(codec.get("drm"))
                            and hosts
                        ):
                            host = str(hosts[0].get("host", ""))
                            source_url = (
                                host
                                + str(codec.get("base_url", ""))
                                + str(hosts[0].get("extra", ""))
                            )
                            qn = int(codec.get("current_qn") or 0)
                            candidates.append((qn, source_url, host))
            evidence: dict[str, Any] = {
                "status": "LIVE_API_OBSERVED",
                "platform": "bilibili",
                "completed_at": _now(),
                "profile": profile,
                "live_url": live_url,
                "api_redirects": redirects,
                "api_latency_ms": latency_ms,
                "platform_code": payload.get("code"),
                "room": {
                    "room_id": data.get("room_id"),
                    "short_id": data.get("short_id"),
                    "uid": data.get("uid"),
                    "live_status": data.get("live_status"),
                    "is_hidden": data.get("is_hidden"),
                    "is_locked": data.get("is_locked"),
                    "encrypted": data.get("encrypted"),
                },
                "streams": summaries,
                "observed_media_hosts": sorted(observed_hosts),
                "remote_media_urls_logged": False,
                "request_telemetry": {
                    "approval_reference": run.approval_reference,
                    "request_limits": None,
                    "host_allowlist": None,
                },
            }
            if profile.get("room_id_requires_api_uid_recheck") is True:
                expected_uid = urlsplit(run.target_url).path.strip("/").split("/", 1)[-1]
                actual_uid = str(data.get("uid") or "")
                evidence["target_uid_recheck"] = {
                    "expected_uid": expected_uid,
                    "actual_uid": actual_uid,
                    "matches": expected_uid == actual_uid,
                }
                if expected_uid != actual_uid:
                    evidence["status"] = "TARGET_UID_MISMATCH"
                    _write_json(run.output_dir / "bilibili-live-api.json", evidence)
                    raise RuntimeError("Bilibili live room uid does not match the target profile")
            if data.get("live_status") != 1:
                evidence["status"] = "NOT_LIVE"
                _write_json(run.output_dir / "bilibili-live-api.json", evidence)
                raise RuntimeError("Bilibili target is not currently live")
            if not candidates:
                evidence["status"] = "NO_AVC_FLV_SOURCE"
                _write_json(run.output_dir / "bilibili-live-api.json", evidence)
                raise RuntimeError("Bilibili live API did not expose an authorized AVC FLV source")
            _qn, source_url, host = min(candidates, key=lambda item: item[0])
            evidence["selected_protocol"] = "FLV"
            evidence["selected_codec"] = "H.264"
            evidence["selected_media_host"] = (urlsplit(source_url).hostname or "").lower()
            evidence["selected_quality_qn"] = _qn
            return ResolvedSource(
                source=MediaSource(
                    remote_url=source_url,
                    referer=live_url,
                    origin="https://live.bilibili.com",
                ),
                evidence=evidence,
            )
        finally:
            context.close()
            browser.close()


def _douyin_live_url(run: PlatformRun) -> tuple[str, dict[str, Any]]:
    if run.live_url is not None:
        return run.live_url, {
            "live_url": _safe_route(run.live_url),
            "live_url_source": "explicit_run_parameter",
        }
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
            live_url = next(
                (
                    anchor
                    for anchor in anchors
                    if len(urlsplit(anchor).path.strip("/").split("/", 1)) == 1
                ),
                None,
            )
            if live_url is None:
                raise RuntimeError("Douyin creator profile did not expose an active live room")
            return live_url, {
                "target_url": _safe_route(run.target_url),
                "final_route": _safe_route(page.url),
                "live_url": _safe_route(live_url),
                "live_url_source": "creator_profile_link",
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


def _resolve_douyin(run: PlatformRun) -> ResolvedSource:
    live_url, profile = _douyin_live_url(run)
    storage_state = _storage_state(run)
    with sync_playwright() as playwright:
        browser = _launch_browser(playwright)
        context = _new_context(browser, storage_state=storage_state)
        meter = RequestMeter()
        context.on("request", meter.request)
        context.on("response", meter.response)
        page = context.new_page()
        try:
            page.goto(live_url, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_timeout(10_000)
            flv_urls = [
                url for url in meter.media_urls if urlsplit(url).path.lower().endswith(".flv")
            ]
            if not flv_urls:
                _write_json(
                    run.output_dir / "douyin-live-media.json",
                    {
                        "status": "NO_FLV_SOURCE_OBSERVED",
                        "platform": "douyin",
                        "completed_at": _now(),
                        "profile": profile,
                        "live_url": _safe_route(live_url),
                        "observed_media_hosts": sorted(
                            {
                                (urlsplit(url).hostname or "").lower()
                                for url in meter.media_urls
                                if urlsplit(url).hostname
                            }
                        ),
                        "network": meter.payload(),
                        "request_telemetry": {
                            "approval_reference": run.approval_reference,
                            "request_limits": None,
                            "host_allowlist": None,
                        },
                        "remote_media_url_logged": False,
                    },
                )
                raise RuntimeError("Douyin live page did not expose an FLV media source")
            source_url = flv_urls[0]
            host = (urlsplit(source_url).hostname or "").lower().rstrip(".")
            evidence: dict[str, Any] = {
                "status": "LIVE_MEDIA_SOURCE_OBSERVED",
                "platform": "douyin",
                "completed_at": _now(),
                "profile": profile,
                "live_url": _safe_route(live_url),
                "selected_protocol": "FLV",
                "selected_media_host": host,
                "page_title": page.title()[:200],
                "network": meter.payload(),
                "request_telemetry": {
                    "approval_reference": run.approval_reference,
                    "request_limits": None,
                    "host_allowlist": None,
                },
                "remote_media_urls_logged": False,
            }
            return ResolvedSource(
                source=MediaSource(
                    remote_url=source_url,
                    referer=live_url,
                ),
                evidence=evidence,
            )
        finally:
            context.close()
            browser.close()


def resolve_source(run: PlatformRun) -> ResolvedSource:
    if run.platform == Platform.BILIBILI:
        return _resolve_bilibili(run)
    return _resolve_douyin(run)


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
                "completed_at": _now(),
                "error_type": type(exc).__name__,
                "error": str(exc)[:300],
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
    parser = argparse.ArgumentParser(description="POC-03 Stage B2 bounded live discovery/recording")
    parser.add_argument("--mode", choices=["discover", "record"], required=True)
    parser.add_argument("--platform", required=True, choices=[item.value for item in Platform])
    parser.add_argument("--target-url", required=True)
    parser.add_argument("--live-url")
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--media-dir", required=True, type=Path)
    parser.add_argument("--approval-reference", required=True)
    parser.add_argument("--credential-id")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--duration-s", type=int, default=180)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    if not args.approval_reference.strip():
        raise SystemExit("approval-reference must not be empty")
    run = PlatformRun(
        platform=Platform(args.platform),
        target_url=args.target_url,
        live_url=args.live_url,
        output_dir=args.output_dir,
        media_dir=args.media_dir,
        approval_reference=args.approval_reference,
        state_dir=args.state_dir,
        key_file=args.key_file,
        credential_id=args.credential_id,
        duration_s=args.duration_s,
    )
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
