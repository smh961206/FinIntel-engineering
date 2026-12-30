"""HS-09 专用指标标准流。连接和请求类型的限制由来宾独立复核。"""

import base64
import hashlib
import os
import re
import socket
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ROUTE = b"GET /api/beszel/agent-connect HTTP/1.1"
MAX_HEADER = 8192


def require(ok):
    if not ok:
        raise ValueError("invalid frame")


def read_handshake(source):
    # 每次只读握手字节，不把紧随其后的二进制帧吞进 HTTP 缓冲区。
    buf = bytearray()
    while len(buf) < MAX_HEADER:
        part = source.read(1)
        require(part)
        buf.extend(part)
        if buf.endswith(b"\r\n\r\n"):
            return bytes(buf[:-4]).split(b"\r\n")
    raise ValueError("header size")


def upgrade(lines):
    require(lines and lines[0] == ROUTE)
    required = {
        b"host",
        b"upgrade",
        b"connection",
        b"sec-websocket-key",
        b"sec-websocket-version",
        b"x-token",
        b"x-beszel",
    }
    permitted = required | {b"user-agent"}
    fields = {}
    for line in lines[1:]:
        name, sep, raw = line.partition(b":")
        name = name.lower()
        require(sep and name in permitted and name not in fields)
        require(0 < len(raw) <= 1024 and re.fullmatch(rb"[\x20-\x7e]+", raw))
        fields[name] = raw.strip()
        require(fields[name])
    require(required <= fields.keys())
    require(fields[b"host"] == b"127.0.0.1:49090")
    require(fields[b"upgrade"].lower() == b"websocket")
    require(fields[b"connection"].lower() == b"upgrade")
    require(fields[b"sec-websocket-version"] == b"13")
    require(len(base64.b64decode(fields[b"sec-websocket-key"], validate=True)) == 16)
    require(fields[b"x-beszel"] == b"0.21.2")
    require(re.fullmatch(rb"[!-~]{1,64}", fields[b"x-token"]))
    # 仅重建固定代理路由所需字段。上游必须是专用 Agent 端点。
    headers = [
        ROUTE,
        b"Host: localhost:18090",
        b"Upgrade: websocket",
        b"Connection: Upgrade",
        b"Sec-WebSocket-Version: 13",
    ]
    for name in (b"Sec-WebSocket-Key", b"X-Token", b"X-Beszel"):
        headers.append(name + b": " + fields[name.lower()])
    # RFC 6455 的协议回执，身份认证仍由两端官方实现负责。
    magic = b"258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
    expected = base64.b64encode(
        hashlib.sha1(
            fields[b"sec-websocket-key"] + magic, usedforsecurity=False
        ).digest()
    )
    return b"\r\n".join(headers) + b"\r\n\r\n", expected


def metrics(source, stdout):
    request, expected = upgrade(read_handshake(source))
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(8)
        sock.connect(("127.0.0.1", 18090))
        sock.sendall(request)
        relay(source, stdout, sock, expected)


def relay(source, stdout, sock, expected):
    with sock.makefile("rb", buffering=0) as reply:
        lines = read_handshake(reply)
    require(lines[0].startswith(b"HTTP/1.1 101 "))
    response = {}
    for row in lines[1:]:
        name, sep, raw = row.partition(b":")
        name = name.lower()
        require(sep and name not in response and re.fullmatch(rb"[a-z0-9-]+", name))
        require(re.fullmatch(rb"[\x20-\x7e]+", raw))
        response[name] = raw.strip()
    require(response[b"upgrade"].lower() == b"websocket")
    require(response[b"connection"].lower() == b"upgrade")
    require(
        not {
            b"sec-websocket-extensions",
            b"sec-websocket-protocol",
            b"transfer-encoding",
            b"content-length",
            b"set-cookie",
        }
        & response.keys()
    )
    accept = response.get(b"sec-websocket-accept")
    require(accept == expected)
    # 握手密钥匹配与帧级校验由两端原生 WebSocket 实现执行。
    stdout.write(
        b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\n"
        b"Upgrade: websocket\r\nSec-WebSocket-Accept: " + accept + b"\r\n\r\n"
    )
    stdout.flush()
    sock.settimeout(120)

    def inbound():
        try:
            while block := source.read(16384):
                sock.sendall(block)
            sock.shutdown(socket.SHUT_WR)
        except OSError:
            try:
                sock.shutdown(socket.SHUT_RDWR)
            except OSError:
                pass

    # source 是无缓冲 FileIO；不在守护线程持有标准输入的 Python 缓冲锁。
    threading.Thread(target=inbound, daemon=True).start()
    while block := sock.recv(16384):
        stdout.write(block)
        stdout.flush()


def main():
    require(sys.argv[1:] == ["metrics"])
    require(ROOT.stat().st_uid == os.getuid() and ROOT.stat().st_mode & 0o077 == 0)
    require(
        Path(__file__).stat().st_uid == os.getuid()
        and Path(__file__).stat().st_mode & 0o277 == 0
    )
    with os.fdopen(os.dup(0), "rb", buffering=0) as source:
        metrics(source, sys.stdout.buffer)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, KeyError, RuntimeError, KeyboardInterrupt):
        # 不回显输入或异常详情。
        raise SystemExit(1) from None
