"""用真实 HTTP/2 帧验证固定官方请求的传输，不访问平台。"""

import asyncio
import ssl
from typing import Any
from unittest.mock import AsyncMock, Mock, patch

import httpcore
import pytest
from h2.config import H2Configuration
from h2.connection import H2Connection
from h2.events import RequestReceived

from finintel.auth.douyin_http import read_signed


class H2Peer(httpcore.AsyncNetworkStream):
    def __init__(self, address: str = "1.1.1.1") -> None:
        self.address = address
        self.connection = H2Connection(H2Configuration(client_side=False, header_encoding="utf-8"))
        self.connection.initiate_connection()
        self.pending = bytearray(self.connection.data_to_send())
        self.request: dict[str, str] = {}
        self.closed = False
        self.tls = False

    async def start_tls(
        self,
        ssl_context: ssl.SSLContext,
        server_hostname: str | None = None,
        timeout: float | None = None,  # noqa: ASYNC109
    ) -> "H2Peer":
        assert server_hostname == "live.douyin.com"
        assert ssl_context.verify_mode == ssl.CERT_REQUIRED
        assert ssl_context.check_hostname
        self.tls = True
        return self

    async def read(self, max_bytes: int, timeout: float | None = None) -> bytes:  # noqa: ASYNC109
        assert self.pending
        data = bytes(self.pending[:max_bytes])
        del self.pending[:max_bytes]
        return data

    async def write(self, buffer: bytes, timeout: float | None = None) -> None:  # noqa: ASYNC109
        assert self.tls
        for event in self.connection.receive_data(buffer):
            if isinstance(event, RequestReceived):
                self.request = {str(name): str(value) for name, value in event.headers}
                self.connection.send_headers(
                    event.stream_id, [(":status", "200"), ("content-type", "application/json")]
                )
                self.connection.send_data(event.stream_id, b"{}", end_stream=True)
        self.pending.extend(self.connection.data_to_send())

    async def aclose(self) -> None:
        self.closed = True

    def get_extra_info(self, info: str) -> Any:
        if info == "server_addr":
            return (self.address, 443)
        if info == "ssl_object" and self.tls:
            return Mock(selected_alpn_protocol=Mock(return_value="h2"))
        return None


def test_signed_read_negotiates_http2_and_keeps_original_host_on_numeric_connection() -> None:
    async def exercise() -> None:
        peer = H2Peer()
        url = "https://live.douyin.com/webcast/room/web/enter/?msToken=&a_bogus=fixture"
        with patch.object(
            httpcore.AnyIOBackend, "connect_tcp", new=AsyncMock(return_value=peer)
        ) as connect:
            result = await read_signed(
                url,
                {"user-agent": "fixture", "accept-encoding": "identity"},
                AsyncMock(return_value=("1.1.1.1",)),
                1024,
            )
        assert result == (200, [(b"content-type", b"application/json")], b"{}")
        assert connect.await_args is not None
        assert connect.await_args.args == ("1.1.1.1", 443)
        assert peer.request[":authority"] == "live.douyin.com"
        assert peer.request[":path"] == "/webcast/room/web/enter/?msToken=&a_bogus=fixture"
        assert peer.request[":scheme"] == "https"
        assert peer.closed

    asyncio.run(exercise())


def test_signed_read_refuses_unpinned_peer() -> None:
    async def exercise() -> None:
        peer = H2Peer("8.8.8.8")
        with (
            patch.object(httpcore.AnyIOBackend, "connect_tcp", new=AsyncMock(return_value=peer)),
            pytest.raises(OSError, match="对端地址不符"),
        ):
            await read_signed(
                "https://live.douyin.com/webcast/room/web/enter/",
                {},
                AsyncMock(return_value=("1.1.1.1",)),
                1024,
            )
        assert not peer.tls
        assert peer.closed

    asyncio.run(exercise())
