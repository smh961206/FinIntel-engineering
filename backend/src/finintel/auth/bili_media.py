"""ADR-064、065 单场兼容及双平台常态无凭证 FLV 出口。"""

import asyncio
import logging
import random
import re
import socket
import ssl
from collections.abc import Callable, Coroutine, Mapping
from dataclasses import dataclass
from ipaddress import ip_address
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import UUID

import h11

from finintel.auth.egress import Resolver, public
from finintel.auth.platform_credentials import Platform
from finintel.collection.rooms import decimal_id

MEDIA_NOT_FOUND = b"404\n"
MEDIA_LIMITED = b"429\n"
MEDIA_TEMPORARY = b"503\n"
MEDIA_REDIRECT_REJECTED = b"302\n"
MEDIA_OK = b"200\n"
MEDIA_DENIED = b"403\n"
LIMIT = 32 * 1024**2


# 仅用于识别旧版本已经耗尽三次手工复核预算的历史运行；不再限制常态续录。
MAX_RECONNECTS = 3
MAX_REDIRECTS = 3
FIRST_ADDRESS_SECONDS = 2.0
DNS_RETRY_SECONDS = 1.5
DNS_FAST_NEGATIVE_SECONDS = 1.0
DNS_CONFIRM_COOLDOWN_SECONDS = 5.0
MEDIA_FAILURE_DETAILS = frozenset(
    {
        "DNS_TIMEOUT",
        "DNS_FAILED",
        "DNS_TEMPORARY_FAILURE",
        "DNS_NAME_NOT_FOUND",
        "DNS_SYSTEM_ERROR",
        "DNS_EMPTY_RESULT",
        "TCP_REFUSED",
        "TCP_RESET",
        "TCP_TIMEOUT",
        "TCP_FAILED",
        # 兼容升级过程中旧出口的合并错误码。
        "CONNECT_RESET",
        "CONNECT_TIMEOUT",
        "CONNECT_FAILED",
        "TLS_CERTIFICATE",
        "TLS_RESET",
        "TLS_TIMEOUT",
        "TLS_FAILED",
        "HTTP_EOF",
        "HTTP_TIMEOUT",
        "HTTP_RESET",
        "HTTP_PROTOCOL",
        "HTTP_FAILED",
        "HTTP_408",
        "HTTP_500",
        "HTTP_502",
        "HTTP_503",
        "HTTP_504",
        "FIRST_BYTE_EOF",
        "FIRST_BYTE_TIMEOUT",
        "FIRST_BYTE_RESET",
        "HLS_FIRST_BYTE_TIMEOUT",
        "HLS_RESOURCE_TIMEOUT",
        "HLS_PROTOCOL_ERROR",
        "HLS_NETWORK_ERROR",
        "HLS_HTTP_ERROR",
    }
)


class _StartupFailure(ConnectionError):
    """只传递固定错误分类，禁止携带请求地址和上游错误正文。"""


async def read_failure_detail(reader: asyncio.StreamReader) -> str:
    """新出口在 503 后附加一行脱敏诊断；兼容旧出口仅发送状态后关闭。"""
    try:
        async with asyncio.timeout(0.1):
            line = await reader.readline()
        detail = line.removesuffix(b"\n").decode("ascii")
    except (OSError, ValueError):
        return "NETWORK"
    return detail if line.endswith(b"\n") and detail in MEDIA_FAILURE_DETAILS else "NETWORK"


def direct_capture(scope: UUID, env: Mapping[str, str]) -> bool:
    """持续首录需单独指定与试录范围一致的会话，禁止混用旧运行授权。"""
    value = env.get("BILI_CONTINUOUS_SESSION")
    if not value:
        return False
    if env.get("BILI_REVIEWED_RUN") and (
        env.get("BILI_NEXT_AFTER") or UUID(env["BILI_REVIEWED_RUN"]) == scope
    ):
        raise ValueError("持续复核范围冲突")
    if value != str(scope) or any(
        env.get(key) for key in ("BILI_CONTINUE_FROM", "BILI_REJECTED_PREFLIGHT")
    ):
        raise ValueError("单场持续录制范围冲突")
    return True


