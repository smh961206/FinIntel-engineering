from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlencode, urljoin, urlsplit

from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright

from .auth import EncryptedStorageStateStore
from .capture_security import redact_sensitive_text, scope_storage_state
from .egress_security import browser_egress_proxy
from .links import LinkKind, LinkPolicyError, parse_platform_link
from .models import ErrorCode, Platform, PlatformError
from .platform_session import LoginRun, authorize_with_qr, ensure_authorized_session
from .stage_b import (
    RequestMeter,
    _as_dict,
    _as_list,
    _bilibili_creator_summary,
    _douyin_publications,
    _safe_route,
)
from .stage_b2 import _auth_preflight, _get_json, _launch_browser, _new_context

MAX_PUBLICATIONS = 5
MAX_VIDEOS = 2
MAX_IMAGE_TEXT = 2
MAX_ARTICLES = 2
MAX_FEED_PAGES = 5
DOUYIN_IMAGE_AWEME_TYPES = frozenset({2, 68})

BILIBILI_NAV_API = "https://api.bilibili.com/x/web-interface/nav"
BILIBILI_ARC_SEARCH_API = "https://api.bilibili.com/x/space/wbi/arc/search"
BILIBILI_OPUS_FEED_API = "https://api.bilibili.com/x/polymer/web-dynamic/v1/opus/feed/space"
BILIBILI_VIEW_API = "https://api.bilibili.com/x/web-interface/view"
BILIBILI_ARTICLE_VIEW_API = "https://api.bilibili.com/x/article/view"
BILIBILI_OPUS_DETAIL_API = "https://api.bilibili.com/x/polymer/web-dynamic/v1/opus/detail"
BILIBILI_OPUS_FEATURES = (
    "onlyfansVote,onlyfansAssetsV2,decorationCard,htmlNewStyle,ugcDelete,"
    "editable,opusPrivateVisible,tribeeEdit,avatarAutoTheme,avatarTypeOpus"
)
BILIBILI_WBI_MIXIN_KEY_ENC_TAB = (
    46,
    47,
    18,
    2,
    53,
    8,
    23,
    32,
    15,
    50,
    10,
    31,
    58,
    3,
    45,
    35,
    27,
    43,
    5,
    49,
    33,
    9,
    42,
    19,
    29,
    28,
    14,
    39,
    12,
    38,
    41,
    13,
    37,
    48,
    7,
    16,
    24,
    55,
    40,
    61,
    26,
    17,
    0,
    1,
    60,
    51,
    30,
    4,
    22,
    25,
    54,
    21,
    56,
    59,
    6,
    63,
    57,
    62,
    11,
    36,
    20,
    34,
    44,
    52,
)

DOUYIN_INTERCEPTED_PATHS = frozenset(
    {
        "/aweme/v1/web/aweme/detail/",
        "/aweme/v1/web/aweme/post/",
        "/aweme/v1/web/user/profile/other/",
    }
)

COLLECTION_MODES = {
    Platform.BILIBILI: "DIRECT_HTTP_API",
    Platform.DOUYIN: "BROWSER_INTERCEPTED_RESPONSE",
}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _storage_state(run: StageB3Run) -> dict[str, Any]:
    if not run.credential_id or not run.state_dir or not run.key_file:
        raise ValueError("credential-id, state-dir and key-file are required")
    store = EncryptedStorageStateStore(
        root=run.state_dir,
        platform=run.platform,
        credential_id=run.credential_id,
        key_id="poc03-stage-b-v1",
        key=run.key_file.read_bytes(),
    )
    scoped = scope_storage_state(run.platform, store.load())
    if not scoped.has_platform_state:
        raise ValueError("storage state contains no platform-scoped authentication")
    return scoped.state


def _write_json(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f"{path.suffix}.tmp")
    temporary.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    temporary.replace(path)


def _fingerprint(value: Any) -> str | None:
    if value is None or value == "":
        return None
    return hashlib.sha256(str(value).encode("utf-8")).hexdigest()


def _status_from_evidence(evidence: dict[str, bool]) -> str:
    if evidence and all(evidence.values()):
        return "PASS"
    if any(evidence.values()):
        return "PARTIAL_PASS"
    return "FAIL"


def _target_and_acceptance_status(
    identity_matches: bool,
    *,
    target_evidence: dict[str, bool],
    acceptance_evidence: dict[str, bool],
) -> tuple[str, str]:
    if not identity_matches:
        return "FAIL", "FAIL"
    return (
        _status_from_evidence(target_evidence),
        _status_from_evidence(acceptance_evidence),
    )


def _url_host(value: Any) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    parsed = urlsplit(value if "://" in value else f"https:{value}")
    return (parsed.hostname or "").lower().rstrip(".") or None


def _target_bilibili_mid(target_url: str) -> str:
    parsed = urlsplit(target_url)
    if parsed.hostname != "space.bilibili.com":
        raise ValueError("Bilibili target must be a space.bilibili.com creator URL")
    match = re.fullmatch(r"/(\d+)/?", parsed.path)
    if match is None:
        raise ValueError("Bilibili target URL must contain a numeric creator id")
    return match.group(1)


def _dynamic_text(value: Any) -> str:
    if isinstance(value, dict):
        return str(value.get("text", ""))
    return str(value or "")


def _safe_public_route(value: Any, fallback: str) -> str:
    candidate = str(value or fallback)
    if candidate.startswith("//"):
        candidate = "https:" + candidate
    return _safe_route(urljoin("https://www.bilibili.com/", candidate))


def _wbi_key_from_url(value: Any) -> str:
    key = urlsplit(str(value or "")).path.rsplit("/", 1)[-1].split(".", 1)[0]
    if not key:
        raise RuntimeError("Bilibili nav response omitted a WBI key")
    return key


def _wbi_mixin_key(img_url: Any, sub_url: Any) -> str:
    raw_key = _wbi_key_from_url(img_url) + _wbi_key_from_url(sub_url)
    try:
        return "".join(raw_key[index] for index in BILIBILI_WBI_MIXIN_KEY_ENC_TAB)[:32]
    except IndexError as error:
        raise RuntimeError("Bilibili WBI key material is incomplete") from error


def _created_sort_value(value: Any) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


def _signed_wbi_query(
    params: dict[str, Any],
    *,
    img_url: Any,
    sub_url: Any,
    timestamp: int | None = None,
) -> str:
    signed = {str(key): str(value) for key, value in params.items() if value is not None}
    signed["wts"] = str(int(time.time()) if timestamp is None else timestamp)
    query = urlencode(sorted(signed.items()), quote_via=quote, safe="")
    mixin_key = _wbi_mixin_key(img_url, sub_url)
    signature = hashlib.md5(f"{query}{mixin_key}".encode()).hexdigest()
    return f"{query}&w_rid={signature}"


def _bilibili_video_submission(raw: dict[str, Any], mid: str) -> dict[str, Any] | None:
    bvid = str(raw.get("bvid", "")).strip()
    if not bvid:
        return None
    author_name = str(raw.get("author", ""))[:120]
    return {
        "publication_id": bvid,
        "kind": "VIDEO",
        "title": str(raw.get("title", ""))[:200],
        "created": raw.get("created"),
        "pinned": bool(raw.get("is_top", False)),
        "canonical_url": f"https://www.bilibili.com/video/{bvid}",
        "image_hosts": [host] if (host := _url_host(raw.get("pic"))) else [],
        "image_count": 1 if raw.get("pic") else 0,
        "source_collection": "SUBMISSION_VIDEO",
        "author": {
            "mid": str(raw.get("mid") or mid),
            "name": author_name,
        },
    }


