"""HS-09 只接收枚举状态，校验失败不输出输入或异常。"""

import datetime as dt
import json
import os
import re
import socket
import stat
import sys
import threading
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
SERVICES = frozenset(
    [
        "db",
        "api",
        "auth-egress",
        "scheduler",
        "worker",
        "batch-worker-1",
        "batch-worker-2",
        "collector",
        "web",
        "gateway",
    ]
)
STATES = frozenset(
    ["healthy", "unhealthy", "starting", "running", "stopped", "unknown"]
)


def require(ok):
    if not ok:
        raise ValueError("invalid frame")


def unique(pairs):
    result = dict(pairs)
    require(len(pairs) == len(result))
    return result


def sanitize(line):
    require(len(line) <= 256 and line.endswith(b"\n"))
    require(re.fullmatch(rb"[\x20-\x7e]+\n", line) and b"\\" not in line)
    obj = json.loads(line.decode("ascii"), object_pairs_hook=unique)
    require(type(obj) is dict and set(obj) == {"ts", "service", "status"})
    require(all(type(v) is str for v in obj.values()))
    require(obj["service"] in SERVICES and obj["status"] in STATES)
    ts = obj["ts"]
    require(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z", ts))
    dt.datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ")
    data = {name: obj[name] for name in ("ts", "service", "status")}
    return json.dumps(data, separators=(",", ":")).encode("ascii") + b"\n"


def forward(source, sock):
    while line := source.readline(257):
        clean = sanitize(line)
        sock.sendall(clean)
        require(sock.recv(1) == b"+")


def connect():
    require(ROOT.stat().st_uid == os.getuid() and ROOT.stat().st_mode & 0o077 == 0)
    path = ROOT / "channel" / "events.sock"
    require(stat.S_ISSOCK(path.lstat().st_mode))
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
        sock.settimeout(8)
        sock.connect(str(path))
        forward(sys.stdin.buffer, sock)


class Changes:
    """只记录每个服务的最近一次状态，拒绝时间异常和快速灌入。"""

    def __init__(self):
        self.last = {}
        self.budget = 20.0
        self.tick = time.monotonic()

    def check(self, line, now):
        data = sanitize(line)
        obj = json.loads(data)
        ts = dt.datetime.fromisoformat(obj["ts"])
        require(abs((now - ts).total_seconds()) <= 120)
        name = obj["service"]
        state = obj["status"]
        tick = time.monotonic()
        self.budget = min(20.0, self.budget + (tick - self.tick) * 2)
        self.tick = tick
        require(self.budget >= 1)
        self.budget -= 1
        if name in self.last:
            previous, old = self.last[name]
            require(ts >= previous)
            if old == state:
                self.last[name] = (ts, state)
                return None
            require(ts > previous)
        self.last[name] = (ts, state)
        return data


def consume(peer, changes, output, guard):
    peer.settimeout(None)
    with peer.makefile("rb") as source:
        while line := source.readline(257):
            with guard:
                event = changes.check(line, dt.datetime.now(dt.UTC))
                if event:
                    output.write(event)
                    output.flush()
            peer.sendall(b"+")


def serve():
    path = Path("/channel/events.sock")
    if path.exists():
        require(
            stat.S_ISSOCK(path.lstat().st_mode) and path.lstat().st_uid == os.getuid()
        )
        path.unlink()
    changes = Changes()
    guard = threading.Lock()
    slots = threading.BoundedSemaphore(4)

    def handle(peer):
        try:
            with peer:
                consume(peer, changes, sys.stdout.buffer, guard)
        except (ValueError, OSError, OverflowError):
            pass
        finally:
            slots.release()

    os.umask(0o007)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as listener:
        listener.bind(str(path))
        listener.listen(2)
        while True:
            peer, _ = listener.accept()
            if slots.acquire(False):
                threading.Thread(target=handle, args=(peer,), daemon=True).start()
            else:
                peer.close()


if __name__ == "__main__":
    try:
        if sys.argv[1:] == ["events"]:
            connect()
        elif sys.argv[1:] == ["sink"] and os.getuid() == 65534:
            serve()
        else:
            raise SystemExit(2)
    except (ValueError, OSError, OverflowError, KeyboardInterrupt):
        raise SystemExit(1) from None