def _flv_path(path: str, platform: Platform, *, trusted_cdn: bool = False) -> bool:
    strict = re.fullmatch(r"/[a-zA-Z0-9/_-]+[.]flv", path)
    if platform == "bilibili" and strict:
        return True
    if platform == "douyin" and not trusted_cdn:
        return strict is not None
    # 受信 B 站及常态抖音 CDN 跳转仅允许段内点与非保留字符。禁止路径穿越或二次解码。
    if not path.startswith("/") or not path.lower().endswith(".flv"):
        return False
    if platform == "douyin" and not path.endswith(".flv"):
        return False
    return all(
        re.fullmatch(r"[A-Za-z0-9_~-]+(?:[.][A-Za-z0-9_~-]+)*", segment)
        for segment in path[1:-4].split("/")
    )


def _path_reason(path: str) -> str:
    if not path.lower().endswith(".flv"):
        return "PATH_SUFFIX" if ".flv" not in path.lower() else "PATH_FLV_TRAILING"
    if not path.endswith(".flv"):
        return "PATH_SUFFIX_CASE"
    if "%" in path:
        return "PATH_ESCAPE"
    if ".." in path or "/." in path:
        return "PATH_DOT"
    if ":" in path:
        return "PATH_COLON"
    if any(c in path for c in "=+,;@"):
        return "PATH_DELIMITER"
    if not path.startswith("/"):
        return "PATH_RELATIVE"
    stem = path[1:-4]
    if not stem or any(not (c.isascii() and (c.isalnum() or c in "_~./-")) for c in stem):
        return "PATH_CHARACTER"
    if any(segment and segment.endswith(".") for segment in stem.split("/")):
        return "PATH_DOT_EDGE"
    # 区分普通非保留字符；这里只做脱敏分类，不放宽当前允许范围。
    if "." in stem and "~" in stem:
        return "PATH_DOT_TILDE"
    if "." in stem:
        return "PATH_DOT_INSIDE"
    if "~" in stem:
        return "PATH_TILDE"
    return "PATH_OTHER"


class DouyinHostRejected(ValueError):
    """只传固定分类，不保留媒体 URL。"""


def media_host(url: str, platform: Platform = "bilibili", *, trusted_cdn: bool = False) -> str:
    if len(url) > 8192 or not re.fullmatch(r"https://[!-~]+", url) or any(c in url for c in "#\\"):
        raise ValueError("媒体地址不符合要求")
    parts = urlsplit(url)
    # 试录与常态录制共用媒体主机策略。每跳连接仍校验公网解析、证书和实际对端。
    reason = _authority_reason(parts.netloc)
    if reason:
        if platform == "douyin":
            raise DouyinHostRejected(reason)
        raise ValueError(reason)
    if not _flv_path(parts.path, platform, trusted_cdn=trusted_cdn) or not parts.query:
        raise ValueError("仅允许官方 FLV")
    return parts.netloc