def _bilibili_opus_feed_publication(raw: dict[str, Any], mid: str) -> dict[str, Any] | None:
    modules = _as_dict(raw.get("modules"))
    author = _as_dict(modules.get("module_author"))
    dynamic = _as_dict(modules.get("module_dynamic"))
    major = _as_dict(dynamic.get("major"))
    major_type = str(major.get("type", ""))
    opus_id = str(raw.get("opus_id") or raw.get("id_str") or raw.get("id") or "").strip()
    created = author.get("pub_ts")
    tag = _as_dict(modules.get("module_tag"))
    pinned = tag.get("text") == "置顶" or bool(raw.get("is_top", False))

    article = _as_dict(major.get("article"))
    opus = major.get("opus")
    draw = major.get("draw")
    payload = _as_dict(opus) or _as_dict(draw)
    if not opus_id:
        return None
    pictures = (
        _as_list(payload.get("pics"))
        or _as_list(payload.get("items"))
        or _as_list(article.get("covers"))
    )
    image_hosts = sorted(
        {
            host
            for picture in pictures
            if (
                host := _url_host(
                    _as_dict(picture).get("url") or _as_dict(picture).get("src") or picture
                )
            )
            is not None
        }
    )
    legacy_article_id = str(article.get("id", "")).strip()
    canonical = _safe_public_route(
        payload.get("jump_url"),
        f"https://www.bilibili.com/opus/{opus_id}",
    )
    return {
        "publication_id": opus_id,
        "opus_id": opus_id,
        "kind": "IMAGE_TEXT",
        "unified_kind": "BILIBILI_OPUS_IMAGE_TEXT",
        "legacy_article_id": legacy_article_id or None,
        "title": (_dynamic_text(article.get("title")) or _dynamic_text(payload.get("title")))[:200],
        "body_text": (
            _dynamic_text(article.get("desc"))
            or _dynamic_text(payload.get("summary"))
            or _dynamic_text(payload.get("description"))
            or _dynamic_text(dynamic.get("desc"))
        )[:4_000],
        "created": created,
        "pinned": pinned,
        "canonical_url": canonical,
        "image_hosts": image_hosts,
        "image_count": len(pictures),
        "source_type": str(raw.get("type", "")),
        "source_major_type": major_type,
        "source_collection": "SUBMISSION_OPUS",
        "author": {
            "mid": str(author.get("mid") or mid),
            "name": str(author.get("name", ""))[:120],
        },
    }


def collect_bilibili_publications(
    context: BrowserContext,
    target_url: str,
) -> dict[str, Any]:
    mid = _target_bilibili_mid(target_url)
    nav_payload, _nav_redirects = _get_json(
        context,
        BILIBILI_NAV_API,
        headers={"Referer": f"https://space.bilibili.com/{mid}"},
    )
    if nav_payload.get("code") != 0:
        raise RuntimeError("Bilibili nav API returned a non-zero code")
    wbi_img = _as_dict(_as_dict(nav_payload.get("data")).get("wbi_img"))
    img_url = wbi_img.get("img_url")
    sub_url = wbi_img.get("sub_url")

    video_pages: list[dict[str, Any]] = []
    video_unique: dict[str, dict[str, Any]] = {}
    page_number = 1
    while len(video_pages) < MAX_FEED_PAGES:
        params = {
            "mid": mid,
            "pn": page_number,
            "ps": MAX_PUBLICATIONS,
            "order": "pubdate",
            "platform": "web",
            "web_location": 1550101,
            "order_avoided": "true",
        }
        url = (
            BILIBILI_ARC_SEARCH_API
            + "?"
            + _signed_wbi_query(params, img_url=img_url, sub_url=sub_url)
        )
        payload, redirects = _get_json(
            context,
            url,
            headers={
                "Referer": f"https://space.bilibili.com/{mid}/video",
                "Origin": "https://space.bilibili.com",
            },
        )
        if payload.get("code") != 0:
            raise RuntimeError("Bilibili submission video API returned a non-zero code")
        data = _as_dict(payload.get("data"))
        page_data = _as_dict(data.get("page"))
        raw_items = _as_list(_as_dict(data.get("list")).get("vlist"))
        for raw in raw_items:
            publication = _bilibili_video_submission(_as_dict(raw), mid)
            if publication is not None:
                video_unique.setdefault(str(publication["publication_id"]), publication)
        total = int(page_data.get("count") or 0)
        page_size = int(page_data.get("ps") or len(raw_items) or MAX_PUBLICATIONS)
        has_more = bool(raw_items) and page_number * page_size < total
        video_pages.append(
            {
                "page_index": page_number - 1,
                "page_number": page_number,
                "item_count": len(raw_items),
                "publication_count": len(video_unique),
                "has_more": has_more,
                "redirects": redirects,
            }
        )
        if not has_more or page_number >= MAX_FEED_PAGES:
            break
        page_number += 1

    opus_pages: list[dict[str, Any]] = []
    opus_unique: dict[str, dict[str, Any]] = {}
    offset = ""
    seen_offsets = {offset}
    while len(opus_pages) < MAX_FEED_PAGES:
        params = {"host_mid": mid, "type": "all"}
        if offset:
            params["offset"] = offset
        url = BILIBILI_OPUS_FEED_API + "?" + urlencode(params)
        payload, redirects = _get_json(
            context,
            url,
            headers={
                "Referer": f"https://space.bilibili.com/{mid}/article",
                "Origin": "https://space.bilibili.com",
            },
        )
        if payload.get("code") != 0:
            raise RuntimeError("Bilibili submission opus API returned a non-zero code")
        data = _as_dict(payload.get("data"))
        raw_items = _as_list(data.get("items"))
        last_opus_id = ""
        for raw in raw_items:
            item = _as_dict(raw)
            last_opus_id = str(
                item.get("opus_id") or item.get("id_str") or item.get("id") or last_opus_id
            )
            publication = _bilibili_opus_feed_publication(item, mid)
            if publication is not None:
                opus_unique.setdefault(str(publication["publication_id"]), publication)
        has_more = bool(data.get("has_more"))
        next_offset = str(data.get("offset") or last_opus_id or "")
        opus_pages.append(
            {
                "page_index": len(opus_pages),
                "offset_fingerprint": _fingerprint(offset),
                "item_count": len(raw_items),
                "publication_count": len(opus_unique),
                "has_more": has_more,
                "next_offset_fingerprint": _fingerprint(next_offset),
                "redirects": redirects,
            }
        )
        if not has_more or not next_offset or next_offset in seen_offsets:
            break
        offset = next_offset
        seen_offsets.add(offset)

    combined = {**video_unique, **opus_unique}
    publications = sorted(
        combined.values(),
        key=lambda item: _created_sort_value(item.get("created")),
        reverse=True,
    )[:MAX_PUBLICATIONS]
    all_publications = [*video_unique.values(), *opus_unique.values()]
    author_mids: set[str] = set()
    identity_name = ""
    for publication in all_publications:
        author = _as_dict(publication.get("author"))
        author_mid = str(author.get("mid") or "")
        if author_mid and author_mid != mid:
            continue
        if author_mid:
            author_mids.add(author_mid)
        if not identity_name:
            identity_name = str(author.get("name", ""))
    publications = [
        publication
        for publication in publications
        if not (author_mid := str(_as_dict(publication.get("author")).get("mid") or ""))
        or author_mid == mid
    ]
    recent_image_text = next(
        (
            publication
            for publication in opus_unique.values()
            if publication.get("kind") == "IMAGE_TEXT"
            and str(_as_dict(publication.get("author")).get("mid") or "") == mid
        ),
        {},
    )
    return {
        "platform_creator_id": mid,
        "identity_label": identity_name or mid,
        "author_mids": sorted(author_mids),
        "publications": publications,
        "recent_image_text": recent_image_text,
        "pagination": {
            "pages": [*video_pages, *opus_pages],
            "observed_page_count": len(video_pages) + len(opus_pages),
            "cursor_observed": any(page["offset_fingerprint"] for page in opus_pages),
            "has_more_observed": any(page["has_more"] for page in [*video_pages, *opus_pages]),
            "sources": {
                "submission_video": {
                    "pages": video_pages,
                    "observed_page_count": len(video_pages),
                },
                "submission_opus": {
                    "pages": opus_pages,
                    "observed_page_count": len(opus_pages),
                    "cursor_observed": any(page["offset_fingerprint"] for page in opus_pages),
                },
            },
        },
        "collection_mode": COLLECTION_MODES[Platform.BILIBILI],
        "endpoint_paths": [
            "/x/space/wbi/arc/search",
            "/x/polymer/web-dynamic/v1/opus/feed/space",
        ],
    }


