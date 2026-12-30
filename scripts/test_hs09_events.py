"""HS-09 仅用内存和本地匿名套接字。"""

import datetime as dt
import io
import itertools
import json
import socket
import threading
import unittest

from hs09_events import receive as proto

valid = b'{"ts":"2026-12-30T12:00:01Z","service":"collector","status":"running"}\n'


class Contract(unittest.TestCase):
    def test_enumerations(self):
        self.assertEqual((len(proto.SERVICES), len(proto.STATES)), (10, 6))
        for service, status in itertools.product(proto.SERVICES, proto.STATES):
            row = json.loads(valid)
            row.update(service=service, status=status)
            self.assertEqual(
                json.loads(proto.sanitize((json.dumps(row) + "\n").encode())), row
            )

    def test_reject_events(self):
        for sample in [
            valid + b"\n",
            valid[:-1],
            valid.replace(b"running", b"busy"),
            valid.replace(b"collector", b"raw"),
            valid.replace(b"status", b"log"),
            valid.replace(b"12-30", b"02-30"),
            valid.replace(b"Z", b"+00:00"),
            valid.replace(b"{", b'{"status":"running",'),
            valid.replace(b"{", b'{"id":1,'),
            valid.replace(b"running", rb"run\nning"),
            valid.replace(b"running", b"\xff"),
            valid.replace(b'"running"', b"{}"),
            valid.replace(b'"running"', b"null"),
            b"X" * 256 + b"\n",
            b"[]\n",
            b"\n",
        ]:
            with self.assertRaises(ValueError):
                proto.sanitize(sample)

    def test_time_and_change(self):
        c = proto.Changes()
        now = dt.datetime(2026, 12, 30, 12, 0, 1, tzinfo=dt.UTC)
        self.assertEqual(c.check(valid, now), valid)
        self.assertIsNone(c.check(valid, now))
        for stamp in [b"11:59:59", b"11:00:00", b"12:02:02"]:
            with self.assertRaises(ValueError):
                c.check(valid.replace(b"12:00:01", stamp), now)
        self.assertTrue(
            c.check(
                valid.replace(b"12:00:01", b"12:00:02").replace(b"running", b"stopped"),
                now,
            )
        )
        with self.assertRaises(ValueError):
            for _ in range(25):
                c.check(
                    valid.replace(b"12:00:01", b"12:00:02").replace(
                        b"running", b"stopped"
                    ),
                    now,
                )

    def test_pipe(self):
        timestamp = dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ").encode()
        event = valid.replace(b"2026-12-30T12:00:01Z", timestamp)
        client, server = socket.socketpair()
        output = io.BytesIO()
        with client, server:
            client.settimeout(3)
            task = threading.Thread(
                target=proto.consume,
                args=(server, proto.Changes(), output, threading.Lock()),
                daemon=True,
            )
            task.start()
            proto.forward(io.BytesIO(event * 2), client)
            client.shutdown(socket.SHUT_WR)
            task.join(timeout=3)
            self.assertFalse(task.is_alive())
            self.assertEqual(output.getvalue(), event)
        with self.assertRaises(ValueError):
            proto.forward(io.BytesIO(b'{"message":"synthetic"}\n'), None)