async def relay(
    url: str,
    resolve: Resolver,
    client: asyncio.StreamWriter,
    *,
    room: str,
    platform: Platform = "bilibili",
    continuous: bool = False,
    trusted_cdn: bool = False,
    diagnostics: bool = False,
    reserve_confirmation: Callable[[], bool] | None = None,
) -> None:
    if not decimal_id(room) or len(room) > 32:
        raise ValueError("标准房间号无效")
    seen: set[str] = set()
    dns_retry = _FlvDnsRetry(automatic=trusted_cdn, reserve_confirmation=reserve_confirmation)
    limit = 5 if trusted_cdn and platform == "bilibili" else MAX_REDIRECTS
    for hop in range(limit + 1):
        seen.add(url)
        dns_retry.hop = hop
        try:
            target = await _request(
                url, resolve, client, room, continuous, platform, trusted_cdn, dns_retry
            )
        except _StartupFailure as exc:
            reason = str(exc) if str(exc) in MEDIA_FAILURE_DETAILS else "NETWORK"
            logging.getLogger(__name__).warning(
                "媒体首连失败 platform=%s reason=%s hop=%d", platform, reason, hop
            )
            detail = f"{reason}\n".encode("ascii") if diagnostics else b""
            client.write(MEDIA_TEMPORARY + detail)
            await client.drain()
            return
        if target is None:
            return
        if target in seen or hop == limit:
            client.write(MEDIA_REDIRECT_REJECTED)
            await client.drain()
            logging.getLogger(__name__).warning("媒体出口拒绝 重定向 reason=LOOP_OR_LIMIT")
            raise ValueError("媒体重定向循环或超限")
        logging.getLogger(__name__).info("媒体已核验跳转 %d", hop + 1)
        url = target


class RedirectRejected(ValueError):
    """只传固定原因码，不保存原始响应。"""


def _authority_reason(authority: str) -> str | None:
    """只记录错误类别，绝不输出重定向目标或查询。"""
    if not authority:
        return "EMPTY_HOST"
    if "@" in authority:
        return "USERINFO"
    if "[" in authority or "]" in authority:
        return "IP_LITERAL"
    if ":" in authority:
        return "PORT"
    try:
        ip_address(authority.removesuffix("."))
    except ValueError:
        return None
    return "IP_LITERAL"


def _redirect(
    response: h11.Response,
    host: str,
    platform: Platform = "bilibili",
    *,
    path: str = "/",
    trusted_cdn: bool = False,
) -> str:
    locations = [v for k, v in response.headers if k == b"location"]
    if len(locations) != 1:
        raise RedirectRejected("LOCATION_COUNT")
    try:
        target = locations[0].decode("ascii")
    except UnicodeDecodeError:
        raise RedirectRejected("ENCODING") from None
    if not re.fullmatch(r"[!-~]{1,8192}", target) or any(c in target for c in "#\\"):
        raise RedirectRejected("FORMAT")
    if target.startswith("//"):
        target = "https:" + target
    elif target.startswith("/"):
        target = "https://" + host + target
    elif platform == "bilibili" and target.startswith("?"):
        target = "https://" + host + path + target
    elif platform == "bilibili" and ":" not in target.partition("?")[0]:
        # 仅拼接同目录文件名或子路径，禁止父目录和跨域解析。
        target = "https://" + host + path.rpartition("/")[0] + "/" + target.removeprefix("./")
    if not target.lower().startswith("https://"):
        raise RedirectRejected("SCHEME")
    try:
        parts = urlsplit(target)
    except ValueError:
        raise RedirectRejected("AUTHORITY") from None
    authority = parts.netloc
    if platform == "bilibili" or trusted_cdn:
        authority = authority.lower().removesuffix(":443")
        if trusted_cdn and authority.endswith("."):
            # DNS 根点不改变目标身份；去掉后再用于证书 SNI、Host 头和逐跳解析。
            authority = authority[:-1]
        target = f"https://{authority}{parts.path}?{parts.query}"
    if not parts.query:
        raise RedirectRejected("QUERY")
    if not _flv_path(parts.path, platform, trusted_cdn=trusted_cdn):
        raise RedirectRejected(_path_reason(parts.path))
    if len(target) > 8192:
        raise RedirectRejected("LENGTH")
    try:
        media_host(target, platform, trusted_cdn=trusted_cdn)
    except ValueError:
        raise RedirectRejected(_authority_reason(authority) or "FORMAT") from None
    return target