def _as_publication_items(
    raw_items: list[Any],
    *,
    kind: str,
    id_key: str,
    title_key: str,
    created_key: str,
) -> list[dict[str, Any]]:
    result: list[dict[str, Any]] = []
    for raw in raw_items:
        item = _as_dict(raw)
        publication_id = str(item.get(id_key, "")).strip()
        if not publication_id:
            continue
        result.append(
            {
                "publication_id": publication_id,
                "kind": kind,
                "title": str(item.get(title_key, ""))[:200],
                "created": item.get(created_key),
                "pinned": bool(item.get("is_top", False)),
            }
        )
    return result


def extract_bilibili_publications(meter: RequestMeter) -> dict[str, Any]:
    summary = _bilibili_creator_summary(meter)
    unique: dict[str, dict[str, Any]] = {}
    page_records: list[dict[str, Any]] = []
    for page_index, payload_raw in enumerate(meter.json_history.get("/x/space/wbi/arc/search", [])):
        payload = _as_dict(payload_raw)
        data = _as_dict(payload.get("data"))
        page_data = _as_dict(data.get("page"))
        raw_videos = _as_list(_as_dict(data.get("list")).get("vlist"))
        page_records.append(
            {
                "page_index": page_index,
                "page_number": page_data.get("pn"),
                "item_count": len(raw_videos),
                "has_more": page_data.get("has_more"),
                "cursor_fingerprint": _fingerprint(page_data.get("next")),
            }
        )
        for item in _as_publication_items(
            raw_videos,
            kind="VIDEO",
            id_key="bvid",
            title_key="title",
            created_key="created",
        ):
            unique.setdefault(item["publication_id"], item)
    creator_id = str(summary.get("platform_creator_id") or "")
    opus_page_records: list[dict[str, Any]] = []
    for page_index, payload_raw in enumerate(
        meter.json_history.get("/x/polymer/web-dynamic/v1/opus/feed/space", [])
    ):
        payload = _as_dict(payload_raw)
        data = _as_dict(payload.get("data"))
        raw_items = _as_list(data.get("items"))
        opus_page_records.append(
            {
                "page_index": page_index,
                "item_count": len(raw_items),
                "has_more": data.get("has_more"),
                "cursor_fingerprint": _fingerprint(data.get("offset")),
            }
        )
        for raw in raw_items:
            opus_publication = _bilibili_opus_feed_publication(_as_dict(raw), creator_id)
            if opus_publication is not None:
                unique.setdefault(
                    str(opus_publication["publication_id"]),
                    opus_publication,
                )
    publications = list(unique.values())
    videos = [item for item in publications if item["kind"] == "VIDEO"]
    image_text = [item for item in publications if item["kind"] == "IMAGE_TEXT"]
    summary["publications"] = publications[:MAX_PUBLICATIONS]
    summary["videos"] = videos[:MAX_PUBLICATIONS]
    summary["image_text"] = image_text[:MAX_IMAGE_TEXT]
    summary["pagination"] = {
        "pages": [*page_records, *opus_page_records],
        "observed_page_count": len(page_records) + len(opus_page_records),
        "cursor_observed": any(
            item["cursor_fingerprint"] for item in [*page_records, *opus_page_records]
        ),
        "sources": {
            "submission_video": {
                "pages": page_records,
                "observed_page_count": len(page_records),
            },
            "submission_opus": {
                "pages": opus_page_records,
                "observed_page_count": len(opus_page_records),
            },
        },
    }
    return summary


def _douyin_kind(item: dict[str, Any]) -> str:
    if _as_dict(item.get("article_info")) or _as_dict(item.get("article")):
        return "ARTICLE"
    aweme_type = item.get("aweme_type")
    media_type = item.get("media_type")
    if (
        aweme_type in DOUYIN_IMAGE_AWEME_TYPES
        or str(media_type) == "2"
        or _as_list(item.get("images"))
        or _as_list(_as_dict(item.get("image_post_info")).get("images"))
    ):
        return "IMAGE_TEXT"
    if _as_dict(item.get("video")):
        return "VIDEO"
    return "UNKNOWN_TEXT"


def _douyin_listing_images(item: dict[str, Any]) -> list[Any]:
    return _as_list(item.get("images")) or _as_list(
        _as_dict(item.get("image_post_info")).get("images")
    )


def extract_douyin_publications(meter: RequestMeter, target_url: str) -> dict[str, Any]:
    summary, _default_publications = _douyin_publications(meter, target_url)
    unique: dict[str, dict[str, Any]] = {}
    pages: list[dict[str, Any]] = []
    for page_index, payload_raw in enumerate(
        meter.json_history.get("/aweme/v1/web/aweme/post/", [])
    ):
        payload = _as_dict(payload_raw)
        raw_items = _as_list(payload.get("aweme_list"))
        pages.append(
            {
                "page_index": page_index,
                "item_count": len(raw_items),
                "has_more": payload.get("has_more"),
                "cursor_fingerprint": _fingerprint(payload.get("max_cursor")),
            }
        )
        for raw in raw_items:
            item = _as_dict(raw)
            publication_id = str(item.get("aweme_id", "")).strip()
            if not publication_id or publication_id in unique:
                continue
            images = _douyin_listing_images(item)
            video = _as_dict(item.get("video"))
            unique[publication_id] = {
                "publication_id": publication_id,
                "kind": _douyin_kind(item),
                "platform_type": item.get("aweme_type"),
                "title": str(item.get("desc", ""))[:200],
                "created": item.get("create_time"),
                "image_count": len(images),
                "video_metadata_observed": bool(video),
                "pinned": bool(item.get("is_top", False)),
            }
    summary["publications"] = list(unique.values())[:MAX_PUBLICATIONS]
    summary["pagination"] = {
        "pages": pages,
        "observed_page_count": len(pages),
        "distinct_cursor_count": len(
            {page["cursor_fingerprint"] for page in pages if page["cursor_fingerprint"] is not None}
        ),
        "cursor_observed": any(item["cursor_fingerprint"] for item in pages),
        "has_more_observed": any(bool(item["has_more"]) for item in pages),
        "incremental_unique_publications": len(unique),
    }
    return summary


