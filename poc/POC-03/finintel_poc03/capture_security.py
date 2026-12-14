from __future__ import annotations

import copy
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from .models import Platform

PLATFORM_AUTH_DOMAINS: dict[Platform, frozenset[str]] = {
    Platform.BILIBILI: frozenset({"bilibili.com"}),
    Platform.DOUYIN: frozenset({"douyin.com", "iesdouyin.com"}),
}

_SENSITIVE_ASSIGNMENT = re.compile(
    r"(?i)\b("
    r"cookie|authorization|proxy-authorization|sessdata|sessionid|sessionid_ss|"
    r"ttwid|mstoken|a_bogus|x-bogus|signature|sig|token"
    r")(\s*[:=]\s*)([^;,\s'\"]+)"
)
_URL_PATTERN = re.compile(r"https?://[^\s'\"<>]+", re.IGNORECASE)


def _normalized_domain(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    domain = value.strip().lower().lstrip(".").rstrip(".")
    if not domain or any(character in domain for character in " /\\@:*[]\r\n\t"):
        return None
    return domain


def _domain_in_scope(value: Any, platform: Platform) -> bool:
    domain = _normalized_domain(value)
    if domain is None:
        return False
    return any(
        domain == allowed or domain.endswith(f".{allowed}")
        for allowed in PLATFORM_AUTH_DOMAINS[platform]
    )


def _origin_in_scope(value: Any, platform: Platform) -> bool:
    if not isinstance(value, str):
        return False
    parsed = urlsplit(value)
    try:
        port = parsed.port
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and parsed.username is None
        and parsed.password is None
        and port in {None, 443}
        and _domain_in_scope(parsed.hostname, platform)
    )


@dataclass(frozen=True)
class ScopedStorageState:
    state: dict[str, Any] = field(repr=False)
    accepted_cookies: int
    dropped_cookies: int
    accepted_origins: int
    dropped_origins: int

    @property
    def scope_only(self) -> bool:
        return self.dropped_cookies == 0 and self.dropped_origins == 0

    @property
    def has_platform_state(self) -> bool:
        return bool(self.state["cookies"] or self.state["origins"])


def scope_storage_state(platform: Platform, state: Any) -> ScopedStorageState:
    """Return only authentication state that can be scoped to one platform.

    Playwright storage state may contain cookies and local-storage origins for
    unrelated sites. Passing them to a platform BrowserContext would expand the
    credential access scope, so records outside the platform's own domains are
    removed before validation, persistence or browser restore.
    """

    if not isinstance(state, dict):
        raise ValueError("storage state must be an object")
    raw_cookies = state.get("cookies", [])
    raw_origins = state.get("origins", [])
    if not isinstance(raw_cookies, list) or not isinstance(raw_origins, list):
        raise ValueError("storage state cookies and origins must be lists")

    cookies = [
        copy.deepcopy(cookie)
        for cookie in raw_cookies
        if isinstance(cookie, dict) and _domain_in_scope(cookie.get("domain"), platform)
    ]
    origins = [
        copy.deepcopy(origin)
        for origin in raw_origins
        if isinstance(origin, dict) and _origin_in_scope(origin.get("origin"), platform)
    ]
    scoped_state: dict[str, Any] = {"cookies": cookies, "origins": origins}
    return ScopedStorageState(
        state=scoped_state,
        accepted_cookies=len(cookies),
        dropped_cookies=len(raw_cookies) - len(cookies),
        accepted_origins=len(origins),
        dropped_origins=len(raw_origins) - len(origins),
    )


def redact_url(value: str) -> str:
    """Reduce a URL to origin-level context for logs and error evidence."""

    parsed = urlsplit(value)
    host = (parsed.hostname or "").lower().rstrip(".")
    if parsed.scheme not in {"http", "https"} or not host:
        return "<redacted-url>"
    return f"{parsed.scheme}://{host}/<redacted>"


def redact_sensitive_text(value: Any, *, max_length: int = 300) -> str:
    """Remove URLs, query strings and credential-like assignments from text."""

    text = str(value).replace("\r", " ").replace("\n", " ")
    text = _URL_PATTERN.sub(lambda match: redact_url(match.group(0)), text)
    text = _SENSITIVE_ASSIGNMENT.sub(
        lambda match: f"{match.group(1)}{match.group(2)}<redacted>",
        text,
    )
    return text[:max_length]


def safe_content_type(value: Any, *, fallback: str = "application/octet-stream") -> str:
    """Return a header-safe media type without parameters or control characters."""

    if not isinstance(value, str):
        return fallback
    media_type = value.split(";", 1)[0].strip().lower()
    if re.fullmatch(
        r"[a-z0-9][a-z0-9!#$&^_.+-]{0,126}/[a-z0-9][a-z0-9!#$&^_.+-]{0,126}", media_type
    ):
        return media_type
    return fallback
