from __future__ import annotations

import argparse
import hashlib
import json
import re
import secrets
import time
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, cast
from urllib.parse import urlencode, urljoin, urlsplit

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Request,
    Response,
    sync_playwright,
)
from segno import make as make_qr

from .auth import EncryptedStorageStateStore
from .budget_guard import (
    BudgetDenied,
    BudgetedMediaDownloader,
    BudgetedPlaywrightApiClient,
    DenialReason,
    RequestBudgetGuard,
    RequestCategory,
    SQLiteBudgetLedger,
    guarded_browser_context,
    guarded_browser_launch,
)
from .models import Platform

MEDIA_SUFFIXES = (".flv", ".m3u8", ".m4s", ".mp4", ".mpd", ".ts", ".webm")
BUSINESS_HOSTS = frozenset(
    {
        "api.bilibili.com",
        "api.live.bilibili.com",
        "api.vc.bilibili.com",
        "live.douyin.com",
        "passport.bilibili.com",
        "www-hj.douyin.com",
        "www.douyin.com",
    }
)
CAPTURE_PATHS = (
    "/aweme/v1/web/aweme/detail/",
    "/aweme/v1/web/aweme/post/",
    "/aweme/v1/web/user/profile/other/",
    "/x/article/view",
    "/x/article/viewinfo",
    "/x/player/playurl",
    "/x/player/v2",
    "/x/polymer/web-dynamic/v1/feed/space",
    "/x/space/navnum",
    "/x/space/wbi/acc/info",
    "/x/space/wbi/arc/search",
    "/x/space/wbi/article",
    "/x/web-interface/view",
    "/xlive/web-room/v2/index/getRoomPlayInfo",
)


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _safe_route(url: str) -> str:
    parsed = urlsplit(url)
    return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"


def _is_media_request(request: Request) -> bool:
    path = urlsplit(request.url).path.lower()
    return request.resource_type == "media" or path.endswith(MEDIA_SUFFIXES)


@dataclass
class RequestMeter:
    browser_resources: int = 0
    business_requests: int = 0
    auxiliary_requests: int = 0
    media_requests: int = 0
    responses_by_status: Counter[str] = field(default_factory=Counter)
    hosts: Counter[str] = field(default_factory=Counter)
    json_routes: Counter[str] = field(default_factory=Counter)
    json_documents: dict[str, Any] = field(default_factory=dict)
    json_history: dict[str, list[Any]] = field(default_factory=dict)
    json_capture_errors: Counter[str] = field(default_factory=Counter)
    media_urls: list[str] = field(default_factory=list)
    started_at: float = 0.0

    def request(self, request: Request) -> None:
        host = urlsplit(request.url).hostname or ""
        if host:
            self.hosts[host] += 1
        if request.resource_type in {"xhr", "fetch"} and host in BUSINESS_HOSTS:
            self.business_requests += 1
        elif _is_media_request(request):
            self.media_requests += 1
        else:
            self.browser_resources += 1
            if request.resource_type in {"xhr", "fetch"}:
                self.auxiliary_requests += 1
        if _is_media_request(request) and len(self.media_urls) < 100:
            self.media_urls.append(request.url)

    def response(self, response: Response) -> None:
        self.responses_by_status[str(response.status)] += 1
        content_type = response.headers.get("content-type", "")
        if "json" in content_type and response.request.resource_type in {"xhr", "fetch"}:
            route = _safe_route(response.url)
            self.json_routes[route] += 1
            path = urlsplit(response.url).path
            if len(self.json_documents) < 16 and path in CAPTURE_PATHS:
                try:
                    payload = response.json()
                    self.json_documents[path] = payload
                    history = self.json_history.setdefault(path, [])
                    if len(history) < 8:
                        history.append(payload)
                except Exception as exc:
                    self.json_capture_errors[type(exc).__name__] += 1

    def payload(self) -> dict[str, Any]:
        return {
            "browser_resources": self.browser_resources,
            "business_requests": self.business_requests,
            "auxiliary_requests": self.auxiliary_requests,
            "media_requests": self.media_requests,
            "responses_by_status": dict(sorted(self.responses_by_status.items())),
            "request_hosts": dict(sorted(self.hosts.items())),
            "json_routes": dict(sorted(self.json_routes.items())),
            "json_capture_errors": dict(sorted(self.json_capture_errors.items())),
        }


@dataclass(frozen=True)
class PageProbe:
    platform: Platform
    url: str
    output_dir: Path
    budget: RequestBudgetGuard
    wait_ms: int = 8000


@dataclass(frozen=True)
class LoginRun:
    platform: Platform
    login_url: str
    target_url: str
    credential_id: str
    state_dir: Path
    key_file: Path
    output_dir: Path
    budget: RequestBudgetGuard
    timeout_s: int = 900


@dataclass(frozen=True)
class ResumeRun:
    platform: Platform
    target_url: str
    credential_id: str
    state_dir: Path
    key_file: Path
    output_dir: Path
    budget: RequestBudgetGuard


@dataclass(frozen=True)
class LiveCaptureRun:
    platform: Platform
    live_url: str
    credential_id: str
    state_dir: Path
    key_file: Path
    output_dir: Path
    media_dir: Path
    budget: RequestBudgetGuard
    target_duration_s: int = 90
    max_media_bytes: int = 268_435_456


@dataclass(frozen=True)
class BilibiliLiveProbeRun:
    room_id: int
    live_url: str
    output_dir: Path
    media_dir: Path
    budget: RequestBudgetGuard


@dataclass(frozen=True)
class PublicationProbeRun:
    platform: Platform
    target_url: str
    credential_id: str
    state_dir: Path
    key_file: Path
    output_dir: Path
    budget: RequestBudgetGuard


def _new_context(
    browser: Browser,
    budget: RequestBudgetGuard,
    storage_state: Any = None,
) -> BrowserContext:
    return guarded_browser_context(
        browser,
        budget,
        locale="zh-CN",
        timezone_id="Asia/Shanghai",
        viewport={"width": 1440, "height": 1100},
        device_scale_factor=1,
        storage_state=storage_state,
    )


def _screenshot_name(platform: Platform) -> str:
    return f"{platform.value}-official-page.png"


def _candidate_elements(page: Any) -> list[dict[str, Any]]:
    candidates: list[dict[str, Any]] = []
    locator = page.locator("canvas, img, [class*='qr'], [class*='code'], svg")
    for index in range(locator.count()):
        item = locator.nth(index)
        box = item.bounding_box()
        class_name = (item.get_attribute("class") or "")[:160]
        aria_label = (item.get_attribute("aria-label") or "")[:160]
        alt = (item.get_attribute("alt") or "")[:160]
        visible = item.is_visible()
        large_visual = (
            visible and box is not None and float(box["width"]) >= 80 and float(box["height"]) >= 80
        )
        labelled_visual = "qr" in f"{class_name} {aria_label} {alt}".lower()
        if not large_visual and not labelled_visual:
            continue
        candidates.append(
            {
                "index": index,
                "tag": item.evaluate("node => node.tagName.toLowerCase()"),
                "class": class_name,
                "aria_label": aria_label,
                "alt": alt,
                "visible": visible,
                "bounding_box": box,
            }
        )
        if len(candidates) >= 80:
            break
    return candidates