def _bilibili_video_record(
    context: BrowserContext,
    publication: dict[str, Any],
) -> dict[str, Any]:
    bvid = str(publication.get("publication_id", ""))
    started = time.perf_counter()
    view_payload, view_redirects = _get_json(
        context,
        BILIBILI_VIEW_API + "?" + urlencode({"bvid": bvid}),
        headers={
            "Referer": f"https://www.bilibili.com/video/{bvid}",
            "Origin": "https://www.bilibili.com",
        },
    )
    if view_payload.get("code") != 0:
        raise RuntimeError("Bilibili view API returned a non-zero code")
    view_data = _as_dict(view_payload.get("data"))
    if str(view_data.get("bvid", "")).strip() != bvid:
        raise RuntimeError("Bilibili view API identity mismatch")
    pages = _as_list(view_data.get("pages"))
    owner = _as_dict(view_data.get("owner"))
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
        "view_api_redirects": view_redirects,
        "view_api_schema_observed": bool(view_data),
        "author": {
            "mid": str(owner.get("mid", "")),
            "name": str(owner.get("name", ""))[:120],
        },
        "listing_metadata": publication,
        "collection_mode": COLLECTION_MODES[Platform.BILIBILI],
        "latency_ms": (time.perf_counter() - started) * 1000,
    }


class _BilibiliArticleHtmlParser(HTMLParser):
    _BLOCK_TAGS = frozenset(
        {
            "article",
            "br",
            "div",
            "h1",
            "h2",
            "h3",
            "h4",
            "h5",
            "h6",
            "li",
            "p",
            "section",
            "table",
            "tr",
        }
    )

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self._parts: list[str] = []
        self._images: list[str] = []
        self._ignored_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self._ignored_depth += 1
            return
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")
        if tag == "img":
            source = dict(attrs).get("src") or dict(attrs).get("data-src")
            if source:
                self._images.append(source)

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self._ignored_depth:
            self._ignored_depth -= 1
            return
        if tag in self._BLOCK_TAGS:
            self._parts.append("\n")

    def handle_data(self, data: str) -> None:
        if not self._ignored_depth:
            self._parts.append(data)

    def result(self) -> tuple[str, list[str]]:
        text = re.sub(r"[ \t\r\f\v]+", " ", "".join(self._parts))
        text = re.sub(r"\n\s*\n+", "\n", text).strip()
        return text, self._images


def _parse_bilibili_article_html(content: str) -> tuple[str, list[str]]:
    parser = _BilibiliArticleHtmlParser()
    parser.feed(content)
    parser.close()
    return parser.result()


def _bilibili_article_record(
    context: BrowserContext,
    publication: dict[str, Any],
) -> dict[str, Any]:
    article_id = str(publication.get("publication_id", "")).strip()
    payload, redirects = _get_json(
        context,
        BILIBILI_ARTICLE_VIEW_API + "?" + urlencode({"id": article_id}),
        headers={
            "Referer": f"https://www.bilibili.com/read/cv{article_id}",
            "Origin": "https://www.bilibili.com",
        },
    )
    if payload.get("code") != 0:
        raise RuntimeError("Bilibili article view API returned a non-zero code")
    data = _as_dict(payload.get("data"))
    if str(data.get("id", "")).strip() != article_id:
        raise RuntimeError("Bilibili article view API identity mismatch")
    body_text, html_images = _parse_bilibili_article_html(str(data.get("content", "")))
    image_urls: list[str] = []
    for raw in [
        *html_images,
        *_as_list(data.get("image_urls")),
        *_as_list(data.get("origin_image_urls")),
    ]:
        value = str(raw or "")
        if value.startswith("//"):
            value = "https:" + value
        elif value and "://" not in value:
            value = urljoin(f"https://www.bilibili.com/read/cv{article_id}", value)
        if value and value not in image_urls:
            image_urls.append(value)
    return {
        "publication_id": article_id,
        "kind": "IMAGE_TEXT",
        "unified_kind": "BILIBILI_LEGACY_ARTICLE_IMAGE_TEXT",
        "title": str(data.get("title") or publication.get("title") or "")[:200],
        "body_text_length": len(body_text),
        "body_text_excerpt": body_text[:1_000],
        "image_count": len(image_urls),
        "image_hosts": sorted(
            {host for value in image_urls if (host := _url_host(value)) is not None}
        ),
        "canonical_url": publication.get("canonical_url")
        or f"https://www.bilibili.com/read/cv{article_id}",
        "detail_status": "ARTICLE_VIEW_API",
        "article_view_redirects": redirects,
        "article_api_schema_observed": True,
        "collection_mode": COLLECTION_MODES[Platform.BILIBILI],
    }


def _bilibili_content_record(
    context: BrowserContext,
    publication: dict[str, Any],
) -> dict[str, Any]:
    kind = str(publication.get("kind", ""))
    opus_id = str(publication.get("dynamic_id", "")).strip()
    if not opus_id and kind == "IMAGE_TEXT":
        opus_id = str(publication.get("publication_id", "")).strip()
    if opus_id.isdigit():
        return _bilibili_opus_record(
            context,
            opus_id,
            canonical_url=str(publication.get("canonical_url") or ""),
        )
    if publication.get("kind") == "ARTICLE":
        return _bilibili_article_record(context, publication)
    body = str(publication.get("body_text", ""))
    return {
        "publication_id": publication.get("publication_id"),
        "kind": publication.get("kind"),
        "title": publication.get("title"),
        "body_text_length": len(body),
        "body_text_excerpt": body[:500],
        "image_count": int(publication.get("image_count") or 0),
        "image_hosts": list(publication.get("image_hosts") or []),
        "canonical_url": publication.get("canonical_url"),
        "detail_status": "DYNAMIC_API_PAYLOAD_ONLY",
        "collection_mode": COLLECTION_MODES[Platform.BILIBILI],
    }


def _bilibili_opus_record(
    context: BrowserContext,
    opus_id: str,
    *,
    canonical_url: str = "",
) -> dict[str, Any]:
    payload, redirects = _get_json(
        context,
        BILIBILI_OPUS_DETAIL_API
        + "?"
        + urlencode(
            {
                "id": opus_id,
                "timezone_offset": "-480",
                "features": BILIBILI_OPUS_FEATURES,
            }
        ),
        headers={
            "Referer": f"https://www.bilibili.com/opus/{opus_id}",
            "Origin": "https://www.bilibili.com",
        },
    )
    if payload.get("code") != 0:
        raise PlatformError(
            ErrorCode.PLATFORM_UNAVAILABLE,
            "Bilibili Opus detail API returned a non-zero code",
            retryable=False,
        )
    data = _as_dict(payload.get("data"))
    detail = _as_dict(data.get("item"))
    if not detail:
        fallback = _as_dict(data.get("fallback"))
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Bilibili Opus detail API returned no item"
            + (
                f" (fallback_type={fallback.get('type')})"
                if fallback.get("type") is not None
                else ""
            ),
            retryable=False,
        )
    actual_id = str(detail.get("id_str", "")).strip()
    if actual_id != opus_id:
        raise PlatformError(
            ErrorCode.SCHEMA_CHANGED,
            "Bilibili Opus detail API identity mismatch",
            retryable=False,
        )
    basic = _as_dict(detail.get("basic"))
    modules = [_as_dict(item) for item in _as_list(detail.get("modules"))]
    content_module = next(
        (item for item in modules if item.get("module_type") == "MODULE_TYPE_CONTENT"),
        {},
    )
    title_module = next(
        (item for item in modules if item.get("module_type") == "MODULE_TYPE_TITLE"),
        {},
    )
    author_module = next(
        (item for item in modules if item.get("module_type") == "MODULE_TYPE_AUTHOR"),
        {},
    )
    paragraphs = _as_list(_as_dict(content_module.get("module_content")).get("paragraphs"))
    body_parts: list[str] = []
    image_urls: list[str] = []
    text_paragraph_count = 0
    for paragraph_raw in paragraphs:
        paragraph = _as_dict(paragraph_raw)
        node_text: list[str] = []
        for node_raw in _as_list(_as_dict(paragraph.get("text")).get("nodes")):
            node = _as_dict(node_raw)
            word = _as_dict(node.get("word"))
            words = str(word.get("words", ""))
            rich = _as_dict(node.get("rich"))
            rich_text = str(rich.get("orig_text") or rich.get("text") or "")
            value = words or rich_text
            if value:
                node_text.append(value)
        if node_text:
            body_parts.append("".join(node_text))
            text_paragraph_count += 1
        for picture_raw in _as_list(_as_dict(paragraph.get("pic")).get("pics")):
            picture = _as_dict(picture_raw)
            value = str(picture.get("url", ""))
            if value and value not in image_urls:
                image_urls.append(value)
    raw_type = detail.get("type")
    if raw_type not in {0, 1}:
        raise PlatformError(
            ErrorCode.UNSUPPORTED_FEATURE,
            "Bilibili Opus type is not supported",
            retryable=False,
        )
    body_text = "\n".join(body_parts)[:20_000]
    author = _as_dict(author_module.get("module_author"))
    title = str(_as_dict(title_module.get("module_title")).get("text") or basic.get("title") or "")[
        :200
    ]
    return {
        "publication_id": actual_id,
        "kind": "IMAGE_TEXT",
        "unified_kind": "BILIBILI_OPUS_IMAGE_TEXT",
        "opus_content_form": "ARTICLE_OPUS" if raw_type == 1 else "IMAGE_TEXT_OPUS",
        "title": title,
        "body_text_length": len(body_text),
        "body_text_excerpt": body_text[:1_000],
        "paragraph_count": text_paragraph_count,
        "image_count": len(image_urls),
        "image_hosts": sorted(
            {host for value in image_urls if (host := _url_host(value)) is not None}
        ),
        "canonical_url": _safe_route(canonical_url or f"https://www.bilibili.com/opus/{opus_id}"),
        "created": author.get("pub_ts"),
        "author": {
            "mid": str(author.get("mid") or basic.get("uid") or ""),
            "name": str(author.get("name", ""))[:120],
        },
        "opus_type": raw_type,
        "detail_status": "OPUS_DETAIL_API",
        "opus_detail_redirects": redirects,
        "collection_mode": COLLECTION_MODES[Platform.BILIBILI],
    }


