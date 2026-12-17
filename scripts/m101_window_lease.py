"""M1-01 离线控制端替身。仅继承匿名管道，不接收页面、凭据、输入或提交命令。"""

import asyncio
import os
import secrets
import select
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

SCRIPT = str(Path(__file__).resolve())
PREFIX = b"douyin-demo-v1/"
SIZE = len(PREFIX) + 32
HEARTBEAT = 1.0


def peer() -> None:
    # 每个子进程只能绑定首次收到的代次。任何其他帧都结束进程。
    generation = None
    parent = os.getppid()
    while parent > 1 and os.getppid() == parent:
        readable, _, _ = select.select([sys.stdin], [], [], 2 * HEARTBEAT)
        if not readable:
            return
        frame = os.read(sys.stdin.fileno(), SIZE)
        if len(frame) != SIZE or not frame.startswith(PREFIX) or os.getppid() != parent:
            return
        if generation is None:
            generation = frame[:-16]
        if frame[:-16] != generation:
            return
        sys.stdout.buffer.write(frame)
        sys.stdout.buffer.flush()


class Lease:
    def __init__(self, ttl: float):
        if not 0 < ttl <= 300:
            raise ValueError("有效期必须在 0 到 300 秒之间")
        self.generation = PREFIX + secrets.token_bytes(16)
        self.deadline = time.monotonic() + ttl
        self.valid_until = 0.0
        self.revoked = False
        self.claimed = False
        self.bound = False
        self.pending: bytes | None = None

    def revoke(self) -> None:
        self.revoked = True
        self.pending = None

    def active(self) -> bool:
        return not self.revoked and time.monotonic() < min(self.deadline, self.valid_until)

    def challenge(self) -> bytes:
        now = time.monotonic()
        if (
            self.revoked
            or self.pending is not None
            or now >= self.deadline
            or (self.bound and now >= self.valid_until)
        ):
            self.revoke()
            raise RuntimeError("操作权已失效")
        self.pending = self.generation + secrets.token_bytes(16)
        self.reply_by = min(self.deadline, now + HEARTBEAT)
        return self.pending

    def accept(self, reply: bytes) -> bool:
        now = time.monotonic()
        if (
            self.pending is None
            or not secrets.compare_digest(self.pending, reply)
            or now >= self.deadline
            or now >= self.reply_by
            or (self.bound and now >= self.valid_until)
        ):
            self.revoke()
            return False
        self.pending = None
        self.bound = True
        self.valid_until = self.reply_by
        return True

    async def check(self, child: asyncio.subprocess.Process) -> bool:
        if child.returncode is not None or not child.stdin or not child.stdout:
            self.revoke()
            return False
        try:
            frame = self.challenge()
            async with asyncio.timeout(HEARTBEAT):
                child.stdin.write(frame)
                await child.stdin.drain()
                reply = await child.stdout.readexactly(SIZE)
            return self.accept(reply)
        except (TimeoutError, OSError, asyncio.IncompleteReadError, RuntimeError):
            self.revoke()
            return False


@asynccontextmanager
async def controller(lease: Lease) -> AsyncIterator[asyncio.subprocess.Process]:
    if lease.claimed or lease.bound or lease.revoked or lease.pending is not None:
        raise RuntimeError("不允许接管已有会话")
    # 在第一次 await 前占用本次绑定，防止并发启动两个控制端。
    lease.claimed = True
    child = await asyncio.create_subprocess_exec(
        sys.executable,
        "-I",
        "-S",
        SCRIPT,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        env={},
    )
    try:
        if not await lease.check(child):
            raise RuntimeError("控制端握手失败")
        yield child
    finally:
        lease.revoke()
        if child.stdin:
            child.stdin.close()
        try:
            await asyncio.wait_for(child.wait(), 1)
        except TimeoutError:
            child.kill()
            await child.wait()


if __name__ == "__main__":
    peer()