def _probe(browser: Browser, probe: PageProbe) -> dict[str, Any]:
    context = _new_context(browser, probe.budget)
    meter = RequestMeter()
    context.on("request", meter.request)
    context.on("response", meter.response)
    page = context.new_page()
    navigation_error: str | None = None
    started = datetime.now(UTC)
    try:
        page.goto(probe.url, wait_until="domcontentloaded", timeout=90_000)
        page.wait_for_timeout(probe.wait_ms)
    except Exception as exc:
        navigation_error = f"{type(exc).__name__}: {str(exc)[:300]}"
    probe.output_dir.mkdir(parents=True, exist_ok=True)
    screenshot = probe.output_dir / _screenshot_name(probe.platform)
    page.screenshot(path=str(screenshot), full_page=True)
    title = page.title()
    safe_url = _safe_route(page.url)
    body_text = page.locator("body").inner_text(timeout=5_000)
    visible_text = re.sub(r"\s+", " ", body_text)[:1200]
    result = {
        "platform": probe.platform.value,
        "probe_started_at": started.isoformat(),
        "probe_completed_at": _now(),
        "requested_target": _safe_route(probe.url),
        "final_route": safe_url,
        "title": title[:200],
        "visible_text_excerpt": visible_text,
        "candidate_elements": _candidate_elements(page),
        "frame_routes": [
            _safe_route(frame.url) for frame in page.frames if frame != page.main_frame
        ],
        "screenshot": str(screenshot),
        "navigation_error": navigation_error,
        "browser_version": browser.version,
        "network": meter.payload(),
        "request_budget": probe.budget.evidence(),
        "cookies_persisted": False,
        "credential_values_logged": False,
    }
    context.close()
    return result


