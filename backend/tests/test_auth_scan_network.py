"""抖音正式授权的连接边界，不使用外部网络。"""

import asyncio
import socket
from unittest.mock import AsyncMock, Mock, patch

import pytest

from finintel.auth.scan_network import _target, connect_public


@pytest.mark.parametrize(
    "addresses",
    [
        (),
        ("127.0.0.1",),
        ("::1",),
        ("169.254.169.254",),
        ("1.1.1.1", "10.0.0.1"),
        ("::ffff:192.168.1.1",),
    ],
)
def test_scan_rejects_non_public_results(addresses: tuple[str, ...]) -> None:
    with patch("asyncio.open_connection") as dial, pytest.raises(OSError, match="非公网"):
        asyncio.run(connect_public("fixture.invalid", AsyncMock(return_value=addresses)))
    dial.assert_not_called()


def test_scan_connects_to_checked_address_and_checks_peer() -> None:
    writer = Mock()
    writer.get_extra_info.return_value = ("1.1.1.1", 443)
    resolver = AsyncMock(return_value=("1.1.1.1",))
    with patch("asyncio.open_connection", return_value=(Mock(), writer)) as dial:
        asyncio.run(connect_public("fixture.invalid", resolver))
        dial.assert_awaited_once_with("1.1.1.1", 443, flags=socket.AI_NUMERICHOST)
        writer.get_extra_info.return_value = ("127.0.0.1", 443)
        with pytest.raises(OSError, match="目标地址"):
            asyncio.run(connect_public("fixture.invalid", resolver))
        writer.close.assert_called_once()


@pytest.mark.parametrize(
    "authority",
    [b"localhost:443", b"127.0.0.1:443", b"host.invalid:80", b"host.invalid:443/x", b"[::1]:443"],
)
def test_scan_connect_requires_https_and_proxy_auth(authority: bytes) -> None:
    async def read(host: bytes, auth: bytes) -> bytes | None:
        reader = asyncio.StreamReader()
        reader.feed_data(
            b"CONNECT "
            + host
            + b" HTTP/1.1\r\nHost: "
            + host
            + b"\r\nProxy-Authorization: "
            + auth
            + b"\r\n\r\n"
        )
        return await _target(reader, b"Basic fixture")

    with pytest.raises(ValueError, match=r"^$"):
        asyncio.run(read(authority, b"Basic fixture"))
    assert asyncio.run(read(b"fixture.invalid:443", b"Basic wrong")) is None