def _douyin_image_record(raw: Any, index: int) -> dict[str, Any]:
    item = _as_dict(raw)
    urls = (
        [raw] if isinstance(raw, str) else [str(value) for value in _as_list(item.get("url_list"))]
    )
    return {
        "index": index,
        "width": item.get("width"),
        "height": item.get("height"),
        "uri_present": bool(item.get("uri")),
        "url_hosts": sorted({host for value in urls if (host := _url_host(value)) is not None}),
    }


def _douyin_detail_route(kind: str) -> str:
    if kind == "ARTICLE":
        return "article"
    if kind in {"IMAGE_TEXT", "TEXT_POST"}:
        return "note"
    return "video"


def _douyin_detail_from_history(
    history: list[Any],
    publication_id: str,
    kind: str,
) -> dict[str, Any]:
    details = [
        detail
        for payload in reversed(history)
        if (detail := _as_dict(_as_dict(payload).get("aweme_detail")))
    ]
    for detail in details:
        if str(detail.get("aweme_id", "")) == publication_id:
            return detail
        article = _as_dict(detail.get("article_info")) or _as_dict(detail.get("article"))
        if kind == "ARTICLE" and str(article.get("article_id", "")) == publication_id:
            return detail
    if len(details) == 1:
        return details[0]
    raise PlatformError(
        ErrorCode.SCHEMA_CHANGED,
        "Douyin detail response identity did not match the requested publication",
        retryable=False,
    )


def _find_douyin_ssr_aweme(value: Any, target_id: str) -> dict[str, Any] | None:
    if isinstance(value, dict):
        if str(value.get("awemeId", value.get("aweme_id", ""))) == target_id:
            return value
        children = list(value.values())
    elif isinstance(value, list):
        children = value
    else:
        return None
    for child in children:
        found = _find_douyin_ssr_aweme(child, target_id)
        if found:
            return found
    return None


def _douyin_ssr_detail_from_scripts(
    scripts: list[str],
    publication_id: str,
) -> dict[str, Any]:
    pattern = re.compile(
        r'self\.__pace_f\.push\(\[1,("(?:\\.|[^"\\])*")\]\)',
        re.DOTALL,
    )
    for script in scripts:
        if publication_id not in script:
            continue
        match = pattern.search(script)
        if match is None:
            continue
        try:
            flight = json.loads(match.group(1))
            array_start = flight.find("[")
            payload = json.loads(flight[array_start:]) if array_start >= 0 else None
        except json.JSONDecodeError:
            continue
        aweme = _as_dict(_find_douyin_ssr_aweme(payload, publication_id))
        detail = _as_dict(_as_dict(aweme.get("aweme")).get("detail"))
        if str(detail.get("awemeId", "")) != publication_id:
            continue
        author = _as_dict(detail.get("authorInfo"))
        normalized = dict(detail)
        normalized["aweme_id"] = str(detail.get("awemeId", ""))
        normalized["aweme_type"] = detail.get("awemeType")
        normalized["author"] = {
            "sec_uid": str(author.get("secUid", "")),
            "uid": str(author.get("uid", "")),
        }
        normalized_images: list[dict[str, Any]] = []
        for raw_image in _as_list(detail.get("images")):
            image = dict(_as_dict(raw_image))
            image["url_list"] = _as_list(image.get("urlList"))
            normalized_images.append(image)
        normalized["images"] = normalized_images
        return normalized
    raise PlatformError(
        ErrorCode.SCHEMA_CHANGED,
        "Douyin page did not expose the requested SSR Aweme JSON",
        retryable=False,
    )


def _douyin_article_content(
    value: Any,
) -> tuple[str, list[str]]:
    if isinstance(value, str):
        if value.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except json.JSONDecodeError:
                pass
            else:
                return _douyin_article_content(parsed)
        if "<" in value:
            return _parse_bilibili_article_html(value)
        return _markdown_text_and_images(value)
    if isinstance(value, list):
        text_parts: list[str] = []
        images: list[str] = []
        for item in value:
            text, item_images = _douyin_article_content(item)
            if text:
                text_parts.append(text)
            images.extend(item_images)
        return "\n".join(text_parts), images
    if isinstance(value, dict):
        for preferred_key in ("markdown", "long_article_abstract"):
            if preferred_key in value:
                return _douyin_article_content(value[preferred_key])
        text_parts = []
        images = []
        for key in ("text", "content", "rich_text", "plain_text", "word", "paragraphs"):
            if key not in value:
                continue
            text, item_images = _douyin_article_content(value[key])
            if text:
                text_parts.append(text)
            images.extend(item_images)
        return "\n".join(text_parts), images
    return "", []


def _markdown_text_and_images(value: str) -> tuple[str, list[str]]:
    image_pattern = r"!\[[^\]]*\]\((https?://[^)\s]+)(?:\s+[^)]*)?\)"
    images = re.findall(image_pattern, value)
    text = re.sub(image_pattern, "", value)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    return text, images