def probe_login(
    platform: Platform,
    url: str,
    output_dir: Path,
    wait_ms: int,
    budget: RequestBudgetGuard,
) -> Path:
    with sync_playwright() as playwright:
        browser = guarded_browser_launch(playwright)
        result = _probe(browser, PageProbe(platform, url, output_dir, budget, wait_ms))
        browser.close()
    output_dir.mkdir(parents=True, exist_ok=True)
    path = output_dir / f"{platform.value}-probe.json"
    path.write_text(
        json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return path


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _as_dict(value: Any) -> dict[str, Any]:
    return cast(dict[str, Any], value) if isinstance(value, dict) else {}


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _bilibili_creator_summary(meter: RequestMeter) -> dict[str, Any]:
    info_data = _as_dict(_as_dict(meter.json_documents.get("/x/space/wbi/acc/info")).get("data"))
    nav_data = _as_dict(_as_dict(meter.json_documents.get("/x/space/navnum")).get("data"))
    arc_data = _as_dict(_as_dict(meter.json_documents.get("/x/space/wbi/arc/search")).get("data"))
    videos_raw = _as_list(_as_dict(arc_data.get("list")).get("vlist"))
    article_data = _as_dict(_as_dict(meter.json_documents.get("/x/space/wbi/article")).get("data"))
    articles_raw = _as_list(article_data.get("articles"))
    videos = [
        {
            "publication_id": str(item.get("bvid", "")),
            "kind": "VIDEO",
            "title": str(item.get("title", ""))[:200],
            "created": item.get("created"),
        }
        for item in videos_raw[:5]
        if isinstance(item, dict)
    ]
    articles = [
        {
            "publication_id": str(item.get("id", "")),
            "kind": "ARTICLE",
            "title": str(item.get("title", ""))[:200],
            "published_at": item.get("publish_time"),
        }
        for item in articles_raw[:5]
        if isinstance(item, dict)
    ]
    dynamic_payload = _as_dict(
        _as_dict(meter.json_documents.get("/x/polymer/web-dynamic/v1/feed/space")).get("data")
    )
    dynamics_raw = _as_list(dynamic_payload.get("items"))
    dynamics: list[dict[str, Any]] = []
    for item in dynamics_raw[:5]:
        if not isinstance(item, dict):
            continue
        modules = _as_dict(item.get("modules"))
        dynamic_module = _as_dict(modules.get("module_dynamic"))
        major = _as_dict(dynamic_module.get("major"))
        draw_items = _as_list(_as_dict(major.get("draw")).get("items"))
        dynamic_type = str(item.get("type", ""))
        kind = (
            "IMAGE_TEXT"
            if draw_items or "DRAW" in dynamic_type
            else "TEXT_POST"
            if "WORD" in dynamic_type
            else "ARTICLE"
            if "ARTICLE" in dynamic_type
            else "VIDEO"
        )
        dynamics.append(
            {
                "publication_id": str(item.get("id_str", "")),
                "kind": kind,
                "platform_type": dynamic_type[:80],
                "text": str(_as_dict(dynamic_module.get("desc")).get("text", ""))[:200],
                "image_count": len(draw_items),
            }
        )
    live_room = _as_dict(info_data.get("live_room"))
    return {
        "platform_creator_id": str(info_data.get("mid", "")),
        "identity_label": str(info_data.get("name", ""))[:120],
        "canonical_url": f"https://space.bilibili.com/{info_data.get('mid', '')}",
        "counts": {
            "video": nav_data.get("video"),
            "article": nav_data.get("article"),
            "dynamic": nav_data.get("dynamic"),
        },
        "live": {
            "state": "UNKNOWN",
            "evidence_kind": "SPACE_PROFILE_HINT_REQUIRES_ROOM_CONFIRMATION",
            "room_id": str(live_room.get("roomid", "")) or None,
            "title": str(live_room.get("title", ""))[:200] or None,
        },
        "recent_publications": (videos + articles)[:5],
        "recent_dynamics": dynamics,
        "live_profile_hint": {
            "live_status": live_room.get("liveStatus"),
            "room_status": live_room.get("roomStatus"),
            "state_not_asserted": True,
        },
    }


def _douyin_creator_summary(meter: RequestMeter, target_url: str) -> dict[str, Any]:
    profile_payload = _as_dict(meter.json_documents.get("/aweme/v1/web/user/profile/other/"))
    profile_data = _as_dict(profile_payload.get("user"))
    post_payload = _as_dict(meter.json_documents.get("/aweme/v1/web/aweme/post/"))
    aweme_list = _as_list(post_payload.get("aweme_list"))
    publications: list[dict[str, Any]] = []
    for item in aweme_list:
        if not isinstance(item, dict):
            continue
        images = _as_list(item.get("images"))
        publications.append(
            {
                "publication_id": str(item.get("aweme_id", "")),
                "kind": "IMAGE_TEXT" if images else "VIDEO",
                "title": str(item.get("desc", ""))[:200],
                "created": item.get("create_time"),
                "image_count": len(images),
            }
        )
        if len(publications) == 5:
            break
    creator_id = urlsplit(target_url).path.rstrip("/").rsplit("/", 1)[-1]
    history = meter.json_history.get("/aweme/v1/web/aweme/post/", [])
    has_more_values = [_as_dict(payload).get("has_more") for payload in history]
    cursor_values = [_as_dict(payload).get("max_cursor") for payload in history]
    return {
        "platform_creator_id": str(profile_data.get("sec_uid", creator_id)),
        "identity_label": str(profile_data.get("nickname", ""))[:120],
        "canonical_url": target_url,
        "counts": {
            "following": profile_data.get("following_count"),
            "followers": profile_data.get("follower_count"),
            "likes": profile_data.get("total_favorited"),
        },
        "recent_publications": publications,
        "has_more": any(bool(value) for value in has_more_values),
        "next_cursor_present": any(bool(value) for value in cursor_values),
        "post_pages_observed": len(history),
    }


def _douyin_publications(
    meter: RequestMeter, target_url: str
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    creator = _douyin_creator_summary(meter, target_url)
    unique: dict[str, dict[str, Any]] = {}
    for payload in meter.json_history.get("/aweme/v1/web/aweme/post/", []):
        for raw in _as_list(_as_dict(payload).get("aweme_list")):
            item = _as_dict(raw)
            publication_id = str(item.get("aweme_id", ""))
            if publication_id and publication_id not in unique:
                unique[publication_id] = item
    publications: list[dict[str, Any]] = []
    for item in list(unique.values())[:5]:
        images = _as_list(item.get("images"))
        aweme_type = item.get("aweme_type")
        kind = "IMAGE_TEXT" if images else "VIDEO" if item.get("video") else "TEXT_POST"
        publications.append(
            {
                "publication_id": str(item.get("aweme_id", "")),
                "kind": kind,
                "platform_type": aweme_type,
                "title": str(item.get("desc", ""))[:200],
                "created": item.get("create_time"),
                "image_count": len(images),
                "pinned": bool(item.get("is_top", False)),
            }
        )
    creator["recent_publications"] = publications
    return creator, publications


def _bilibili_auth(
    context: BrowserContext,
    budget: RequestBudgetGuard,
) -> dict[str, Any] | None:
    payload, _ = BudgetedPlaywrightApiClient(context.request, budget).get_json(
        "https://api.bilibili.com/x/web-interface/nav",
        category=RequestCategory.BUSINESS_API,
        headers={"Referer": "https://www.bilibili.com/"},
    )
    data = payload.get("data")
    if payload.get("code") != 0 or not isinstance(data, dict) or data.get("isLogin") is not True:
        return None
    return {
        "platform_creator_id": str(data.get("mid", "")),
        "identity_label": str(data.get("uname", ""))[:120],
        "auth_verified_by": "official_web_nav_api",
    }


def _bilibili_qr_session(
    context: BrowserContext,
    budget: RequestBudgetGuard,
    qr_path: Path,
) -> tuple[str, str]:
    client = BudgetedPlaywrightApiClient(context.request, budget)
    payload, _ = client.get_json(
        "https://passport.bilibili.com/x/passport-login/web/qrcode/generate",
        category=RequestCategory.LOGIN,
        headers={"Referer": "https://passport.bilibili.com/login"},
    )
    data = _as_dict(payload.get("data"))
    qr_url = str(data.get("url", ""))
    qr_key = str(data.get("qrcode_key", ""))
    if not qr_url.startswith("https://") or not qr_key:
        raise RuntimeError("Bilibili QR generation returned an invalid payload")
    make_qr(qr_url, error="m").save(str(qr_path), scale=5, border=2)
    return qr_url, qr_key


def _douyin_auth(context: BrowserContext, page: Any, target_url: str) -> dict[str, Any] | None:
    cookie_names = {
        str(cookie.get("name", ""))
        for cookie in context.cookies()
        if str(cookie.get("domain", "")).endswith("douyin.com")
    }
    if "sessionid" not in cookie_names:
        return None
    target_path = urlsplit(target_url).path.rstrip("/")
    creator_id = target_path.rsplit("/", 1)[-1] if target_path else ""
    title = page.title().strip()
    if not title or title.lower().startswith("loading "):
        return None
    identity_label = re.sub(r"的抖音(?:\s*-\s*抖音)?$", "", title).strip()
    return {
        "platform_creator_id": creator_id,
        "identity_label": identity_label[:120],
        "auth_verified_by": "official_web_session_and_profile_page",
    }


def login(lm: LoginRun) -> Path:
    output = lm.output_dir
    output.mkdir(parents=True, exist_ok=True)
    if not lm.key_file.exists():
        lm.key_file.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        descriptor = lm.key_file.open("xb")
        try:
            descriptor.write(secrets.token_bytes(32))
            descriptor.flush()
        finally:
            descriptor.close()
        lm.key_file.chmod(0o600)
    key = lm.key_file.read_bytes()
    store = EncryptedStorageStateStore(
        root=lm.state_dir,
        platform=lm.platform,
        credential_id=lm.credential_id,
        key_id="poc03-stage-b-v1",
        key=key,
    )
    status_path = output / f"{lm.platform.value}-login-status.json"
    result_path = output / f"{lm.platform.value}-login-result.json"
    qr_path = output / f"{lm.platform.value}-qr.png"
    page_path = output / f"{lm.platform.value}-login-page.png"
    _write_json(
        status_path,
        {
            "status": "STARTING",
            "platform": lm.platform.value,
            "observed_at": _now(),
        },
    )
    with sync_playwright() as playwright:
        browser = guarded_browser_launch(playwright)
        context = _new_context(browser, lm.budget)
        meter = RequestMeter()
        context.on("request", meter.request)
        context.on("response", meter.response)
        page = context.new_page()
        try:
            page.goto(lm.login_url, wait_until="domcontentloaded", timeout=90_000)
            if lm.platform == Platform.BILIBILI:
                page.wait_for_timeout(2_000)
                page.screenshot(path=str(page_path), full_page=True)
                page.close()
                _qr_url, qr_key = _bilibili_qr_session(context, lm.budget, qr_path)
            else:
                page.wait_for_timeout(8_000)
                qr = page.locator("img[aria-label='二维码']").first
                qr.wait_for(state="visible", timeout=30_000)
                qr.screenshot(path=str(qr_path))
                page.screenshot(path=str(page_path), full_page=True)
            _write_json(
                status_path,
                {
                    "status": "WAITING_FOR_QR_SCAN",
                    "platform": lm.platform.value,
                    "observed_at": _now(),
                    "qr_screenshot": str(qr_path),
                    "page_screenshot": str(page_path),
                },
            )
            deadline = datetime.now(UTC).timestamp() + lm.timeout_s
            auth_identity: dict[str, Any] | None = None
            bili_client = (
                BudgetedPlaywrightApiClient(context.request, lm.budget)
                if lm.platform == Platform.BILIBILI
                else None
            )
            while datetime.now(UTC).timestamp() < deadline:
                if lm.platform == Platform.BILIBILI:
                    assert bili_client is not None
                    poll_url = (
                        "https://passport.bilibili.com/x/passport-login/web/qrcode/poll?"
                        + urlencode({"qrcode_key": qr_key})
                    )
                    poll_payload, _ = bili_client.get_json(
                        poll_url,
                        category=RequestCategory.LOGIN,
                        headers={"Referer": "https://passport.bilibili.com/login"},
                    )
                    poll_data = _as_dict(poll_payload.get("data"))
                    if poll_payload.get("code") == 0 and poll_data.get("code") == 0:
                        auth_identity = _bilibili_auth(context, lm.budget)
                        break
                    if poll_data.get("code") == 86038:
                        raise TimeoutError("Bilibili QR expired before authorization")
                    time.sleep(2)
                else:
                    page.wait_for_timeout(2_000)
                    auth_identity = _douyin_auth(context, page, lm.target_url)
                if auth_identity is not None:
                    break
            if auth_identity is None:
                _write_json(
                    status_path,
                    {
                        "status": "TIMEOUT",
                        "platform": lm.platform.value,
                        "observed_at": _now(),
                        "timeout_s": lm.timeout_s,
                    },
                )
                raise TimeoutError("timed out waiting for authorized platform session")
            state = cast(dict[str, Any], context.storage_state())
            store.save(state)
            cookie_count = len(state.get("cookies", []))
            result = {
                "status": "AUTHORIZED",
                "platform": lm.platform.value,
                "completed_at": _now(),
                "target_url": _safe_route(lm.target_url),
                "final_route": (
                    _safe_route(page.url) if not page.is_closed() else _safe_route(lm.login_url)
                ),
                "identity": auth_identity,
                "cookie_count": cookie_count,
                "storage_state": str(store.path),
                "storage_state_encrypted": True,
                "credential_values_logged": False,
                "network": meter.payload(),
                "request_budget": lm.budget.evidence(),
                "browser_version": browser.version,
            }
            _write_json(result_path, result)
            _write_json(
                status_path,
                {
                    "status": "AUTHORIZED",
                    "platform": lm.platform.value,
                    "observed_at": _now(),
                    "result": str(result_path),
                },
            )
            qr_path.unlink(missing_ok=True)
            page_path.unlink(missing_ok=True)
        except Exception as exc:
            _write_json(
                result_path,
                {
                    "status": "FAILED",
                    "platform": lm.platform.value,
                    "completed_at": _now(),
                    "error_type": type(exc).__name__,
                    "error": str(exc)[:300],
                    "network": meter.payload(),
                },
            )
            raise
        finally:
            context.close()
            browser.close()
    return result_path


def resume_session(run: ResumeRun) -> Path:
    store = EncryptedStorageStateStore(
        root=run.state_dir,
        platform=run.platform,
        credential_id=run.credential_id,
        key_id="poc03-stage-b-v1",
        key=run.key_file.read_bytes(),
    )
    state = store.load()
    output = run.output_dir
    output.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = guarded_browser_launch(playwright)
        context = _new_context(browser, run.budget, storage_state=state)
        meter = RequestMeter()
        context.on("request", meter.request)
        context.on("response", meter.response)
        page = context.new_page()
        try:
            page.goto(run.target_url, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_timeout(8_000)
            if run.platform == Platform.BILIBILI:
                identity = _bilibili_auth(context, run.budget)
            else:
                identity = _douyin_auth(context, page, run.target_url)
            if identity is None:
                raise PermissionError("authorized session is no longer valid")
            refreshed_state = cast(dict[str, Any], context.storage_state())
            store.save(refreshed_state)
            result = {
                "status": "VALID_AFTER_BROWSER_AND_CONTAINER_RESTART",
                "platform": run.platform.value,
                "completed_at": _now(),
                "target_url": _safe_route(run.target_url),
                "final_route": _safe_route(page.url),
                "identity": identity,
                "cookie_count": len(refreshed_state.get("cookies", [])),
                "page_title": page.title()[:200],
                "target_creator": (
                    _bilibili_creator_summary(meter)
                    if run.platform == Platform.BILIBILI
                    else _douyin_creator_summary(meter, run.target_url)
                ),
                "network": meter.payload(),
                "request_budget": run.budget.evidence(),
                "credential_values_logged": False,
            }
        finally:
            context.close()
            browser.close()
    path = output / f"{run.platform.value}-resume-result.json"
    _write_json(path, result)
    return path


def _playlist_variant(text: str, playlist_url: str) -> str | None:
    variants: list[tuple[int, str]] = []
    bandwidth = 0
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#EXT-X-STREAM-INF:"):
            match = re.search(r"BANDWIDTH=(\d+)", stripped)
            bandwidth = int(match.group(1)) if match else 0
        elif stripped and not stripped.startswith("#") and bandwidth:
            variants.append((bandwidth, urljoin(playlist_url, stripped)))
            bandwidth = 0
    return min(variants, key=lambda item: item[0])[1] if variants else None


def _media_playlist_entries(
    text: str,
    playlist_url: str,
) -> list[tuple[float, str]]:
    entries: list[tuple[float, str]] = []
    duration = 0.0
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("#EXTINF:"):
            raw_duration = stripped.removeprefix("#EXTINF:").split(",", 1)[0]
            duration = float(raw_duration)
        elif stripped and not stripped.startswith("#"):
            entries.append((duration, urljoin(playlist_url, stripped)))
            duration = 0.0
    return entries


def _fetch_with_retry(
    context: BrowserContext,
    budget: RequestBudgetGuard,
    url: str,
    *,
    referer: str,
    media_bytes: bool,
    attempts: int = 3,
) -> tuple[bytes, float]:
    started = time.perf_counter()
    for attempt in range(1, attempts + 1):
        response = BudgetedPlaywrightApiClient(context.request, budget).get(
            url,
            category=RequestCategory.MEDIA,
            headers={"Referer": referer, "Origin": "https://live.bilibili.com"},
            media_bytes=media_bytes,
        )
        if 200 <= response.status < 300:
            return response.body, (time.perf_counter() - started) * 1000
        retry_after = response.headers.get("retry-after")
        if response.status != 429 or attempt == attempts:
            raise RuntimeError(f"media request failed with status {response.status}")
        wait_s = min(float(retry_after) if retry_after else float(2**attempt), 30.0)
        time.sleep(wait_s)
    raise AssertionError("media request retry loop exhausted")


def probe_bilibili_live(run: BilibiliLiveProbeRun) -> Path:
    query = urlencode(
        {
            "room_id": run.room_id,
            "protocol": "0,1",
            "format": "0,1,2",
            "codec": "0,1",
            "qn": 250,
            "platform": "web",
            "ptype": 8,
        }
    )
    endpoint = "https://api.live.bilibili.com/xlive/web-room/v2/index/getRoomPlayInfo?" + query
    run.output_dir.mkdir(parents=True, exist_ok=True)
    run.media_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = guarded_browser_launch(playwright)
        context = _new_context(browser, run.budget)
        try:
            started = time.perf_counter()
            payload, redirects = BudgetedPlaywrightApiClient(
                context.request,
                run.budget,
            ).get_json(
                endpoint,
                category=RequestCategory.BUSINESS_API,
                headers={
                    "Referer": run.live_url,
                    "Origin": "https://live.bilibili.com",
                },
            )
            latency_ms = (time.perf_counter() - started) * 1000
            data = _as_dict(payload.get("data"))
            playurl_info = _as_dict(data.get("playurl_info"))
            playurl = _as_dict(playurl_info.get("playurl"))
            streams = [_as_dict(item) for item in _as_list(playurl.get("stream"))]
            stream_summaries: list[dict[str, Any]] = []
            selected: tuple[str, str, str, str, str] | None = None
            for stream in streams:
                protocol = str(stream.get("protocol_name", ""))
                for format_info_raw in _as_list(stream.get("format")):
                    format_info = _as_dict(format_info_raw)
                    format_name = str(format_info.get("format_name", ""))
                    for codec_raw in _as_list(format_info.get("codec")):
                        codec = _as_dict(codec_raw)
                        codec_name = str(codec.get("codec_name", ""))
                        hosts = [_as_dict(item) for item in _as_list(codec.get("url_info"))]
                        media_info = _as_dict(codec.get("media_info"))
                        summary = {
                            "protocol": protocol,
                            "format": format_name,
                            "codec": codec_name,
                            "current_qn": codec.get("current_qn"),
                            "accept_qn": codec.get("accept_qn"),
                            "drm": bool(codec.get("drm")),
                            "hosts": sorted(
                                {
                                    str(urlsplit(str(host.get("host", ""))).hostname or "")
                                    for host in hosts
                                }
                            ),
                            "video_codecs": codec.get("video_codecs"),
                            "audio_codecs": codec.get("audio_codecs"),
                            "media_info": media_info,
                        }
                        stream_summaries.append(summary)
                        if (
                            selected is None
                            and protocol == "http_stream"
                            and format_name == "flv"
                            and codec_name == "avc"
                            and not bool(codec.get("drm"))
                            and hosts
                        ):
                            selected = (
                                str(hosts[0].get("host", "")),
                                str(codec.get("base_url", "")),
                                str(hosts[0].get("extra", "")),
                                codec_name,
                                format_name,
                            )
            base_result: dict[str, Any] = {
                "status": "LIVE_API_OBSERVED",
                "platform": "bilibili",
                "completed_at": _now(),
                "live_url": _safe_route(run.live_url),
                "api_route": _safe_route(endpoint),
                "api_redirects": redirects,
                "api_latency_ms": latency_ms,
                "platform_code": payload.get("code"),
                "room": {
                    "room_id": data.get("room_id"),
                    "short_id": data.get("short_id"),
                    "uid": data.get("uid"),
                    "live_status": data.get("live_status"),
                    "live_time": data.get("live_time"),
                    "is_hidden": data.get("is_hidden"),
                    "is_locked": data.get("is_locked"),
                    "encrypted": data.get("encrypted"),
                },
                "quality_descriptions": playurl.get("g_qn_desc"),
                "streams": stream_summaries,
                "remote_media_urls_logged": False,
                "request_budget": run.budget.evidence(),
            }
            if data.get("live_status") != 1 or selected is None:
                base_result["status"] = (
                    "NOT_LIVE" if data.get("live_status") != 1 else "LIVE_WITHOUT_SUPPORTED_AVC_FLV"
                )
                path = run.output_dir / "bilibili-live-api.json"
                _write_json(path, base_result)
                return path
            host, base_url, extra, codec_name, format_name = selected
            media_url = f"{host}{base_url}{extra}"
            media_host = str(urlsplit(media_url).hostname or "")
            destination = run.media_dir / "bilibili-live-boundary.flv"
            try:
                download = BudgetedMediaDownloader(run.budget).download(
                    media_url,
                    destination,
                    headers={
                        "Referer": run.live_url,
                        "Origin": "https://live.bilibili.com",
                        "User-Agent": (
                            "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                            "AppleWebKit/537.36 (KHTML, like Gecko) "
                            "Chrome/143.0.0.0 Safari/537.36"
                        ),
                    },
                )
            except BudgetDenied as exc:
                base_result.update(
                    {
                        "status": (
                            "MEDIA_DOMAIN_NOT_YET_AUTHORIZED"
                            if exc.reason == DenialReason.TARGET_NOT_ALLOWED
                            else "MEDIA_BUDGET_DENIED"
                        ),
                        "reason": exc.reason.value,
                        "media_host": media_host,
                        "media_denial": run.budget.evidence()["events"][0],
                    }
                )
                base_result["request_budget"] = run.budget.evidence()
                path = run.output_dir / "bilibili-live-api.json"
                _write_json(path, base_result)
                return path
            base_result.update(
                {
                    "status": "CAPTURED_FLV_BOUNDED",
                    "selected_protocol": format_name.upper(),
                    "selected_codec": codec_name,
                    "media_host": media_host,
                    "bytes": download.bytes_written,
                    "limit_reached": download.limit_reached,
                    "media_file": destination.name,
                    "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
                }
            )
            base_result["request_budget"] = run.budget.evidence()
        finally:
            context.close()
            browser.close()
    path = run.output_dir / "bilibili-live-api.json"
    _write_json(path, base_result)
    return path


def live_capture(run: LiveCaptureRun) -> Path:
    store = EncryptedStorageStateStore(
        root=run.state_dir,
        platform=run.platform,
        credential_id=run.credential_id,
        key_id="poc03-stage-b-v1",
        key=run.key_file.read_bytes(),
    )
    state = store.load()
    run.output_dir.mkdir(parents=True, exist_ok=True)
    run.media_dir.mkdir(parents=True, exist_ok=True)
    with sync_playwright() as playwright:
        browser = guarded_browser_launch(playwright)
        context = _new_context(browser, run.budget, storage_state=state)
        meter = RequestMeter()
        context.on("request", meter.request)
        context.on("response", meter.response)
        page = context.new_page()
        try:
            page.goto(run.live_url, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_timeout(8_000)
            page.screenshot(path=str(run.output_dir / f"{run.platform.value}-live-page.png"))
            deadline = time.monotonic() + 30
            playlist_url: str | None = None
            while time.monotonic() < deadline:
                playlist_url = next(
                    (
                        url
                        for url in meter.media_urls
                        if urlsplit(url).path.lower().endswith(".m3u8")
                    ),
                    None,
                )
                if playlist_url:
                    break
                page.wait_for_timeout(1_000)
            flv_url = next(
                (url for url in meter.media_urls if urlsplit(url).path.lower().endswith(".flv")),
                None,
            )
            result: dict[str, Any]
            if playlist_url is None and flv_url is not None:
                cookie_header = "; ".join(
                    f"{cookie['name']}={cookie['value']}"
                    for cookie in context.cookies()
                    if cookie.get("domain", "").endswith("douyin.com")
                )
                destination = run.media_dir / "live-capture.flv"
                download = BudgetedMediaDownloader(run.budget).download(
                    flv_url,
                    destination,
                    headers={
                        "Referer": run.live_url,
                        "Origin": "https://live.douyin.com",
                        "User-Agent": (
                            "Mozilla/5.0 (X11; Linux arm64) AppleWebKit/537.36 "
                            "(KHTML, like Gecko) Chrome/160.0.0.0 Safari/537.36"
                        ),
                        **({"Cookie": cookie_header} if cookie_header else {}),
                    },
                )
                result = {
                    "status": "CAPTURED_FLV_BOUNDED",
                    "platform": run.platform.value,
                    "completed_at": _now(),
                    "live_url": _safe_route(run.live_url),
                    "protocol": "FLV",
                    "bytes": download.bytes_written,
                    "limit_reached": download.limit_reached,
                    "media_file": destination.name,
                    "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
                    "remote_media_urls_logged": False,
                    "network": meter.payload(),
                    "request_budget": run.budget.evidence(),
                    "browser_version": browser.version,
                }
                _write_json(
                    run.output_dir / f"{run.platform.value}-live-capture.json",
                    result,
                )
                return run.output_dir / f"{run.platform.value}-live-capture.json"
            if playlist_url is None:
                _write_json(
                    run.output_dir / f"{run.platform.value}-live-failure.json",
                    {
                        "status": "NO_HLS_PLAYLIST_OBSERVED",
                        "platform": run.platform.value,
                        "completed_at": _now(),
                        "page_title": page.title()[:200],
                        "final_route": _safe_route(page.url),
                        "network": meter.payload(),
                        "request_budget": run.budget.evidence(),
                    },
                )
                raise RuntimeError("no HLS media playlist observed")
            playlist_body, playlist_latency_ms = _fetch_with_retry(
                context,
                run.budget,
                playlist_url,
                referer=run.live_url,
                media_bytes=False,
            )
            playlist_text = playlist_body.decode("utf-8", errors="replace")
            variant = _playlist_variant(playlist_text, playlist_url)
            if variant:
                playlist_url = variant
                playlist_body, playlist_latency_ms = _fetch_with_retry(
                    context,
                    run.budget,
                    playlist_url,
                    referer=run.live_url,
                    media_bytes=False,
                )
                playlist_text = playlist_body.decode("utf-8", errors="replace")
            seen: set[str] = set()
            segments: list[dict[str, Any]] = []
            total_bytes = 0
            total_duration = 0.0
            local_playlist_lines = [
                "#EXTM3U",
                "#EXT-X-VERSION:3",
                "#EXT-X-TARGETDURATION:8",
                "#EXT-X-MEDIA-SEQUENCE:0",
                "#EXT-X-PLAYLIST-TYPE:EVENT",
            ]
            refresh_deadline = time.monotonic() + run.target_duration_s + 30
            while total_duration < run.target_duration_s and time.monotonic() < refresh_deadline:
                for duration, segment_url in _media_playlist_entries(
                    playlist_text,
                    playlist_url,
                ):
                    if segment_url in seen:
                        continue
                    seen.add(segment_url)
                    body, latency_ms = _fetch_with_retry(
                        context,
                        run.budget,
                        segment_url,
                        referer=run.live_url,
                        media_bytes=True,
                    )
                    if total_bytes + len(body) > run.max_media_bytes:
                        break
                    suffix = Path(urlsplit(segment_url).path).suffix or ".ts"
                    if suffix.lower() not in {".ts", ".m4s", ".mp4"}:
                        suffix = ".ts"
                    index = len(segments) + 1
                    local_name = f"segment-{index:05d}{suffix}"
                    local_path = run.media_dir / local_name
                    local_path.write_bytes(body)
                    segment_duration = duration if duration > 0 else 6.0
                    segments.append(
                        {
                            "sequence": index,
                            "file": local_name,
                            "duration_s": segment_duration,
                            "bytes": len(body),
                            "sha256": hashlib.sha256(body).hexdigest(),
                            "request_latency_ms": latency_ms,
                        }
                    )
                    total_bytes += len(body)
                    total_duration += segment_duration
                    local_playlist_lines.extend([f"#EXTINF:{segment_duration:.3f},", local_name])
                    meter.media_requests += 1
                    if total_duration >= run.target_duration_s:
                        break
                if total_duration >= run.target_duration_s:
                    break
                page.wait_for_timeout(3_000)
                playlist_body, _ = _fetch_with_retry(
                    context,
                    run.budget,
                    playlist_url,
                    referer=run.live_url,
                    media_bytes=False,
                )
                playlist_text = playlist_body.decode("utf-8", errors="replace")
            local_playlist_lines.append("#EXT-X-ENDLIST")
            local_playlist = run.media_dir / "local-playlist.m3u8"
            local_playlist.write_text("\n".join(local_playlist_lines) + "\n", encoding="utf-8")
            if not segments:
                raise RuntimeError("no media segments captured")
            result = {
                "status": "CAPTURED",
                "platform": run.platform.value,
                "completed_at": _now(),
                "live_url": _safe_route(run.live_url),
                "playlist_type": "HLS",
                "initial_playlist_latency_ms": playlist_latency_ms,
                "segment_count": len(segments),
                "captured_duration_s": total_duration,
                "total_bytes": total_bytes,
                "segments": segments,
                "local_playlist": str(local_playlist),
                "remote_media_urls_logged": False,
                "network": meter.payload(),
                "request_budget": run.budget.evidence(),
                "browser_version": browser.version,
            }
        except BudgetDenied as exc:
            media_hosts = sorted(
                {
                    host
                    for url in meter.media_urls
                    if (host := (urlsplit(url).hostname or "").lower())
                }
            )
            _write_json(
                run.output_dir / f"{run.platform.value}-live-failure.json",
                {
                    "status": (
                        "MEDIA_ORIGIN_NOT_YET_AUTHORIZED"
                        if exc.reason == DenialReason.TARGET_NOT_ALLOWED
                        else "MEDIA_BUDGET_DENIED"
                    ),
                    "platform": run.platform.value,
                    "completed_at": _now(),
                    "reason": exc.reason.value,
                    "media_hosts_observed": media_hosts,
                    "network": meter.payload(),
                    "request_budget": run.budget.evidence(),
                    "remote_media_urls_logged": False,
                },
            )
            raise
        finally:
            context.close()
            browser.close()
    path = run.output_dir / f"{run.platform.value}-live-capture.json"
    _write_json(path, result)
    return path


def _bilibili_video_detail(meter: RequestMeter, bvid: str) -> dict[str, Any]:
    view_data = _as_dict(_as_dict(meter.json_documents.get("/x/web-interface/view")).get("data"))
    player_data = _as_dict(_as_dict(meter.json_documents.get("/x/player/v2")).get("data"))
    playurl_data = _as_dict(_as_dict(meter.json_documents.get("/x/player/playurl")).get("data"))
    pages = _as_list(view_data.get("pages"))
    subtitle_meta = _as_dict(player_data.get("subtitle"))
    subtitles = _as_list(subtitle_meta.get("subtitles"))
    dash = _as_dict(playurl_data.get("dash"))
    return {
        "publication_id": bvid,
        "kind": "VIDEO",
        "title": str(view_data.get("title", ""))[:200],
        "duration_s": view_data.get("duration"),
        "part_count": len(pages),
        "parts": [
            {
                "part_id": str(_as_dict(part).get("cid", "")),
                "page_no": _as_dict(part).get("page"),
                "title": str(_as_dict(part).get("part", ""))[:160],
                "duration_s": _as_dict(part).get("duration"),
            }
            for part in pages[:20]
        ],
        "subtitle_count": len(subtitles),
        "subtitles": [
            {
                "language": str(_as_dict(item).get("lan", ""))[:40],
                "format": str(_as_dict(item).get("subtitle_url", ""))[:0] or "unknown",
            }
            for item in subtitles[:10]
        ],
        "dash_video_streams": len(_as_list(dash.get("video"))),
        "dash_audio_streams": len(_as_list(dash.get("audio"))),
        "progressive_streams": len(_as_list(playurl_data.get("durl"))),
    }


def probe_publications(run: PublicationProbeRun) -> Path:
    store = EncryptedStorageStateStore(
        root=run.state_dir,
        platform=run.platform,
        credential_id=run.credential_id,
        key_id="poc03-stage-b-v1",
        key=run.key_file.read_bytes(),
    )
    state = store.load()
    run.output_dir.mkdir(parents=True, exist_ok=True)
    if run.platform == Platform.DOUYIN:
        return _probe_douyin_publications(run, state)
    with sync_playwright() as playwright:
        browser = guarded_browser_launch(playwright)
        context = _new_context(browser, run.budget, storage_state=state)
        page = context.new_page()
        try:
            space_meter = RequestMeter()
            page.on("request", space_meter.request)
            page.on("response", space_meter.response)
            started = time.perf_counter()
            page.goto(run.target_url, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_timeout(10_000)
            space_latency_ms = (time.perf_counter() - started) * 1000
            summary = _bilibili_creator_summary(space_meter)
            videos = [
                item
                for item in _as_list(summary.get("recent_publications"))
                if _as_dict(item).get("kind") == "VIDEO"
            ][:2]
            articles = [
                item
                for item in _as_list(summary.get("recent_publications"))
                if _as_dict(item).get("kind") == "ARTICLE"
            ][:2]
            video_details: list[dict[str, Any]] = []
            for video in videos:
                bvid = str(_as_dict(video).get("publication_id", ""))
                if not bvid:
                    continue
                item_meter = RequestMeter()
                page.on("request", item_meter.request)
                page.on("response", item_meter.response)
                started = time.perf_counter()
                page.goto(
                    f"https://www.bilibili.com/video/{bvid}",
                    wait_until="domcontentloaded",
                    timeout=90_000,
                )
                page.wait_for_timeout(8_000)
                detail = _bilibili_video_detail(item_meter, bvid)
                detail["navigation_latency_ms"] = (time.perf_counter() - started) * 1000
                detail["request_counters"] = item_meter.payload()
                video_details.append(detail)
                page.remove_listener("request", item_meter.request)
                page.remove_listener("response", item_meter.response)
            article_details: list[dict[str, Any]] = []
            for article in articles:
                article_id = str(_as_dict(article).get("publication_id", ""))
                if not article_id:
                    continue
                item_meter = RequestMeter()
                page.on("request", item_meter.request)
                page.on("response", item_meter.response)
                started = time.perf_counter()
                page.goto(
                    f"https://www.bilibili.com/read/cv{article_id}",
                    wait_until="domcontentloaded",
                    timeout=90_000,
                )
                page.wait_for_timeout(6_000)
                visible_text = re.sub(r"\s+", " ", page.locator("body").inner_text())[:400]
                article_details.append(
                    {
                        "publication_id": article_id,
                        "kind": "ARTICLE",
                        "page_title": page.title()[:200],
                        "final_route": _safe_route(page.url),
                        "visible_text_excerpt": visible_text,
                        "navigation_latency_ms": (time.perf_counter() - started) * 1000,
                        "request_counters": item_meter.payload(),
                    }
                )
                page.remove_listener("request", item_meter.request)
                page.remove_listener("response", item_meter.response)
            total_business_requests = (
                sum(
                    _as_dict(item.get("request_counters")).get("business_requests", 0)
                    for item in [*video_details, *article_details]
                )
                + space_meter.business_requests
            )
            result = {
                "status": "COMPLETED",
                "platform": run.platform.value,
                "completed_at": _now(),
                "target_url": _safe_route(run.target_url),
                "space_latency_ms": space_latency_ms,
                "creator": summary,
                "videos": video_details,
                "articles": article_details,
                "business_request_total": total_business_requests,
                "business_request_limit": 300,
                "browser_resources": space_meter.browser_resources
                + sum(
                    _as_dict(item.get("request_counters")).get("browser_resources", 0)
                    for item in [*video_details, *article_details]
                ),
                "media_requests": space_meter.media_requests
                + sum(
                    _as_dict(item.get("request_counters")).get("media_requests", 0)
                    for item in [*video_details, *article_details]
                ),
                "request_budget": run.budget.evidence(),
            }
            if total_business_requests > 300:
                result["status"] = "REQUEST_BUDGET_EXCEEDED"
        finally:
            context.close()
            browser.close()
    path = run.output_dir / f"{run.platform.value}-publication-probe.json"
    _write_json(path, result)
    return path


def _probe_douyin_publications(
    run: PublicationProbeRun,
    state: dict[str, Any],
) -> Path:
    with sync_playwright() as playwright:
        browser = guarded_browser_launch(playwright)
        context = _new_context(browser, run.budget, storage_state=state)
        page = context.new_page()
        space_meter = RequestMeter()
        page.on("request", space_meter.request)
        page.on("response", space_meter.response)
        try:
            started = time.perf_counter()
            page.goto(run.target_url, wait_until="domcontentloaded", timeout=90_000)
            page.wait_for_timeout(10_000)
            for _ in range(3):
                page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.9))")
                page.wait_for_timeout(3_000)
            space_latency_ms = (time.perf_counter() - started) * 1000
            creator, publications = _douyin_publications(space_meter, run.target_url)
            video_items = [item for item in publications if _as_dict(item).get("kind") == "VIDEO"][
                :2
            ]
            image_text_items = [
                item for item in publications if _as_dict(item).get("kind") == "IMAGE_TEXT"
            ][:2]
            selected = [*video_items, *image_text_items]
            details: list[dict[str, Any]] = []
            total_business = space_meter.business_requests
            total_browser = space_meter.browser_resources
            total_media = space_meter.media_requests
            for item in selected:
                publication = _as_dict(item)
                publication_id = str(publication.get("publication_id", ""))
                kind = str(publication.get("kind", ""))
                route = "video" if kind == "VIDEO" else "note"
                detail_page = context.new_page()
                detail_meter = RequestMeter()
                detail_page.on("request", detail_meter.request)
                detail_page.on("response", detail_meter.response)
                started = time.perf_counter()
                detail_page.goto(
                    f"https://www.douyin.com/{route}/{publication_id}",
                    wait_until="domcontentloaded",
                    timeout=90_000,
                )
                detail_page.wait_for_timeout(6_000)
                detail_docs = detail_meter.json_history.get("/aweme/v1/web/aweme/detail/", [])
                latest_doc = _as_dict(detail_docs[-1]) if detail_docs else {}
                detail_data = _as_dict(latest_doc.get("aweme_detail"))
                images = _as_list(detail_data.get("images"))
                details.append(
                    {
                        "publication_id": publication_id,
                        "kind": kind,
                        "page_title": detail_page.title()[:200],
                        "final_route": _safe_route(detail_page.url),
                        "detail_schema_observed": bool(detail_data),
                        "image_count": len(images),
                        "video_metadata_observed": bool(detail_data.get("video")),
                        "navigation_latency_ms": (time.perf_counter() - started) * 1000,
                        "request_counters": detail_meter.payload(),
                    }
                )
                total_business += detail_meter.business_requests
                total_browser += detail_meter.browser_resources
                total_media += detail_meter.media_requests
                detail_page.close()
            result = {
                "status": "COMPLETED" if publications else "NO_PUBLICATIONS_OBSERVED",
                "platform": run.platform.value,
                "completed_at": _now(),
                "target_url": _safe_route(run.target_url),
                "space_latency_ms": space_latency_ms,
                "creator": creator,
                "details": details,
                "business_request_total": total_business,
                "business_request_limit": 300,
                "browser_resources": total_browser,
                "auxiliary_requests": space_meter.auxiliary_requests
                + sum(
                    _as_dict(item.get("request_counters")).get("auxiliary_requests", 0)
                    for item in details
                ),
                "media_requests": total_media,
                "request_budget": run.budget.evidence(),
            }
            if total_business > 300:
                result["status"] = "REQUEST_BUDGET_EXCEEDED"
        finally:
            context.close()
            browser.close()
    path = run.output_dir / f"{run.platform.value}-publication-probe.json"
    _write_json(path, result)
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 Stage B isolated Playwright probe")
    parser.add_argument(
        "--mode",
        choices=[
            "probe",
            "login",
            "resume",
            "live-capture",
            "bilibili-live-probe",
            "publications",
        ],
        default="probe",
    )
    parser.add_argument("--platform", required=True, choices=[item.value for item in Platform])
    parser.add_argument("--url", required=True)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--wait-ms", type=int, default=8000)
    parser.add_argument("--target-url")
    parser.add_argument("--credential-id")
    parser.add_argument("--state-dir", type=Path)
    parser.add_argument("--key-file", type=Path)
    parser.add_argument("--media-dir", type=Path)
    parser.add_argument("--budget-db", required=True, type=Path)
    parser.add_argument("--authorization-id", required=True)
    parser.add_argument("--duration-s", type=int, default=90)
    parser.add_argument("--max-media-bytes", type=int, default=268_435_456)
    parser.add_argument("--timeout-s", type=int, default=900)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    platform = Platform(args.platform)
    budget = RequestBudgetGuard(
        SQLiteBudgetLedger(args.budget_db),
        args.authorization_id,
    )
    budget.ensure_active()
    if args.mode == "login":
        if not args.target_url or not args.credential_id or not args.state_dir or not args.key_file:
            raise SystemExit(
                "login mode requires --target-url, --credential-id, --state-dir and --key-file"
            )
        path = login(
            LoginRun(
                platform=platform,
                login_url=args.url,
                target_url=args.target_url,
                credential_id=args.credential_id,
                state_dir=args.state_dir,
                key_file=args.key_file,
                output_dir=args.output_dir,
                budget=budget,
                timeout_s=args.timeout_s,
            )
        )
        print(f"PASS: authorized session encrypted in {path}")
    elif args.mode == "resume":
        if not args.credential_id or not args.state_dir or not args.key_file:
            raise SystemExit("resume mode requires --credential-id, --state-dir and --key-file")
        path = resume_session(
            ResumeRun(
                platform=platform,
                target_url=args.url,
                credential_id=args.credential_id,
                state_dir=args.state_dir,
                key_file=args.key_file,
                output_dir=args.output_dir,
                budget=budget,
            )
        )
        print(f"PASS: authorized session restored and re-encrypted; evidence={path}")
    elif args.mode == "live-capture":
        if not args.credential_id or not args.state_dir or not args.key_file or not args.media_dir:
            raise SystemExit(
                "live-capture mode requires --credential-id, --state-dir, "
                "--key-file and --media-dir"
            )
        path = live_capture(
            LiveCaptureRun(
                platform=platform,
                live_url=args.url,
                credential_id=args.credential_id,
                state_dir=args.state_dir,
                key_file=args.key_file,
                output_dir=args.output_dir,
                media_dir=args.media_dir,
                budget=budget,
                target_duration_s=args.duration_s,
                max_media_bytes=args.max_media_bytes,
            )
        )
        print(f"PASS: live media captured locally; evidence={path}")
    elif args.mode == "bilibili-live-probe":
        if platform != Platform.BILIBILI:
            raise SystemExit("bilibili-live-probe requires --platform bilibili")
        path = probe_bilibili_live(
            BilibiliLiveProbeRun(
                room_id=int(args.url.rstrip("/").rsplit("/", 1)[-1]),
                live_url=args.url,
                output_dir=args.output_dir,
                media_dir=args.media_dir or args.output_dir / "media",
                budget=budget,
            )
        )
        print(f"PASS: official Bilibili live API evidence written to {path}")
    elif args.mode == "publications":
        if not args.credential_id or not args.state_dir or not args.key_file:
            raise SystemExit(
                "publications mode requires --credential-id, --state-dir and --key-file"
            )
        path = probe_publications(
            PublicationProbeRun(
                platform=platform,
                target_url=args.url,
                credential_id=args.credential_id,
                state_dir=args.state_dir,
                key_file=args.key_file,
                output_dir=args.output_dir,
                budget=budget,
            )
        )
        print(f"PASS: publication capability probe written to {path}")
    else:
        path = probe_login(platform, args.url, args.output_dir, args.wait_ms, budget)
        print(f"PASS: safe page probe written to {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
