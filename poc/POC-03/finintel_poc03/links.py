from __future__ import annotations

import ipaddress
from enum import StrEnum
from urllib.parse import urlsplit

from .models import Platform, StrictModel


class LinkKind(StrEnum):
    LIVE_ROOM = "LIVE_ROOM"
    CREATOR = "CREATOR"
    VIDEO = "VIDEO"
    IMAGE_TEXT = "IMAGE_TEXT"
    ARTICLE = "ARTICLE"
    OPUS = "OPUS"
    TEXT_POST = "TEXT_POST"
    SHORT_LINK = "SHORT_LINK"


class SupportedLink(StrictModel):
    platform: Platform
    kind: LinkKind
    platform_id: str | None
    normalized_url: str
    requires_short_resolution: bool = False


class LinkPolicyError(ValueError):
    pass


ALLOWED_HOSTS: dict[Platform, frozenset[str]] = {
    Platform.BILIBILI: frozenset(
        {
            "www.bilibili.com",
            "live.bilibili.com",
            "space.bilibili.com",
            "t.bilibili.com",
            "b23.tv",
        }
    ),
    Platform.DOUYIN: frozenset(
        {
            "www.douyin.com",
            "www.iesdouyin.com",
            "v.douyin.com",
            "live.douyin.com",
        }
    ),
}


def _validate_common(url: str) -> tuple[str, str, list[str]]:
    parsed = urlsplit(url)
    if parsed.scheme != "https":
        raise LinkPolicyError("only HTTPS links are allowed")
    if parsed.username is not None or parsed.password is not None:
        raise LinkPolicyError("userinfo is not allowed")
    if parsed.port not in {None, 443}:
        raise LinkPolicyError("non-default ports are not allowed")
    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        raise LinkPolicyError("link has no host")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if (
            address.is_private
            or address.is_loopback
            or address.is_link_local
            or address.is_reserved
            or address.is_multicast
        ):
            raise LinkPolicyError("IP literal links are not allowed")
    parts = [part for part in parsed.path.split("/") if part]
    return host, parsed.path, parts


def parse_platform_link(platform: Platform, url: str) -> SupportedLink:
    host, path, parts = _validate_common(url)
    if host not in ALLOWED_HOSTS[platform]:
        raise LinkPolicyError(f"host is not allowed for {platform.value}")
    normalized = f"https://{host}{path.rstrip('/')}"
    if platform == Platform.BILIBILI:
        if host == "b23.tv":
            if not parts:
                raise LinkPolicyError("short link has no target token")
            return SupportedLink(
                platform=platform,
                kind=LinkKind.SHORT_LINK,
                platform_id=parts[0],
                normalized_url=normalized,
                requires_short_resolution=True,
            )
        if host == "live.bilibili.com" and parts:
            return SupportedLink(
                platform=platform,
                kind=LinkKind.LIVE_ROOM,
                platform_id=parts[0],
                normalized_url=normalized,
            )
        if host == "space.bilibili.com" and parts:
            return SupportedLink(
                platform=platform,
                kind=LinkKind.CREATOR,
                platform_id=parts[0],
                normalized_url=normalized,
            )
        if host == "t.bilibili.com" and parts:
            return SupportedLink(
                platform=platform,
                kind=LinkKind.TEXT_POST,
                platform_id=parts[0],
                normalized_url=normalized,
            )
        if len(parts) >= 2 and parts[0] in {"video", "read"}:
            kind = LinkKind.VIDEO if parts[0] == "video" else LinkKind.ARTICLE
            return SupportedLink(
                platform=platform,
                kind=kind,
                platform_id=parts[1],
                normalized_url=normalized,
            )
        if len(parts) >= 2 and parts[0] == "opus":
            return SupportedLink(
                platform=platform,
                kind=LinkKind.OPUS,
                platform_id=parts[1],
                normalized_url=normalized,
            )
    else:
        if host == "v.douyin.com":
            if not parts:
                raise LinkPolicyError("short link has no target token")
            return SupportedLink(
                platform=platform,
                kind=LinkKind.SHORT_LINK,
                platform_id=parts[0],
                normalized_url=normalized,
                requires_short_resolution=True,
            )
        if host == "live.douyin.com" and parts:
            if len(parts) != 1 or not parts[0].isdigit():
                raise LinkPolicyError("Douyin live room path must be one numeric web_rid")
            return SupportedLink(
                platform=platform,
                kind=LinkKind.LIVE_ROOM,
                platform_id=parts[0],
                normalized_url=normalized,
            )
        if len(parts) >= 2:
            kind_map = {
                "video": LinkKind.VIDEO,
                "note": LinkKind.IMAGE_TEXT,
                "article": LinkKind.ARTICLE,
                "user": LinkKind.CREATOR,
            }
            if parts[0] in kind_map:
                return SupportedLink(
                    platform=platform,
                    kind=kind_map[parts[0]],
                    platform_id=parts[1],
                    normalized_url=normalized,
                )
    raise LinkPolicyError(f"unsupported {platform.value} link path")
