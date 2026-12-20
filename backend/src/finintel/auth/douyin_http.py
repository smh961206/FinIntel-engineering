"""固定官方抖音读请求的 HTTP/2 传输，保留私有出口的 DNS/TLS 门禁。"""

import logging
import ssl
from collections.abc import Iterable
from ipaddress import ip_address
from urllib.parse import urlsplit

import httpcore

from finintel.auth.egress import Pin, Resolver, pin

_protocol_versions: dict[str, bytes] = {}
_endpoint_names = {
    "/webcast/room/web/enter/": "enter",
    "/webcast/distribution/check_user_live_status/": "status",
    "/webcast/room/reflow/info/": "reflow",
}


class PinnedHTTPBackend(httpcore.AnyIOBackend):
    def __init__(self, target: Pin) -> None:
        self.target = target

    async def connect_tcp(
        self,
        host: str,
        port: int,
        timeout: float | None = None,  # noqa: ASYNC109 -- httpcore 后端接口
        local_address: str | None = None,
        socket_options: Iterable[
            tuple[int, int, int] | tuple[int, int, bytes | bytearray] | tuple[int, int, None, int]
        ]
        | None = None,
    ) -> httpcore.AsyncNetworkStream:
        if host != self.target.host or port != 443 or local_address is not None:
            raise OSError("抖音连接目标与审核地址不符")
        stream = await super().connect_tcp(
            self.target.address, port, timeout=timeout, socket_options=socket_options
        )
        try:
            peer = stream.get_extra_info("server_addr")
            if not peer or peer[1] != 443 or ip_address(peer[0]) != ip_address(self.target.address):
                raise OSError("抖音连接对端地址不符")
        except (OSError, ValueError, TypeError, IndexError):
            await stream.aclose()
            raise
        return stream


async def read_signed(
    url: str, headers: dict[str, str], resolver: Resolver, limit: int
) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    target = await pin("douyin", url, resolver)
    pool = httpcore.AsyncConnectionPool(
        ssl_context=ssl.create_default_context(),
        http1=True,
        http2=True,
        max_connections=1,
        max_keepalive_connections=0,
        retries=0,
        network_backend=PinnedHTTPBackend(target),
    )
    try:
        async with (
            pool,
            pool.stream(
                "GET",
                url,
                headers=list(headers.items()),
                extensions={"timeout": {"connect": 5.0, "read": 15.0, "write": 5.0, "pool": 5.0}},
            ) as response,
        ):
            endpoint = _endpoint_names.get(urlsplit(url).path)
            version = response.extensions.get("http_version")
            if (
                endpoint
                and version in (b"HTTP/2", b"HTTP/1.1")
                and _protocol_versions.get(endpoint) != version
            ):
                _protocol_versions[endpoint] = version
                logging.getLogger(__name__).warning(
                    "抖音直连传输 endpoint=%s protocol=%s", endpoint, version.decode("ascii")
                )
            if sum(len(key) + len(value) for key, value in response.headers) > 32768:
                raise OSError("抖音响应头过大")
            body = bytearray()
            async for data in response.aiter_stream():
                if len(body) + len(data) > limit:
                    raise OSError("抖音响应过大")
                body.extend(data)
            return response.status, response.headers, bytes(body)
    except (httpcore.NetworkError, httpcore.ProtocolError, httpcore.TimeoutException) as exc:
        raise OSError("抖音直连传输失败") from exc
