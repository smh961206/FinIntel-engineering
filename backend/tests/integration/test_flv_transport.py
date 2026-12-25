"""同一合成 FLV 分别经 FFmpeg HTTP 直读及 FinIntel 受控媒体出口读取。"""

import asyncio
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import AsyncMock, patch
from uuid import uuid4

import pytest
from test_bili_start import _flv

from finintel.auth.bili_media import MEDIA_OK, serve_media
from finintel.auth.platform_credentials import Platform

pytestmark = pytest.mark.integration


def _stream_hashes(address: str, data: bytes | None = None) -> bytes:
    options = ["-rw_timeout", "15000000"] if data is None else []
    result = subprocess.run(
        [
            "ffmpeg",
            "-nostdin",
            "-v",
            "error",
            *options,
            "-i",
            address,
            "-map",
            "0:v:0",
            "-map",
            "0:a:0",
            "-c",
            "copy",
            "-f",
            "streamhash",
            "-hash",
            "sha256",
            "pipe:1",
        ],
        input=data,
        capture_output=True,
        check=True,
        timeout=20,
    )
    streams = [row for row in result.stdout.splitlines() if not row.startswith(b"#")]
    assert len(streams) == 2
    return b"\n".join(streams)


@pytest.mark.parametrize("platform", ["douyin", "bilibili"])
def test_ffmpeg_direct_and_guarded_flv_preserve_both_tracks(platform: Platform) -> None:
    media = _flv(4)

    async def compare() -> None:
        async def origin(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
            try:
                await reader.readuntil(b"\r\n\r\n")
                writer.write(
                    b"HTTP/1.1 200 OK\r\nContent-Type: video/x-flv\r\n"
                    + f"Content-Length: {len(media)}\r\nConnection: close\r\n\r\n".encode()
                    + media
                )
                await writer.drain()
            finally:
                writer.close()

        async with await asyncio.start_server(origin, "127.0.0.1", 0) as server:
            port = server.sockets[0].getsockname()[1]
            direct = await asyncio.to_thread(
                _stream_hashes, f"http://127.0.0.1:{port}/live.flv?fixture=1"
            )

            async def fixture_connection(
                *_args: object,
            ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
                return await asyncio.open_connection("127.0.0.1", port)

            # 只替换底层连接，保留完整 HTTP 请求、FLV 读取和私有出口协议。
            resolver = AsyncMock(return_value=["8.8.8.8"])
            path = tmp_path / "relay.sock"
            with patch("finintel.auth.bili_media._connect_address", side_effect=fixture_connection):
                async with await serve_media(
                    path, resolver, None, platform=platform, continuous=True
                ):
                    reader, writer = await asyncio.open_unix_connection(path)
                    try:
                        writer.write(
                            f"{uuid4()} 123 https://fixture.example/live.flv?fixture=1\n".encode()
                        )
                        await writer.drain()
                        async with asyncio.timeout(10):
                            assert await reader.readexactly(4) == MEDIA_OK
                            received = await reader.read()
                    finally:
                        writer.close()
                        await writer.wait_closed()
            assert received == media
            assert direct == await asyncio.to_thread(_stream_hashes, "pipe:0", received)
            resolver.assert_awaited_once()

    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        tmp_path = Path(directory)
        asyncio.run(compare())
