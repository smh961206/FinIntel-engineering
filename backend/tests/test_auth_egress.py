"""不解析真实域名，不创建外部连接。"""

import asyncio
import socket
import ssl
from unittest.mock import AsyncMock, Mock, patch

import pytest

from finintel.auth.egress import pin, pinned_tls

URL = "https://api.bilibili.com/x/web-interface/nav"


@pytest.mark.parametrize(
    "url",
    [
        "https://www.douyin.com/",
        "https://b23.tv/abc",
        "http://api.bilibili.com/",
        "https://api.bilibili.com:444/",
        "https://api.bilibili.com.evil.invalid/",
        "https://user@api.bilibili.com/",
        "https://api.bilibili.com\\@other.invalid/",
        "https://api.bilibi\nli.com/",
        "https://[bad/",
    ],
)
def test_bad_origin_never_resolves(url: str) -> None:
    resolve = AsyncMock()
    with pytest.raises(OSError, match="来源"):
        asyncio.run(pin("bilibili", url, resolve))
    resolve.assert_not_called()


@pytest.mark.parametrize(
    "bad",
    [
        "127.0.0.1",
        "10.0.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",
        "224.0.0.1",
        "not-an-ip",
        "::1",
        "fe80::1",
        "fc00::1",
        "ff02::1",
        "::ffff:127.0.0.1",
        "2002:7f00:1::",
        "64:ff9b::7f00:1",
        "2606:4700:4700::1111%en0",
    ],
)
def test_mixed_answers_deny_entire_request(bad: str) -> None:
    with pytest.raises(OSError, match="地址不可用"):
        asyncio.run(pin("bilibili", URL, AsyncMock(return_value=("1.1.1.1", bad))))


def test_no_stale_pin_or_fallback() -> None:
    async def run() -> None:
        resolve = AsyncMock(side_effect=[("1.1.1.1",), ("::1",), (), TimeoutError("secret")])
        assert (await pin("bilibili", URL, resolve)).address == "1.1.1.1"
        for _ in range(3):
            with pytest.raises(OSError, match=r"^平台地址不可用$"):
                async with pinned_tls("bilibili", URL, resolve):
                    pytest.fail("不应交付连接")

    with patch("asyncio.open_connection") as connect:
        asyncio.run(run())
        connect.assert_not_called()


@pytest.mark.parametrize("peer", [("1.1.1.1", 443), ("8.8.8.8", 443), ("1.1.1.1", 80), None])
def test_tls_pin_before_use(peer: tuple[str, int] | None) -> None:
    writer = Mock(spec=asyncio.StreamWriter)
    writer.get_extra_info.return_value = peer
    resolve = AsyncMock(return_value=("1.1.1.1", "8.8.8.8"))
    delivered: list[asyncio.StreamWriter] = []

    async def run() -> None:
        async with pinned_tls("bilibili", URL, resolve) as (_, stream):
            delivered.append(stream)

    with patch("asyncio.open_connection", return_value=(object(), writer)) as connect:
        if peer == ("1.1.1.1", 443):
            asyncio.run(run())
            assert delivered == [writer]
        else:
            with pytest.raises(OSError, match="连接地址不符"):
                asyncio.run(run())
            assert not delivered
        resolve.assert_awaited_once_with("api.bilibili.com")
        connect.assert_awaited_once()
        assert connect.call_args.args == ("1.1.1.1", 443)
        options = connect.call_args.kwargs
        assert options["flags"] == socket.AI_NUMERICHOST
        assert options["server_hostname"] == "api.bilibili.com"
        assert options["ssl"].check_hostname
        assert options["ssl"].verify_mode == ssl.CERT_REQUIRED
        writer.close.assert_called_once()
        writer.wait_closed.assert_awaited_once()