def _douyin_video_record(page: Page, publication: dict[str, Any]) -> dict[str, Any]:
    publication_id = str(publication.get("publication_id", ""))
    kind = str(publication.get("kind", "VIDEO"))
    route = _douyin_detail_route(kind)
    meter = RequestMeter()
    page.on("request", meter.request)
    page.on("response", meter.response)
    started = time.perf_counter()
    try:
        page.goto(
            f"https://www.douyin.com/{route}/{publication_id}",
            wait_until="domcontentloaded",
            timeout=90_000,
        )
        page.wait_for_timeout(10_000)
        history = meter.json_history.get("/aweme/v1/web/aweme/detail/", [])
        detail_status = "AWEME_DETAIL_API"
        try:
            detail = _douyin_detail_from_history(history, publication_id, kind)
        except PlatformError:
            if kind not in {"IMAGE_TEXT", "TEXT_POST"}:
                raise
            scripts = page.eval_on_selector_all(
                "script",
                "elements => elements.map((element) => element.textContent || '')",
            )
            detail = _douyin_ssr_detail_from_scripts(scripts, publication_id)
            detail_status = "BROWSER_SSR_PACE_JSON"
        video = _as_dict(detail.get("video"))
        author = _as_dict(detail.get("author"))
        images = [
            _douyin_image_record(item, index)
            for index, item in enumerate(_as_list(detail.get("images")))
        ]
        article_info = _as_dict(detail.get("article_info")) or _as_dict(detail.get("article"))
        article_body, article_content_images = _douyin_article_content(
            article_info.get("article_content") or article_info.get("content")
        )
        article_body, remaining_markdown_images = _markdown_text_and_images(article_body)
        article_content_images.extend(remaining_markdown_images)
        article_image_items = (
            _as_list(article_info.get("images"))
            or _as_list(article_info.get("cover_images"))
            or article_content_images
        )
        article_images = [
            _douyin_image_record(item, index) for index, item in enumerate(article_image_items[:50])
        ]
        parts = _as_list(detail.get("parts")) or _as_list(video.get("parts"))
        return {
            "publication_id": publication_id,
            "kind": kind,
            "page_title": page.title()[:200],
            "final_route": _safe_route(page.url),
            "detail_schema_observed": bool(detail),
            "detail_status": detail_status,
            "detail_aweme_id": str(detail.get("aweme_id", "")),
            "detail_aweme_type": detail.get("aweme_type"),
            "description_length": len(str(detail.get("desc", ""))),
            "video_metadata_observed": bool(video),
            "video_duration_ms": video.get("duration"),
            "image_count": len(images),
            "images": images,
            "part_count": len(parts),
            "parts": [
                {
                    "index": index,
                    "duration_ms": _as_dict(part).get("duration"),
                }
                for index, part in enumerate(parts[:20])
            ],
            "article_metadata_observed": bool(article_info),
            "article_keys": sorted(article_info)[:30],
            "article_title": str(
                article_info.get("article_title") or article_info.get("title") or ""
            )[:200],
            "article_body_text_length": len(article_body),
            "article_body_text_excerpt": article_body[:1_000],
            "article_image_count": len(article_images),
            "article_images": article_images,
            "detail_route": route,
            "author_sec_uid": str(author.get("sec_uid", "")),
            "author_uid": str(author.get("uid", "")),
            "navigation_latency_ms": (time.perf_counter() - started) * 1000,
            "request_counters": meter.payload(),
            "listing_metadata": publication,
        }
    finally:
        page.remove_listener("request", meter.request)
        page.remove_listener("response", meter.response)


def _douyin_record_with_retry(
    context: BrowserContext,
    publication: dict[str, Any],
) -> dict[str, Any]:
    last_error: Exception | None = None
    for _attempt in range(2):
        page = context.new_page()
        try:
            return _douyin_video_record(page, publication)
        except PlatformError:
            raise
        except Exception as exc:
            last_error = exc
        finally:
            page.close()
    assert last_error is not None
    raise last_error


def _scroll_publications(page: Page, *, scrolls: int) -> None:
    for _ in range(scrolls):
        page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.9))")
        page.wait_for_timeout(2_000)


def _scroll_douyin_until_distinct_pages(
    page: Page,
    meter: RequestMeter,
    *,
    target_pages: int = 3,
    max_scrolls: int = 12,
) -> None:
    for _ in range(max_scrolls):
        page.evaluate("window.scrollBy(0, Math.floor(window.innerHeight * 0.9))")
        page.wait_for_timeout(2_000)
        history = [
            _as_dict(item) for item in meter.json_history.get("/aweme/v1/web/aweme/post/", [])
        ]
        distinct_cursors = {
            str(item.get("max_cursor")) for item in history if item.get("max_cursor") is not None
        }
        if len(distinct_cursors) >= target_pages:
            return
        if history and not any(bool(item.get("has_more")) for item in history[-2:]):
            return


def _manual_content_records(
    platform: Platform,
    context: BrowserContext,
    target_url: str,
    content_urls: tuple[str, ...],
) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    expected_bilibili_mid = (
        _target_bilibili_mid(target_url) if platform == Platform.BILIBILI else ""
    )
    expected_douyin_sec_uid = (
        urlsplit(target_url).path.rstrip("/").rsplit("/", 1)[-1]
        if platform == Platform.DOUYIN
        else ""
    )
    for content_url in content_urls:
        safe_url = _safe_route(content_url)
        try:
            link = parse_platform_link(platform, content_url)
            page: Any = None
            try:
                if platform == Platform.BILIBILI:
                    if link.kind == LinkKind.OPUS:
                        record = _bilibili_opus_record(
                            context,
                            str(link.platform_id or ""),
                            canonical_url=content_url,
                        )
                    elif link.kind == LinkKind.ARTICLE:
                        article_id = str(link.platform_id or "")
                        if article_id.startswith("cv"):
                            article_id = article_id[2:]
                        record = _bilibili_article_record(
                            context,
                            {
                                "publication_id": article_id,
                                "kind": "ARTICLE",
                                "canonical_url": content_url,
                            },
                        )
                    elif link.kind == LinkKind.VIDEO:
                        record = _bilibili_video_record(
                            context,
                            {
                                "publication_id": link.platform_id,
                                "kind": "VIDEO",
                                "canonical_url": content_url,
                            },
                        )
                    else:
                        raise PlatformError(
                            ErrorCode.UNSUPPORTED_FEATURE,
                            "Bilibili manual content type is not supported",
                            retryable=False,
                        )
                    actual_mid = str(_as_dict(record.get("author")).get("mid", ""))
                    if actual_mid != expected_bilibili_mid:
                        raise PlatformError(
                            ErrorCode.TARGET_MISMATCH,
                            "Bilibili manual content author does not match target profile",
                            retryable=False,
                        )
                else:
                    record = _douyin_record_with_retry(
                        context,
                        {
                            "publication_id": link.platform_id,
                            "kind": link.kind.value,
                            "title": "",
                            "canonical_url": content_url,
                        },
                    )
                    author_sec_uid = str(record.get("author_sec_uid", ""))
                    if author_sec_uid != expected_douyin_sec_uid:
                        raise PlatformError(
                            ErrorCode.TARGET_MISMATCH,
                            "Douyin manual content author does not match target profile",
                            retryable=False,
                        )
                records.append(
                    {
                        "status": "COMPLETED",
                        "input_url": safe_url,
                        "link_kind": link.kind.value,
                        **record,
                    }
                )
            finally:
                if page is not None:
                    page.close()
        except (LinkPolicyError, PlatformError) as exc:
            records.append(
                {
                    "status": "FAILED",
                    "input_url": safe_url,
                    "error": (
                        exc.to_public_dict()
                        if isinstance(exc, PlatformError)
                        else {
                            "code": ErrorCode.INVALID_INPUT.value,
                            "message": redact_sensitive_text(exc),
                            "retryable": False,
                        }
                    ),
                }
            )
        except Exception as exc:
            records.append(
                {
                    "status": "FAILED",
                    "input_url": safe_url,
                    "error": {
                        "code": ErrorCode.SCHEMA_CHANGED.value,
                        "message": (
                            "Manual content probe failed before producing evidence "
                            f"({type(exc).__name__})"
                        ),
                        "retryable": False,
                    },
                }
            )
    return records