def media_headers(host: str, room: str, platform: Platform) -> list[tuple[str, str]]:
    # 抖音 CDN 使用普通移动端播放器的无凭证 GET；B 站保留既有来源头。
    headers = [("Host", host), ("Accept", "*/*"), ("Connection", "close")]
    if platform == "douyin":
        headers.append(
            (
                "User-Agent",
                "Mozilla/5.0 (Linux; Android 11; SAMSUNG SM-G973U) "
                "AppleWebKit/537.36 (KHTML, like Gecko) SamsungBrowser/14.2 "
                "Chrome/87.0.4280.141 Mobile Safari/537.36",
            )
        )
    else:
        origin = "https://live.bilibili.com"
        headers.extend(
            [
                ("Referer", origin + "/" + room),
                ("Origin", origin),
                ("User-Agent", "FinIntel-Collector/1.0"),
            ]
        )
    return headers


@dataclass(slots=True)
class _FlvDnsRetry:
    """同一个 FLV 候选的所有跳转仅共享一次快速重试。"""

    used: bool = False
    automatic: bool = False
    reserve_confirmation: Callable[[], bool] | None = None
    hop: int = 0

    def confirm_negative(self, elapsed: float) -> bool:
        # 快速的 EAI_NONAME 只代表本次系统解析没有名称结果。一次复核仍用原
        # 解析器，不能绕过公网、对端或证书检查，也不能为多档签名逐个追加等待。
        if not self.automatic or elapsed > DNS_FAST_NEGATIVE_SECONDS:
            return False
        return self.reserve_confirmation is None or self.reserve_confirmation()


def _dns_reason(exc: OSError) -> str:
    if isinstance(exc, TimeoutError):
        return "DNS_TIMEOUT"
    if isinstance(exc, socket.gaierror):
        if exc.errno == socket.EAI_AGAIN:
            return "DNS_TEMPORARY_FAILURE"
        if exc.errno == socket.EAI_NONAME:
            return "DNS_NAME_NOT_FOUND"
    return "DNS_SYSTEM_ERROR"


async def _media_addresses(
    host: str,
    resolve: Resolver,
    *,
    flv_deadline: float | None = None,
    dns_retry: _FlvDnsRetry | None = None,
) -> tuple[str, ...]:
    clock = asyncio.get_running_loop().time
    log = logging.getLogger(__name__)
    started = clock()
    hop = dns_retry.hop if dns_retry else 0
    protocol = "FLV" if flv_deadline is not None else "HLS"
    deadline = flv_deadline if flv_deadline is not None else started + 6
    for attempt in (1, 2):
        before = clock()
        try:
            async with asyncio.timeout_at(deadline):
                if attempt == 2:
                    # 抖动及再次解析共用截止时间。调度过晚时也不能再提交 DNS 请求。
                    await asyncio.sleep(random.uniform(0.2, 0.5))
                    before = clock()
                if before >= deadline:
                    raise TimeoutError
                addresses = await resolve(host)
                if clock() >= deadline:
                    raise TimeoutError
        except asyncio.CancelledError:
            log.warning("媒体首连取消 stage=DNS")
            raise
        except OSError as exc:
            reason = _dns_reason(exc)
            code = exc.errno if isinstance(exc.errno, int) else None
        else:
            if addresses:
                if not all(public(ip) for ip in addresses):
                    raise ValueError("非公网出口")
                if attempt == 2:
                    log.info(
                        "媒体 DNS 重试成功 elapsed_ms=%d hop=%d",
                        round((clock() - started) * 1000),
                        hop,
                    )
                return tuple(dict.fromkeys(str(ip_address(ip)) for ip in addresses))
            reason, code = "DNS_EMPTY_RESULT", None
        failed_at = clock()
        retry = (
            flv_deadline is not None
            and attempt == 1
            and flv_deadline - failed_at >= DNS_RETRY_SECONDS
            and (dns_retry is None or not dns_retry.used)
            and (
                reason == "DNS_TEMPORARY_FAILURE"
                or (
                    reason == "DNS_NAME_NOT_FOUND"
                    and dns_retry is not None
                    and dns_retry.confirm_negative(failed_at - before)
                )
            )
        )
        log.warning(
            "媒体 DNS 失败 reason=%s errno=%s attempt=%d elapsed_ms=%d retry=%s protocol=%s hop=%s",
            reason,
            code,
            attempt,
            round((clock() - before) * 1000),
            retry,
            protocol,
            hop if dns_retry is not None else None,
        )
        if not retry:
            raise _StartupFailure(reason)
        # 额外等待和第二次解析合计最多 1.5 秒，不能重新开始连接预算。
        if dns_retry is not None:
            dns_retry.used = True
        deadline = min(deadline, failed_at + DNS_RETRY_SECONDS)
    raise _StartupFailure("DNS_FAILED")


