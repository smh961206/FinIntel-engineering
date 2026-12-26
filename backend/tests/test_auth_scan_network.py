"""双平台浏览器的连接边界，不使用外部网络。"""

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


def test_stalled_first_address_leaves_time_for_another_checked_address() -> None:
    async def exercise() -> None:
        cancelled = asyncio.Event()
        writer = Mock()
        writer.get_extra_info.return_value = ("8.8.8.8", 443)

        async def connect(address: str, port: int, *, flags: int) -> tuple[Mock, Mock]:
            assert port == 443
            assert flags == socket.AI_NUMERICHOST
            if address == "1.1.1.1":
                try:
                    await asyncio.Event().wait()
                finally:
                    cancelled.set()
            assert cancelled.is_set()
            assert address == "8.8.8.8"
            return Mock(), writer

        resolver = AsyncMock(return_value=("1.1.1.1", "1.1.1.1", "8.8.8.8"))
        with (
            patch("finintel.auth.scan_network._CONNECT_SLICE", 0.02),
            patch("asyncio.open_connection", side_effect=connect) as dial,
        ):
            _, result = await connect_public("fixture.invalid", resolver)
            assert result is writer
            assert dial.await_count == 2
            resolver.assert_awaited_once_with("fixture.invalid")
            writer.close.assert_not_called()

    asyncio.run(asyncio.wait_for(exercise(), 1))


def test_scan_never_switches_address_after_cancellation_or_peer_mismatch() -> None:
    resolver = AsyncMock(return_value=("1.1.1.1", "8.8.8.8"))
    writer = Mock()
    writer.get_extra_info.return_value = ("8.8.8.8", 443)
    with patch("asyncio.open_connection", return_value=(Mock(), writer)) as dial:
        with pytest.raises(OSError, match="目标地址"):
            asyncio.run(connect_public("fixture.invalid", resolver))
        dial.assert_awaited_once()
        writer.close.assert_called_once()
    with patch("asyncio.open_connection", side_effect=asyncio.CancelledError) as dial:
        with pytest.raises(asyncio.CancelledError):
            asyncio.run(connect_public("fixture.invalid", resolver))
        dial.assert_awaited_once()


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