def _run_bilibili(
    browser: Browser,
    run: StageB3Run,
    storage_state: dict[str, Any],
) -> dict[str, Any]:
    context = _new_context(browser, storage_state)
    try:
        first = collect_bilibili_publications(context, run.target_url)
        first_ids = [
            str(item.get("publication_id")) for item in _as_list(first.get("publications"))
        ]
        snapshot = collect_bilibili_publications(context, run.target_url)
        snapshot_ids = [
            str(item.get("publication_id")) for item in _as_list(snapshot.get("publications"))
        ]
        videos = [
            _as_dict(item)
            for item in _as_list(snapshot.get("publications"))
            if _as_dict(item).get("kind") == "VIDEO"
        ][:MAX_VIDEOS]
        recent_image_text = _as_dict(snapshot.get("recent_image_text"))
        content_publications = [recent_image_text] if recent_image_text else []
        video_details = [_bilibili_video_record(context, item) for item in videos]
        content_details = [_bilibili_content_record(context, item) for item in content_publications]
        manual_content_details = _manual_content_records(
            Platform.BILIBILI,
            context,
            run.target_url,
            run.content_urls,
        )
        actual_uid = str(snapshot.get("platform_creator_id", ""))
        part_count = sum(int(item.get("part_count") or 0) for item in video_details)
        identity_matches = any(
            str(mid) == actual_uid for mid in _as_list(snapshot.get("author_mids"))
        )
        evidence = {
            "publication_list": bool(snapshot.get("publications")),
            "video_detail": any(
                bool(item.get("view_api_schema_observed")) and bool(item.get("title"))
                for item in video_details
            ),
            "part_or_cid": part_count > 0,
            "new_image_text_discovered": bool(recent_image_text)
            and recent_image_text.get("kind") == "IMAGE_TEXT"
            and str(_as_dict(recent_image_text.get("author")).get("mid") or "")
            == _target_bilibili_mid(run.target_url),
            "image_text_detail": any(
                item.get("publication_id") == recent_image_text.get("publication_id")
                and item.get("kind") == "IMAGE_TEXT"
                and item.get("opus_type") == 0
                and item.get("opus_content_form") == "IMAGE_TEXT_OPUS"
                and str(_as_dict(item.get("author")).get("mid") or "")
                == _target_bilibili_mid(run.target_url)
                and (
                    int(item.get("image_count") or 0) > 0
                    or int(item.get("body_text_length") or 0) > 0
                )
                for item in content_details
            ),
        }
        selected_video_details_completed = all(
            bool(item.get("view_api_schema_observed")) and bool(item.get("title"))
            for item in video_details
        )
        selected_image_text_details_completed = all(
            item.get("kind") == "IMAGE_TEXT"
            and (
                int(item.get("image_count") or 0) > 0 or int(item.get("body_text_length") or 0) > 0
            )
            for item in content_details
        )
        target_evidence = {
            "publication_list": bool(snapshot.get("publications")),
            "content_detail": bool(video_details or content_details or manual_content_details),
            "selected_video_details_completed": selected_video_details_completed,
            "selected_image_text_details_completed": selected_image_text_details_completed,
            "manual_content_requests_completed": all(
                item.get("status") == "COMPLETED" for item in manual_content_details
            ),
        }
        target_status, acceptance_status = _target_and_acceptance_status(
            identity_matches,
            target_evidence=target_evidence,
            acceptance_evidence=evidence,
        )
        return {
            "status": target_status,
            "target_status": target_status,
            "acceptance_status": acceptance_status,
            "platform": "bilibili",
            "completed_at": _now(),
            "approval_reference": run.approval_reference,
            "target_url": _safe_route(run.target_url),
            "collection_mode": COLLECTION_MODES[Platform.BILIBILI],
            "browser_used_for_publication_acquisition": True,
            "browser_network_mode": "BROWSER_CONTEXT_REQUEST",
            "encrypted_storage_state_restored": True,
            "identity": {
                "expected_id": _target_bilibili_mid(run.target_url),
                "actual_id": actual_uid,
                "matches": identity_matches,
                "label": snapshot.get("identity_label"),
            },
            "publications": snapshot.get("publications", []),
            "pagination": snapshot.get("pagination", {}),
            "video_details": video_details,
            "content_details": content_details,
            "manual_content_details": manual_content_details,
            "repeat_scan": {
                "first_publication_ids": first_ids,
                "second_publication_ids": snapshot_ids,
                "same_recent_set": first_ids == snapshot_ids,
            },
            "target_evidence": target_evidence,
            "acceptance_evidence": evidence,
            "evidence": evidence,
            "recent_image_text": recent_image_text,
            "endpoint_paths": snapshot.get("endpoint_paths", []),
            "remote_media_urls_logged": False,
        }
    finally:
        context.close()