def _verified_peer(peer: object, ip: str) -> bool:
    if not isinstance(peer, tuple) or len(peer) < 2 or peer[1] != 443:
        return False
    try:
        return ip_address(peer[0]) == ip_address(ip)
    except ValueError:
        return False


async def _tcp_connection(ip: str) -> socket.socket:
    # 仅将已核验的数字地址传给事件循环。TLS 在该 socket 上从首字节开始。
    address = ip_address(ip)
    family = socket.AF_INET if address.version == 4 else socket.AF_INET6
    sock = socket.socket(family, socket.SOCK_STREAM)
    try:
        sock.setblocking(False)
        await asyncio.get_running_loop().sock_connect(sock, (str(address), 443))
        if not _verified_peer(sock.getpeername(), ip):
            raise ValueError("地址变化")
        return sock
    except BaseException:
        sock.close()
        raise


async def _connect_address(
    host: str, ip: str, context: ssl.SSLContext, deadline: float
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    stage = "TCP"
    try:
        async with asyncio.timeout_at(deadline):
            sock = await _tcp_connection(ip)
            stage = "TLS"
            try:
                reader, writer = await asyncio.open_connection(
                    sock=sock,
                    ssl=context,
                    server_hostname=host,
                    ssl_shutdown_timeout=2,
                )
            except BaseException:
                sock.close()
                raise
    except asyncio.CancelledError:
        logging.getLogger(__name__).warning("媒体首连取消 stage=%s", stage)
        raise
    except ssl.SSLCertVerificationError:
        raise _StartupFailure("TLS_CERTIFICATE") from None
    except ssl.SSLError:
        raise _StartupFailure("TLS_FAILED") from None
    except TimeoutError:
        raise _StartupFailure(f"{stage}_TIMEOUT") from None
    except ConnectionRefusedError:
        raise _StartupFailure("TCP_REFUSED" if stage == "TCP" else "TLS_FAILED") from None
    except ConnectionResetError:
        raise _StartupFailure(f"{stage}_RESET") from None
    except OSError:
        raise _StartupFailure(f"{stage}_FAILED") from None
    if not _verified_peer(writer.get_extra_info("peername"), ip):
        writer.close()
        raise ValueError("地址变化")
    return reader, writer


async def connect_media_tls(
    host: str, resolve: Resolver
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    clock = asyncio.get_running_loop().time
    deadline = clock() + 6
    addresses = await _media_addresses(host, resolve)
    context = ssl.create_default_context()
    for index, ip in enumerate(addresses):
        attempt = min(deadline, clock() + 3) if len(addresses) > 1 else deadline
        try:
            return await _connect_address(host, ip, context, attempt)
        except _StartupFailure:
            if index + 1 == len(addresses) or clock() >= deadline:
                raise
    raise _StartupFailure("DNS_FAILED")


async def _request(
    url: str,
    resolve: Resolver,
    client: asyncio.StreamWriter,
    room: str,
    continuous: bool,
    platform: Platform,
    trusted_cdn: bool,
    dns_retry: _FlvDnsRetry,
) -> str | None:
    host = media_host(url, platform, trusted_cdn=trusted_cdn)
    clock = asyncio.get_running_loop().time
    deadline = clock() + 6
    try:
        addresses = await _media_addresses(
            host, resolve, flv_deadline=deadline, dns_retry=dns_retry
        )
        context = ssl.create_default_context()
        for index, ip in enumerate(addresses):
            # 同一域名的 TLS 成功不保证该节点能送出媒体。为下一个已核验地址
            # 预留快连时间；收到授权拒绝、限频、重定向或任何媒体后不再换址。
            alternate = index + 1 < len(addresses)
            retry_at = clock() + FIRST_ADDRESS_SECONDS if alternate and trusted_cdn else None
            attempt = min(deadline, retry_at or clock() + 3) if alternate else deadline
            try:
                reader, writer = await _connect_address(host, ip, context, attempt)
            except _StartupFailure as exc:
                if not alternate or clock() >= deadline:
                    raise
                logging.getLogger(__name__).warning(
                    "媒体首连换址 platform=%s reason=%s", platform, exc
                )
                continue
            try:
                return await _stream_response(
                    url,
                    host,
                    room,
                    platform,
                    trusted_cdn,
                    continuous,
                    reader,
                    writer,
                    client,
                    retry_at,
                )
            except _StartupFailure as exc:
                if (
                    not retry_at
                    or clock() >= deadline
                    or str(exc)
                    not in {
                        "HTTP_TIMEOUT",
                        "HTTP_RESET",
                        "HTTP_EOF",
                        "HTTP_FAILED",
                        "FIRST_BYTE_TIMEOUT",
                        "FIRST_BYTE_RESET",
                        "FIRST_BYTE_EOF",
                    }
                ):
                    raise
                logging.getLogger(__name__).warning(
                    "媒体首包前换址 platform=%s reason=%s", platform, exc
                )
            finally:
                writer.close()
    except ValueError as exc:
        raise OSError(str(exc)) from None
    raise _StartupFailure("DNS_FAILED")


async def _stream_response(
    url: str,
    host: str,
    room: str,
    platform: Platform,
    trusted_cdn: bool,
    continuous: bool,
    reader: asyncio.StreamReader,
    writer: asyncio.StreamWriter,
    client: asyncio.StreamWriter,
    retry_at: float | None,
) -> str | None:
    received_headers = False
    committed = False
    try:
        conn = h11.Connection(h11.CLIENT)
        parts = urlsplit(url)
        writer.write(
            conn.send(
                h11.Request(
                    method="GET",
                    target=(parts.path + "?" + parts.query).encode(),
                    headers=media_headers(host, room, platform),
                )
            )
            or b""
        )
        writer.write(conn.send(h11.EndOfMessage()) or b"")
        async with asyncio.timeout_at(retry_at):
            await writer.drain()
        size = 0
        while True:
            event = conn.next_event()
            if event is h11.NEED_DATA:
                deadline = asyncio.get_running_loop().time() + 15
                if not committed and retry_at is not None:
                    deadline = min(deadline, retry_at)
                async with asyncio.timeout_at(deadline):
                    chunk = await reader.read(65536 if continuous else min(65536, LIMIT - size))
                if not chunk:
                    if not committed:
                        raise _StartupFailure("FIRST_BYTE_EOF" if received_headers else "HTTP_EOF")
                    return None
                size += len(chunk)
                conn.receive_data(chunk)
            elif isinstance(event, h11.Response):
                received_headers = True
                # 拒绝和跳转不可因下游关闭而转为重试，200 等待首份数据再发给采集器。
                committed = event.status_code != 200
                if event.status_code == 302 or (
                    trusted_cdn
                    and platform == "bilibili"
                    and event.status_code in (301, 303, 307, 308)
                ):
                    try:
                        return _redirect(
                            event, host, platform, path=parts.path, trusted_cdn=trusted_cdn
                        )
                    except RedirectRejected as exc:
                        logging.getLogger(__name__).warning(
                            "媒体出口拒绝 HTTP %d reason=%s", event.status_code, exc
                        )
                        client.write(MEDIA_REDIRECT_REJECTED)
                        await client.drain()
                        return None
                if trusted_cdn and event.status_code in (
                    404,
                    410,
                    408,
                    500,
                    502,
                    503,
                    504,
                    412,
                    429,
                ):
                    if event.status_code in (412, 429):
                        client.write(MEDIA_LIMITED)
                    elif event.status_code in (404, 410):
                        client.write(MEDIA_NOT_FOUND)
                    else:
                        raise _StartupFailure(f"HTTP_{event.status_code}")
                    await client.drain()
                elif event.status_code in (401, 403):
                    client.write(MEDIA_DENIED)
                    await client.drain()
                if event.status_code != 200:
                    logging.getLogger(__name__).warning("媒体出口拒绝 HTTP %d", event.status_code)
                    return None
            elif isinstance(event, h11.Data):
                if not committed:
                    committed = True
                    client.write(MEDIA_OK)
                client.write(event.data)
                await client.drain()
            else:
                if not committed:
                    raise _StartupFailure("FIRST_BYTE_EOF" if received_headers else "HTTP_EOF")
                return None
    except asyncio.CancelledError:
        if not committed:
            logging.getLogger(__name__).warning(
                "媒体首连取消 stage=%s", "FIRST_BYTE" if received_headers else "HTTP_HEADERS"
            )
        raise
    except _StartupFailure:
        raise
    except (OSError, h11.RemoteProtocolError) as exc:
        if committed:
            raise
        if isinstance(exc, TimeoutError):
            reason = "FIRST_BYTE_TIMEOUT" if received_headers else "HTTP_TIMEOUT"
        elif isinstance(exc, ConnectionResetError):
            reason = "FIRST_BYTE_RESET" if received_headers else "HTTP_RESET"
        elif isinstance(exc, h11.RemoteProtocolError):
            reason = "HTTP_PROTOCOL"
        else:
            reason = "HTTP_FAILED"
        raise _StartupFailure(reason) from None


async def serve_media(
    path: Path,
    resolve: Resolver,
    session: UUID | None,
    *,
    continuous: bool = False,
    platform: Platform = "bilibili",
) -> asyncio.Server:
    if session is None and not continuous:
        raise ValueError("自动录制必须使用持续模式")
    attempts: dict[UUID, int] = {}
    trusted_cdn = session is None
    busy: set[UUID] = set()
    confirming: set[UUID] = set()

    def reserve_confirmation(key: UUID) -> bool:
        # 冷却从复核开始计，成功拉长流后不影响断流时的新一轮确认。
        if key in confirming:
            return False
        confirming.add(key)
        asyncio.get_running_loop().call_later(DNS_CONFIRM_COOLDOWN_SECONDS, confirming.discard, key)
        return True

    async def while_client_open[T](
        reader: asyncio.StreamReader, operation: Coroutine[Any, Any, T]
    ) -> T:
        # 采集器的媒体失新检测会主动关闭本地连接。必须立即取消旧 CDN 请求，
        # 释放同场出口槽位，不能继续等上游 15 秒读超时再允许重新取流。
        source = asyncio.create_task(operation)
        closed = asyncio.create_task(reader.read(1))
        try:
            tasks: set[asyncio.Task[object]] = {source, closed}
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            if source in done:
                return source.result()
            raise ConnectionAbortedError("本地媒体连接已关闭")
        finally:
            for task in (source, closed):
                if not task.done():
                    task.cancel()
            await asyncio.gather(source, closed, return_exceptions=True)

    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        claimed: UUID | None = None
        try:
            async with asyncio.timeout(5):
                line = (await reader.readline()).decode("ascii").removesuffix("\n")
                scope, room, url = line.split(" ", 2)
                key = UUID(scope)
                if (session is not None and key != session) or key in busy:
                    return
                short_segment = url.startswith("HLS_SHORT ")
                hls = short_segment or url.startswith("HLS ")
                if hls:
                    if not trusted_cdn:
                        return
                    from .hls_media import hls_host

                    url = url.partition(" ")[2]
                    hls_host(url, platform)
                    if short_segment and urlsplit(url).path.endswith(".m3u8"):
                        raise ValueError("短分片请求不能用于清单")
                else:
                    media_host(url, platform, trusted_cdn=trusted_cdn)
                if (not trusted_cdn or platform == "douyin") and not continuous:
                    if attempts.get(key, 0) >= 1:
                        return
                    attempts[key] = attempts.get(key, 0) + 1
                claimed = key
                busy.add(key)
            if hls:
                from .hls_media import SegmentFirstByteTimeout, fetch_hls

                try:
                    operation = (
                        fetch_hls(url, resolve, room, platform, short_segment=True)
                        if short_segment
                        else fetch_hls(url, resolve, room, platform)
                    )
                    status, final, body = await while_client_open(reader, operation)
                except ValueError:
                    writer.write(MEDIA_REDIRECT_REJECTED)
                except SegmentFirstByteTimeout:
                    writer.write(MEDIA_TEMPORARY + b"HLS_FIRST_BYTE_TIMEOUT\n")
                except _StartupFailure as exc:
                    detail = str(exc) if str(exc) in MEDIA_FAILURE_DETAILS else "HLS_NETWORK_ERROR"
                    writer.write(MEDIA_TEMPORARY + f"{detail}\n".encode("ascii"))
                except TimeoutError:
                    writer.write(MEDIA_TEMPORARY + b"HLS_RESOURCE_TIMEOUT\n")
                except h11.ProtocolError:
                    writer.write(MEDIA_TEMPORARY + b"HLS_PROTOCOL_ERROR\n")
                except OSError:
                    writer.write(MEDIA_TEMPORARY + b"HLS_NETWORK_ERROR\n")
                else:
                    if status == 200:
                        address = final.encode("ascii")
                        writer.write(MEDIA_OK + f"{len(address)} {len(body)}\n".encode() + address)
                        writer.write(body)
                    elif status in (401, 403):
                        writer.write(MEDIA_DENIED)
                    elif status in (412, 429):
                        writer.write(MEDIA_LIMITED)
                    elif status in (404, 410):
                        writer.write(MEDIA_NOT_FOUND)
                    else:
                        detail = f"HTTP_{status}"
                        if detail not in MEDIA_FAILURE_DETAILS:
                            detail = "HLS_HTTP_ERROR"
                        writer.write(MEDIA_TEMPORARY + f"{detail}\n".encode("ascii"))
                await writer.drain()
                return
            if trusted_cdn or platform == "douyin":
                await while_client_open(
                    reader,
                    relay(
                        url,
                        resolve,
                        writer,
                        room=room,
                        continuous=True,
                        platform=platform,
                        trusted_cdn=trusted_cdn,
                        diagnostics=trusted_cdn,
                        reserve_confirmation=lambda: reserve_confirmation(key),
                    ),
                )
            elif continuous:
                await while_client_open(
                    reader, relay(url, resolve, writer, room=room, continuous=True)
                )
            else:
                async with asyncio.timeout(30):
                    await relay(url, resolve, writer, room=room)
        except (OSError, ValueError, h11.ProtocolError) as exc:
            logging.getLogger(__name__).warning("媒体出口停止 %s", type(exc).__name__)
            return
        finally:
            if claimed:
                busy.discard(claimed)
            writer.close()

    server = await asyncio.start_unix_server(handle, path=path, limit=9000, start_serving=False)
    await asyncio.to_thread(path.chmod, 0o600)
    await server.start_serving()
    return server
