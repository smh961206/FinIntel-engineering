"""B 站媒体来源链，仅使用假接口和内存 HTTP 响应。"""

import asyncio
from collections.abc import AsyncIterator
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import pytest

from finintel.auth.bili_media import relay
from finintel.auth.platform_sessions import SessionBlocked
from finintel.auth.poll_errors import Limited
from finintel.recording.bili_sources import bili_routes, preferred_routes, route_host_key
from finintel.recording.preflight import PreflightBlocked
from finintel.recording.supervisor import MediaPermissionDenied


async def first(urls: AsyncIterator[tuple[str, str]]) -> tuple[str, str]:
    return await anext(urls)


def test_failed_host_is_deprioritized_without_removing_fallback() -> None:
    primary = "https://a.edge.example/live/test.flv?fixture=1"
    other = "https://b.edge.example/live/test.flv?fixture=2"
    host = route_host_key(primary)
    assert preferred_routes([other, primary], host) == [primary, other]
    assert preferred_routes([primary, other], host, {host}) == [other, primary]
    assert preferred_routes([primary], host, {host}) == [primary]


def primary(**changes: object) -> dict[str, Any]:
    codec = {
        "codec_name": "avc",
        "drm": False,
        "current_qn": 150,
        "base_url": "/live.flv",
        "url_info": [
            {"host": "https://old.example", "extra": "?expires=1000000000"},
            {"host": "https://edge.example", "extra": "?a=1"},
            {"host": "https://edge.example", "extra": "?a=1"},
        ],
        **changes,
    }
    stream = {"protocol_name": "http_stream", "format": [{"format_name": "flv", "codec": [codec]}]}
    return {
        "code": 0,
        "data": {
            "room_id": 123,
            "uid": 456,
            "live_status": 1,
            "is_hidden": False,
            "is_locked": False,
            "encrypted": False,
            "playurl_info": {"playurl": {"stream": [stream]}},
        },
    }


def test_backup_lazy_and_deduplicated() -> None:
    async def check() -> None:
        backup = AsyncMock(
            return_value={
                "code": 0,
                "data": {
                    "durl": [
                        {"url": "https://edge.example/live.flv?a=1"},
                        {"url": "http://spare.example/live.flv?a=1"},
                        {"url": "https://127.0.0.1/live.flv?a=1"},
                        {"url": "https://spare.example/live.flv?expires=1000000000"},
                        {"url": "https://spare.example/live.flv?a=2"},
                    ]
                },
            }
        )
        urls = bili_routes(primary(), "456", "123", automatic=True, backup=backup)
        assert await anext(urls) == ("PLAY_INFO", "https://edge.example/live.flv?a=1")
        backup.assert_not_awaited()
        assert [item async for item in urls] == [("PLAY_URL", "https://spare.example/live.flv?a=2")]
        backup.assert_awaited_once()

    asyncio.run(check())


def test_bili_prefers_recent_verified_play_url_with_primary_fallback() -> None:
    from finintel.recording.bili_sources import route_host_key

    async def check() -> None:
        remembered = "https://spare.example/live.flv?a=new-signature"
        backup = AsyncMock(
            return_value={
                "code": 0,
                "data": {
                    "durl": [
                        {"url": remembered},
                        {"url": "https://d1--cn-gotcha.example/live.flv?a=2"},
                    ]
                },
            }
        )
        routes = bili_routes(
            primary(),
            "456",
            "123",
            automatic=True,
            backup=backup,
            prefer_backup=True,
            preferred_host=route_host_key(remembered),
        )
        assert await anext(routes) == ("PLAY_URL", remembered)
        assert await anext(routes) == ("PLAY_URL", "https://d1--cn-gotcha.example/live.flv?a=2")
        assert await anext(routes) == ("PLAY_INFO", "https://edge.example/live.flv?a=1")
        backup.assert_awaited_once()
        from finintel.auth.poll_errors import PollTemporary

        backup.side_effect = PollTemporary("SERVER_ERROR")
        routes = bili_routes(
            primary(), "456", "123", automatic=True, backup=backup, prefer_backup=True
        )
        assert await anext(routes) == ("PLAY_INFO", "https://edge.example/live.flv?a=1")
        backup.side_effect = Limited()
        routes = bili_routes(
            primary(), "456", "123", automatic=True, backup=backup, prefer_backup=True
        )
        with pytest.raises(Limited):
            await anext(routes)

    asyncio.run(check())


def test_bili_prioritizes_backup_flv_before_hls() -> None:
    async def check() -> None:
        payload = primary()
        streams = payload["data"]["playurl_info"]["playurl"]["stream"]
        streams.append(
            {
                "protocol_name": "http_hls",
                "format": [
                    {
                        "format_name": "ts",
                        "codec": [
                            {
                                **streams[0]["format"][0]["codec"][0],
                                "base_url": "/index.m3u8",
                                "url_info": [{"host": "https://edge.example", "extra": "?a=1"}],
                            }
                        ],
                    }
                ],
            }
        )
        backup = AsyncMock(
            return_value={
                "code": 0,
                "data": {"durl": [{"url": "https://spare.example/live.flv?a=2"}]},
            }
        )
        routes = bili_routes(payload, "456", "123", automatic=True, backup=backup)
        assert await anext(routes) == ("PLAY_INFO", "https://edge.example/live.flv?a=1")
        backup.assert_not_awaited()
        assert await anext(routes) == ("PLAY_URL", "https://spare.example/live.flv?a=2")
        assert await anext(routes) == ("PLAY_INFO", "https://edge.example/index.m3u8?a=1")

    asyncio.run(check())