def _run_douyin(
    browser: Browser,
    run: StageB3Run,
    storage_state: dict[str, Any],
) -> dict[str, Any]:
    context = _new_context(browser, storage_state)
    page = context.new_page()
    meter = RequestMeter()
    page.on("request", meter.request)
    page.on("response", meter.response)
    try:
        page.goto(run.target_url, wait_until="domcontentloaded", timeout=90_000)
        page.wait_for_timeout(8_000)
        _scroll_douyin_until_distinct_pages(page, meter, target_pages=3)
        first = extract_douyin_publications(meter, run.target_url)
        first_ids = [
            str(item.get("publication_id")) for item in _as_list(first.get("publications"))
        ]
        page.reload(wait_until="domcontentloaded", timeout=90_000)
        page.wait_for_timeout(6_000)
        _scroll_publications(page, scrolls=1)
        snapshot = extract_douyin_publications(meter, run.target_url)
        snapshot_ids = [
            str(item.get("publication_id")) for item in _as_list(snapshot.get("publications"))
        ]
        video_items = [
            _as_dict(item)
            for item in _as_list(snapshot.get("publications"))
            if _as_dict(item).get("kind") == "VIDEO"
        ][:MAX_VIDEOS]
        image_text_items = [
            _as_dict(item)
            for item in _as_list(snapshot.get("publications"))
            if _as_dict(item).get("kind") == "IMAGE_TEXT"
        ][:MAX_IMAGE_TEXT]
        article_items = [
            _as_dict(item)
            for item in _as_list(snapshot.get("publications"))
            if _as_dict(item).get("kind") == "ARTICLE"
        ][:MAX_ARTICLES]
        detail_items = [*video_items, *image_text_items, *article_items]
        details = [_douyin_video_record(context.new_page(), item) for item in detail_items]
        manual_content_details = _manual_content_records(
            Platform.DOUYIN,
            context,
            run.target_url,
            run.content_urls,
        )
        expected_id = urlsplit(run.target_url).path.rstrip("/").rsplit("/", 1)[-1]
        actual_id = str(snapshot.get("platform_creator_id", ""))
        identity_matches = expected_id == actual_id
        evidence = {
            "publication_list": bool(snapshot.get("publications")),
            "pagination_three_pages": int(
                _as_dict(snapshot.get("pagination")).get("distinct_cursor_count", 0)
            )
            >= 3,
            "video_detail": any(
                item.get("kind") == "VIDEO" and item.get("detail_schema_observed")
                for item in details
            ),
            "image_text_detail": any(
                item.get("kind") == "IMAGE_TEXT"
                and item.get("detail_schema_observed")
                and int(item.get("image_count") or 0) > 0
                for item in details
            )
            or any(
                item.get("status") == "COMPLETED"
                and item.get("kind") == "IMAGE_TEXT"
                and item.get("detail_schema_observed") is True
                and int(item.get("image_count") or 0) > 0
                for item in manual_content_details
            ),
            "article_detail": any(
                item.get("kind") == "ARTICLE"
                and item.get("article_metadata_observed") is True
                and (
                    int(item.get("article_body_text_length") or 0) > 0
                    or int(item.get("article_image_count") or 0) > 0
                )
                for item in details
            )
            or any(
                item.get("status") == "COMPLETED"
                and item.get("kind") == "ARTICLE"
                and item.get("article_metadata_observed") is True
                and (
                    int(item.get("article_body_text_length") or 0) > 0
                    or int(item.get("article_image_count") or 0) > 0
                )
                for item in manual_content_details
            ),
        }
        compatible_part_metadata = any(int(item.get("part_count") or 0) > 0 for item in details)
        acceptance_evidence = {
            "publication_list": evidence["publication_list"],
            "pagination_three_pages": evidence["pagination_three_pages"],
            "video_detail": evidence["video_detail"],
            "image_text_detail": evidence["image_text_detail"],
            "article_detail": evidence["article_detail"],
        }
        target_evidence = {
            "publication_list": bool(snapshot.get("publications")),
            "content_detail": bool(details or manual_content_details),
            "selected_details_completed": all(
                bool(item.get("detail_schema_observed")) for item in details
            ),
            "manual_content_requests_completed": all(
                item.get("status") == "COMPLETED" for item in manual_content_details
            ),
        }
        target_status, acceptance_status = _target_and_acceptance_status(
            identity_matches,
            target_evidence=target_evidence,
            acceptance_evidence=acceptance_evidence,
        )
        return {
            "status": target_status,
            "target_status": target_status,
            "acceptance_status": acceptance_status,
            "platform": "douyin",
            "completed_at": _now(),
            "approval_reference": run.approval_reference,
            "target_url": _safe_route(run.target_url),
            "collection_mode": COLLECTION_MODES[Platform.DOUYIN],
            "browser_used_for_publication_acquisition": True,
            "browser_network_mode": "PAGE_RESPONSE_INTERCEPTION",
            "encrypted_storage_state_restored": True,
            "identity": {
                "expected_id": expected_id,
                "actual_id": actual_id,
                "matches": identity_matches,
                "label": snapshot.get("identity_label"),
            },
            "publications": snapshot.get("publications", []),
            "pagination": snapshot.get("pagination", {}),
            "details": details,
            "manual_content_details": manual_content_details,
            "interception": {
                "allowed_paths": sorted(DOUYIN_INTERCEPTED_PATHS),
                "captured_json_paths": sorted(
                    path for path in meter.json_history if path in DOUYIN_INTERCEPTED_PATHS
                ),
                "request_counts": {
                    path: len(meter.json_history.get(path, []))
                    for path in sorted(DOUYIN_INTERCEPTED_PATHS)
                },
                "capture_errors": dict(sorted(meter.json_capture_errors.items())),
            },
            "repeat_scan": {
                "first_publication_ids": first_ids,
                "second_publication_ids": snapshot_ids,
                "same_recent_set": first_ids == snapshot_ids,
            },
            "target_evidence": target_evidence,
            "acceptance_evidence": acceptance_evidence,
            "evidence": evidence,
            "optional_capabilities": {
                "compatible_video_parts_observed": compatible_part_metadata,
                "douyin_video_parts_required": False,
            },
            "network": meter.payload(),
            "remote_media_urls_logged": False,
        }
    finally:
        context.close()


@dataclass(frozen=True)
class StageB3Run:
    platform: Platform
    target_url: str
    credential_id: str
    state_dir: Path
    key_file: Path
    output_dir: Path
    approval_reference: str
    content_urls: tuple[str, ...] = ()
    auto_login: bool = False
    login_timeout_s: int = 900


def _ensure_stage_b3_session(
    run: StageB3Run,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    if not run.auto_login:
        storage_state = _storage_state(run)
        auth_preflight = _auth_preflight(
            platform=run.platform,
            target_url=run.target_url,
            state_dir=run.state_dir,
            key_file=run.key_file,
            credential_id=run.credential_id,
        )
        return (
            storage_state,
            auth_preflight,
            {
                "auth_source": "STORED",
                "state_reused": True,
                "qr_scan_used": False,
            },
        )

    login_run = LoginRun(
        platform=run.platform,
        target_url=run.target_url,
        credential_id=run.credential_id,
        state_dir=run.state_dir,
        key_file=run.key_file,
        output_dir=run.output_dir,
        approval_reference=run.approval_reference,
        timeout_s=run.login_timeout_s,
    )
    session = ensure_authorized_session(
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
    return (
        session.storage_state,
        session.auth,
        {
            "auth_source": session.source.value,
            "state_reused": session.state_reused,
            "qr_scan_used": session.qr_scan_used,
            "initial_state_status": session.initial_state_status.value,
        },
    )


def run_stage_b3(run: StageB3Run) -> Path:
    run.output_dir.mkdir(parents=True, exist_ok=True)
    try:
        storage_state, auth_preflight, session_evidence = _ensure_stage_b3_session(run)
        with sync_playwright() as playwright:
            browser = _launch_browser(playwright)
            try:
                result = (
                    _run_bilibili(browser, run, storage_state)
                    if run.platform == Platform.BILIBILI
                    else _run_douyin(browser, run, storage_state)
                )
            finally:
                browser.close()
        result["browser_egress_proxy"] = browser_egress_proxy().snapshot()
        result["auth_preflight"] = auth_preflight
        result["session"] = session_evidence
    except PlatformError as exc:
        result = {
            "status": exc.code.value,
            "platform": run.platform.value,
            "completed_at": _now(),
            "approval_reference": run.approval_reference,
            "target_url": _safe_route(run.target_url),
            "provider_state": "UNKNOWN",
            "requires_rescan": exc.code == ErrorCode.AUTH_EXPIRED,
            "permission_review": exc.code == ErrorCode.PERMISSION_DENIED,
            "error": exc.to_public_dict(),
            "encrypted_storage_state_restored": False,
            "credential_values_logged": False,
        }
    path = run.output_dir / f"{run.platform.value}-stage-b3.json"
    _write_json(path, result)
    return path


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="POC-03 Stage B3 content probe")
    parser.add_argument("--platform", required=True, choices=[item.value for item in Platform])
    parser.add_argument("--target-url", required=True)
    parser.add_argument("--credential-id", required=True)
    parser.add_argument("--state-dir", required=True, type=Path)
    parser.add_argument("--key-file", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    parser.add_argument("--approval-reference", required=True)
    parser.add_argument("--content-url", action="append", default=[])
    parser.add_argument("--auto-login", action=argparse.BooleanOptionalAction, default=True)
    parser.add_argument("--login-timeout-s", type=int, default=900)
    return parser.parse_args()


def main() -> int:
    args = parse_args()
    path = run_stage_b3(
        StageB3Run(
            platform=Platform(args.platform),
            target_url=args.target_url,
            credential_id=args.credential_id,
            state_dir=args.state_dir,
            key_file=args.key_file,
            output_dir=args.output_dir,
            approval_reference=args.approval_reference,
            content_urls=tuple(args.content_url),
            auto_login=args.auto_login,
            login_timeout_s=args.login_timeout_s,
        )
    )
    result = _as_dict(json.loads(path.read_text(encoding="utf-8")))
    print(
        f"target={result.get('target_status', result.get('status', 'UNKNOWN'))} "
        f"acceptance={result.get('acceptance_status', 'UNKNOWN')}: "
        f"Stage B3 content evidence written to {path}"
    )
    return 0 if result.get("status") in {"PASS", "PARTIAL_PASS"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
