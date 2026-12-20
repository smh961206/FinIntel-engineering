"""双平台换域回归。模拟 TLS 对端，不连接平台。"""

import asyncio
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import pytest

from finintel.auth.browser import controlled
from finintel.auth.douyin_session import _room_asset
from finintel.auth.gateway import Request, fetch, permitted
from finintel.auth.hls_media import fetch_hls, hls_reference
from finintel.auth.platform_credentials import Platform
from finintel.auth.profile_links import profile_id, profile_target
from finintel.auth.scan_network import valid_host


def connection(response: bytes) -> tuple[AsyncMock, Mock]:
    reader = AsyncMock()
    reader.read.side_effect = [response, b""]
    writer = Mock(spec=asyncio.StreamWriter)
    writer.get_extra_info.return_value = ("1.1.1.1", 443)
    return reader, writer


def redirect(target: str) -> bytes:
    return (
        b"HTTP/1.1 302 Found\r\nLocation: " + target.encode() + b"\r\nSet-Cookie: private=x\r\n\r\n"
    )


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_avatar_rotates_without_credentials(platform: Platform) -> None:
    req = Request(
        platform=platform,
        url="https://new_edge.assets.example/picture?ref=1",
        resource="avatar",
        headers={"cookie": "private", "authorization": "private"},
    )
    first = connection(redirect("https://other.example:443/picture.webp"))
    second = connection(
        b"HTTP/1.1 200 OK\r\nContent-Type: image/webp\r\n"
        b"Set-Cookie: private=1\r\nContent-Length: 3\r\n\r\nabc"
    )
    resolve = AsyncMock(return_value=("1.1.1.1",))
    with patch("asyncio.open_connection", side_effect=[first, second]) as dial:
        assert asyncio.run(fetch(req, resolve)) == ({"content-type": "image/webp"}, b"abc")
        assert [c.kwargs["server_hostname"] for c in dial.call_args_list] == [
            "new_edge.assets.example",
            "other.example",
        ]
    for _, writer in (first, second):
        assert b"private" not in writer.write.call_args.args[0]
        writer.close.assert_called_once()
    assert resolve.await_count == 2


def test_asset_redirect_rechecks_dns_before_connect() -> None:
    req = Request(platform="bilibili", url="https://static.example/v.js", resource="asset")
    resolve = AsyncMock(side_effect=[("1.1.1.1",), ("1.1.1.1", "127.0.0.1")])
    with patch(
        "asyncio.open_connection", return_value=connection(redirect("https://new.example/v.js"))
    ) as dial:
        with pytest.raises(OSError, match="地址不可用"):
            asyncio.run(fetch(req, resolve))
        assert dial.call_count == 1


@pytest.mark.parametrize("kind", ["script", "stylesheet", "font", "image"])
def test_authorized_document_assets_are_anonymous(kind: str) -> None:
    route = Mock()
    route.request.method = "GET"
    route.request.url = "https://rotated.example/new/resource"
    route.request.resource_type = kind
    route.request.frame.url = "https://passport.bilibili.com/login"
    route.fulfill = AsyncMock()
    route.abort = AsyncMock()
    with patch(
        "finintel.auth.browser.exchange", new=AsyncMock(return_value=({}, b"fixture"))
    ) as send:
        asyncio.run(controlled(route, "bilibili", Path("fixture"), None))
        request = send.call_args.args[0]
        assert request.resource == "asset"
        assert not request.headers
        route.fulfill.assert_awaited_once()
        route.request.frame.url = "https://other.example/"
        asyncio.run(controlled(route, "bilibili", Path("fixture"), None))
        route.abort.assert_awaited_once()
        send.assert_awaited_once()


def test_discovery_resources_are_not_credential_destinations() -> None:
    url = "https://new_edge.example/module.js"
    assert _room_asset(url, "fetch")
    assert valid_host(b"new_edge.example")
    assert not valid_host(b"node.internal.")
    assert not _room_asset("https://new.example/video.flv", "fetch")
    assert not permitted("douyin", url)
    assert not permitted("bilibili", url)
    assert not permitted(
        "bilibili", "https://live.douyin.com/webcast/distribution/check_user_live_status/"
    )


@pytest.mark.parametrize(
    ("platform", "short", "target", "uid"),
    [
        (
            "douyin",
            "https://v.douyin.com/abc/",
            "https://www.douyin.com/user/ab_1?share=fixture",
            "ab_1",
        ),
        ("bilibili", "https://b23.tv/abc", "https://m.bilibili.com/space/123/?from=fixture", "123"),
    ],
)
def test_share_only_extracts_same_platform_profile(
    platform: Platform, short: str, target: str, uid: str
) -> None:
    assert profile_target(platform, short) is None
    req = Request(platform=platform, url=short, resource="share")
    resolver = AsyncMock(return_value=("1.1.1.1",))
    with patch("asyncio.open_connection", return_value=connection(redirect(target))) as dial:
        _, body = asyncio.run(fetch(req, resolver))
        assert b"fixture" not in body
        assert profile_id(platform, body.decode()) == uid
        dial.assert_called_once()
    for bad in (
        "https://foreign.example/user/123",
        "https://live.douyin.com/123",
        "https://space.bilibili.com/123"
        if platform == "douyin"
        else "https://www.douyin.com/user/foo",
    ):
        with patch("asyncio.open_connection", return_value=connection(redirect(bad))) as dial:
            with pytest.raises(ValueError, match="博主主页"):
                asyncio.run(fetch(req, resolver))
            dial.assert_called_once()


@pytest.mark.parametrize("platform", ["bilibili", "douyin"])
def test_hls_rotating_nodes_and_redirects(platform: Platform) -> None:
    base = "https://edge.example/live/main.m3u8"
    segment = "https://brand_new.example/live/chunk.ts"
    assert hls_reference(base, segment, platform) == segment
    dest = "https://redirect.example/live/chunk.ts"
    with patch(
        "finintel.auth.hls_media._fetch_once",
        new=AsyncMock(side_effect=[(302, b"", dest), (200, b"sample", None)]),
    ):
        assert asyncio.run(fetch_hls(segment, AsyncMock(), "12", platform)) == (
            200,
            dest,
            b"sample",
        )
    for invalid in (
        "http://edge.example/chunk.ts",
        "https://127.0.0.1/chunk.ts",
        "https://id@other.example/a.ts",
    ):
        with pytest.raises(ValueError, match=r"HLS|IP_LITERAL|USERINFO"):
            hls_reference(base, invalid, platform)