@pytest.mark.parametrize("change", [{"drm": True}, {"drm": None}, {"codec_name": "hevc"}])
def test_backup_cannot_authorize(change: dict[str, object]) -> None:
    backup = AsyncMock()
    urls = bili_routes(primary(**change), "456", "123", automatic=True, backup=backup)
    with pytest.raises(PreflightBlocked):
        asyncio.run(first(urls))
    backup.assert_not_awaited()


@pytest.mark.parametrize(
    ("code", "fields", "expected"),
    [
        (0, {"uid": 1234}, PreflightBlocked),
        (0, {"room_id": 124}, PreflightBlocked),
        (0, {"encrypted": True}, MediaPermissionDenied),
        (0, {"drm": True}, MediaPermissionDenied),
        (0, {"is_paid": True}, MediaPermissionDenied),
        (0, {"live_status": 0}, PreflightBlocked),
        (-101, {}, SessionBlocked),
        (-412, {}, Limited),
        (-403, {}, MediaPermissionDenied),
    ],
)
def test_backup_guard(code: int, fields: dict[str, object], expected: type[Exception]) -> None:
    backup = AsyncMock(
        return_value={
            "code": code,
            "data": {
                "durl": [{"url": "https://spare.example/live.flv?a=2"}],
                **fields,
            },
        }
    )
    urls = bili_routes(primary(url_info=[]), "456", "123", automatic=True, backup=backup)
    with pytest.raises(expected):
        asyncio.run(first(urls))
    backup.assert_awaited_once()


@pytest.mark.parametrize(
    ("status", "result"),
    [
        (404, b"404\n"),
        (410, b"404\n"),
        (502, b"503\n"),
        (503, b"503\n"),
        (504, b"503\n"),
        (401, b"403\n"),
        (403, b"403\n"),
        (412, b"429\n"),
        (429, b"429\n"),
        (400, b""),
    ],
)
def test_egress_status(status: int, result: bytes, caplog: pytest.LogCaptureFixture) -> None:
    async def check() -> None:
        reader = asyncio.StreamReader()
        reader.feed_data(f"HTTP/1.1 {status} Reply\r\nContent-Length: 3\r\n\r\nbad".encode())
        reader.feed_eof()
        peer = Mock(spec=asyncio.StreamWriter)
        peer.get_extra_info.return_value = ("8.8.8.8", 443)
        client = Mock(spec=asyncio.StreamWriter)
        with (
            patch("finintel.auth.bili_media._tcp_connection", return_value=Mock()),
            patch("asyncio.open_connection", return_value=(reader, peer)),
        ):
            await relay(
                "https://edge.example/live.flv?sign=private_fixture",
                AsyncMock(return_value=("8.8.8.8",)),
                client,
                room="123",
                continuous=True,
                trusted_cdn=True,
            )
        assert b"".join(c.args[0] for c in client.write.call_args_list) == result
        assert "private_fixture" not in caplog.text
        peer.close.assert_called_once()

    asyncio.run(check())


def test_trial_accepts_new_play_info_cdn_without_enabling_backup() -> None:
    backup = AsyncMock()
    urls = bili_routes(primary(), "456", "123", automatic=False, backup=backup)
    assert asyncio.run(first(urls)) == ("PLAY_INFO", "https://edge.example/live.flv?a=1")
    backup.assert_not_awaited()


def test_play_requests_use_original_quality() -> None:
    from pathlib import Path
    from urllib.parse import parse_qs, urlsplit

    pytest.importorskip("playwright.async_api")
    from finintel.auth.browser import BrowserAdapter

    async def check() -> None:
        adapter = BrowserAdapter(Mock(), resolve=None, intercept=Path("fixture.sock"))
        with patch.object(adapter, "_play_api", new_callable=AsyncMock) as read:
            await adapter.play_status("123", b"fixture")
            await adapter.play_backup("123", b"fixture")
            assert read.await_count == 2
            for call in read.await_args_list:
                assert parse_qs(urlsplit(call.args[2]).query)["qn"] == ["10000"]

    asyncio.run(check())


def test_bili_quality_precedes_remembered_host_and_lower_backup() -> None:
    async def check() -> None:
        payload = primary()
        codecs = payload["data"]["playurl_info"]["playurl"]["stream"][0]["format"][0]["codec"]
        high = "https://high.example/live.flv?a=2"
        low = "https://edge.example/live.flv?a=1"
        codecs.append(
            {
                **codecs[0],
                "current_qn": 10000,
                "url_info": [{"host": "https://high.example", "extra": "?a=2"}],
            }
        )
        spare = "https://spare.example/live.flv?a=3"
        backup = AsyncMock(
            return_value={"code": 0, "data": {"current_quality": 400, "durl": [{"url": spare}]}}
        )
        routes = bili_routes(
            payload,
            "456",
            "123",
            automatic=True,
            backup=backup,
            prefer_backup=True,
            preferred_host=route_host_key(low),
        )
        assert [url async for _, url in routes] == [high, spare, low]
        routes = bili_routes(
            payload,
            "456",
            "123",
            automatic=True,
            backup=None,
            discouraged_hosts={route_host_key(high)},
        )
        assert [url async for _, url in routes] == [low, high]

    asyncio.run(check())
