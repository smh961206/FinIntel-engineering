"""受控出口只允许固定的只读请求。"""

import asyncio
from unittest.mock import AsyncMock

import h11
import pytest

from finintel.auth.gateway import Request, fetch, permitted, request_bytes


@pytest.mark.parametrize(
    "url",
    [
        "https://space.bilibili.com/123/follow",
        "https://api.bilibili.com/x/web-interface/nav/../write",
        "https://api.bilibili.com/x/web-interface/%6eav",
        "https://api.bilibili.com/x/web-interface/nav#fragment",
        "https://api.bilibili.com/x/web-interface/nav\r\nCookie: bad",
        "https://s1.hdslb.com/index.html",
        "https://www.douyin.com/",
        "https://b23.tv/a",
    ],
)
def test_denied_before_dns(url: str) -> None:
    resolver = AsyncMock()
    with pytest.raises(ValueError, match=r"^$"):
        asyncio.run(fetch(Request(platform="bilibili", url=url), resolver))
    resolver.assert_not_called()


def test_asset_cannot_receive_cookie_or_override_host() -> None:
    req = Request(
        platform="bilibili",
        url="https://s1.hdslb.com/static/login.js",
        headers={
            "cookie": "fixture",
            "authorization": "fixture",
            "host": "wrong.invalid",
            "referer": "https://passport.bilibili.com/login?private=fixture",
            "x-forwarded-for": "fixture",
        },
    )
    raw = request_bytes(req, h11.Connection(h11.CLIENT))
    assert b"fixture" not in raw
    assert b"wrong.invalid" not in raw
    assert b"host: s1.hdslb.com" in raw
    assert b"referer: https://passport.bilibili.com/" in raw


def test_only_identity_and_read_endpoints() -> None:
    assert permitted("bilibili", "https://passport.bilibili.com/x/passport-login/web/qrcode/poll")
    assert permitted("bilibili", "https://space.bilibili.com/91")
    assert permitted("douyin", "https://www.douyin.com/user/test-user")
    assert not permitted("douyin", "https://www.douyin.com/user/test-user/follow")
    assert not permitted("douyin", "https://www.douyin.com/aweme/v1/web/commit/follow/")


def test_avatar_download_has_no_browser_headers() -> None:
    url = "https://i0.hdslb.com/bfs/face/" + "a" * 40 + ".jpg"
    assert not permitted("bilibili", url)
    req = Request(
        platform="bilibili",
        url=url,
        headers={
            "cookie": "test",
            "referer": "https://www.bilibili.com",
            "origin": "https://www.bilibili.com",
            "user-agent": "example",
        },
    )
    raw = request_bytes(req, h11.Connection(h11.CLIENT)).lower()
    assert b"host: i0.hdslb.com" in raw
    assert not any(k in raw for k in (b"cookie:", b"referer:", b"origin:", b"user-agent:"))
    for bad in (
        url + "?a=1",
        url.replace("/face/", "/other/"),
        url.replace("com/", "com.example/"),
        url.replace("https:", "http:"),
        url.replace("i0.hdslb.com", "127.0.0.1"),
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(Request(platform="bilibili", url=bad), h11.Connection(h11.CLIENT))


def test_douyin_challenge_get_only_from_home() -> None:
    url = "https://verify.snssdk.com/captcha/get?test=1"
    headers = {"origin": "https://www.douyin.com", "cookie": "private"}
    req = Request(platform="douyin", url=url, headers=headers)
    raw = request_bytes(req, h11.Connection(h11.CLIENT))
    assert raw.startswith(b"GET /captcha/get?test=1 ")
    assert b"private" not in raw
    assert not permitted("douyin", url)
    for bad in (
        url.replace("get", "verify"),
        url.replace("get", "get/other"),
        url.replace("snssdk.com", "snssdk.com.example"),
        url.replace("https:", "http:"),
        url + "#fragment",
        url.replace("/get", "/%67et"),
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(
                Request(platform="douyin", url=bad, headers=headers), h11.Connection(h11.CLIENT)
            )
    for other in (
        Request(platform="bilibili", url=url, headers=headers),
        Request(platform="douyin", url=url),
        Request(platform="douyin", url=url, headers={"origin": "https://example.invalid"}),
    ):
        with pytest.raises(ValueError, match=r"^$"):
            request_bytes(other, h11.Connection(h11.CLIENT))
