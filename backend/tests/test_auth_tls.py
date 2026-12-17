"""用 Unix socketpair 做真实 TLS 握手，不执行 DNS 或 TCP 连接。"""

import asyncio
import socket
import ssl
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import AsyncMock, patch

import pytest

from finintel.auth.egress import pinned_tls
from m101_certificate import server_context


@pytest.mark.parametrize(
    ("name", "trusted"),
    [("api.bilibili.com", True), ("wrong.invalid", True), ("api.bilibili.com", False)],
)
def test_tls_handshake(tmp_path: Path, name: str, trusted: bool) -> None:
    server, pem = server_context(tmp_path, name)
    names: list[str | None] = []
    server.set_servername_callback(lambda sock, host, ctx: names.append(host))
    original = asyncio.open_connection

    async def run() -> None:
        loop = asyncio.get_running_loop()
        client, remote = socket.socketpair()
        with client, remote, ExitStack() as patches:
            accepting = asyncio.create_task(
                loop.connect_accepted_socket(
                    asyncio.Protocol, remote, ssl=server, ssl_handshake_timeout=3
                )
            )

            async def local(
                host: str, port: int, *, ssl: ssl.SSLContext, flags: int, server_hostname: str
            ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
                assert (host, port) == ("1.1.1.1", 443)
                if trusted:
                    ssl.load_verify_locations(cadata=pem)
                reader, writer = await original(
                    sock=client, ssl=ssl, server_hostname=server_hostname
                )
                actual = writer.get_extra_info

                def info(key: str, default: object = None) -> object:
                    return (host, port) if key == "peername" else actual(key, default)

                # Unix 套接字不提供 IP 对端，单独替换地址字段。
                patches.enter_context(patch.object(writer, "get_extra_info", side_effect=info))
                return reader, writer

            try:
                with patch("asyncio.open_connection", new=local):
                    async with pinned_tls(
                        "bilibili",
                        "https://api.bilibili.com/",
                        AsyncMock(return_value=("1.1.1.1",)),
                    ) as (_, writer):
                        assert writer.get_extra_info("ssl_object").version()
            finally:
                result = await asyncio.gather(accepting, return_exceptions=True)
                if isinstance(result[0], tuple):
                    result[0][0].close()

    if trusted and name == "api.bilibili.com":
        asyncio.run(run())
    else:
        with pytest.raises(ssl.SSLCertVerificationError):
            asyncio.run(run())
    assert names == ["api.bilibili.com"]
