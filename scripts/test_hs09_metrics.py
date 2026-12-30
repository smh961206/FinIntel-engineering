"""仅模拟握手和匿名套接字，不连接任何主机。"""

import io
import socket
import subprocess
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
from hs09_metrics import receive as proto

request = (
    proto.ROUTE + b"\r\nHost: 127.0.0.1:49090\r\nConnection: Upgrade\r\n"
    b"Upgrade: websocket\r\nSec-WebSocket-Version: 13\r\n"
    b"Sec-WebSocket-Key: " + b"dGhlIHNhbXBsZSBub25jZQ==" + b"\r\n"
    b"X-Beszel: 0.21.2\r\nX-Token: synthetic-only\r\n\r\n"
)
response = (
    b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\n"
    b"Upgrade: websocket\r\nSec-WebSocket-Accept: "
    + b"s3pPLMBiTxaQ9kYGzzhZRbK+xOo="
    + b"\r\n\r\n"
)


class Contract(unittest.TestCase):
    def test_upgrade_scope(self):
        def run(data):
            return proto.upgrade(proto.read_handshake(io.BytesIO(data)))

        self.assertTrue(run(request)[0].startswith(proto.ROUTE))
        for sample in [
            request.replace(b"GET", b"POST"),
            request.replace(b"agent-connect", b"systems"),
            request.replace(b"agent-connect", b"agent-connect?x"),
            request.replace(b"Upgrade: websocket", b"Upgrade: other"),
            request.replace(b"Connection: Upgrade", b"Connection: keep-alive"),
            request.replace(b"X-Beszel:", b"X-Other:"),
            request.replace(b"X-Token:", b"Y:"),
            request.replace(b"13\r\n", b"12\r\n"),
            request[:-1],
            b"F" * 8192,
            request.replace(b"\r\n", b"\n"),
        ]:
            with self.assertRaises(ValueError):
                run(sample)
        for row in [
            b"Authorization: test",
            b"Cookie: test",
            b"X-Token: test",
            b"Content-Length: 1",
            b"Transfer-Encoding: chunked",
            b"Origin: http://test",
            b"X-Forwarded-Host: test",
            b"X-Forwarded-For: test",
            b"Host: test",
        ]:
            with self.assertRaises(ValueError):
                run(request[:-2] + row + b"\r\n\r\n")

    def test_before_connect(self):
        with patch.object(socket, "socket") as create:
            for sample in [
                request.replace(b"0.21.2", b"0.21.1"),
                request.replace(b"49090", b"18090"),
                request.replace(b"synthetic-only", b"x" * 65),
                request[:-2] + b"Sec-WebSocket-Extensions: permessage-deflate\r\n\r\n",
            ]:
                with self.assertRaises(ValueError):
                    proto.metrics(io.BytesIO(sample), io.BytesIO())
            create.assert_not_called()

    def test_endpoint(self):
        with patch.object(socket, "socket") as create:
            s = create.return_value.__enter__.return_value
            s.connect.side_effect = ConnectionRefusedError()
            with self.assertRaises(ConnectionRefusedError):
                proto.metrics(io.BytesIO(request), io.BytesIO())
            s.connect.assert_called_once_with(("127.0.0.1", 18090))
            s.sendall.assert_not_called()

    def test_reject_upstream(self):
        for sample in [
            response.replace(b"101", b"401"),
            response.replace(b"s3p", b"a3p"),
            response[:-2] + b"Sec-WebSocket-Extensions: permessage-deflate\r\n\r\n",
            response[:-2] + b"Set-Cookie: fake\r\n\r\n",
        ]:
            out = io.BytesIO()
            s, p = socket.socketpair()
            with s, p:
                p.sendall(sample)
                p.shutdown(socket.SHUT_WR)
                with self.assertRaises(ValueError):
                    proto.relay(
                        io.BytesIO(b""),
                        out,
                        s,
                        proto.upgrade(proto.read_handshake(io.BytesIO(request)))[1],
                    )
                self.assertFalse(out.getvalue())

    def test_stream(self):
        binary = bytes(range(256)) * 300
        s, p = socket.socketpair()
        with s, p:
            p.settimeout(4)
            s.settimeout(4)
            data = bytearray()

            def peer():
                try:
                    p.sendall(response + binary[::-1])
                    while chunk := p.recv(8192):
                        data.extend(chunk)
                finally:
                    p.shutdown(socket.SHUT_WR)

            t = threading.Thread(target=peer, daemon=True)
            t.start()
            out = io.BytesIO()
            hdr, accept = proto.upgrade(proto.read_handshake(io.BytesIO(request)))
            self.assertIn(b"Host: localhost:18090\r\n", hdr)
            proto.relay(io.BytesIO(binary), out, s, accept)
            t.join(5)
            self.assertFalse(t.is_alive())
            self.assertEqual(out.getvalue(), response + binary[::-1])
            self.assertEqual(data, binary)

    def test_no_fallback(self):
        for args in ([], ["admin"], ["events"], ["metrics", "extra"], ["metrics"]):
            p = subprocess.run(
                [sys.executable, "-I", "-B", proto.__file__, *args],
                input=b"synthetic",
                capture_output=True,
                check=False,
                timeout=4,
            )
            self.assertEqual((p.returncode, p.stdout, p.stderr), (1, b"", b""))


if __name__ == "__main__":
    unittest.main()
