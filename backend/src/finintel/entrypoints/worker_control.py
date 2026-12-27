"""单个常驻 Worker 的容器内控制。命令行不加载应用配置或凭据。"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import sys
import time
from collections.abc import Callable
from contextlib import suppress
from pathlib import Path
from typing import NamedTuple, Protocol
from uuid import uuid4

# Compose 给每个实例单独挂载 0700 的 tmpfs，不经过共享数据卷或网络。
SOCKET = Path("/home/finintel/worker-control.sock")
_IO_TIMEOUT = 5
_OWNER = re.compile("[0-9a-f]{32}")


class Command(NamedTuple):
    action: str
    owner: str | None
    timeout: int

    @classmethod
    def parse(cls, args: list[str]) -> Command:
        match args:
            case ["status"]:
                return cls("status", None, _IO_TIMEOUT)
            case ["resume", "--owner", owner] if _OWNER.fullmatch(owner):
                return cls("resume", owner, _IO_TIMEOUT)
            case ["drain", "--owner", owner, "--timeout", seconds] | [
                "drain",
                "--timeout",
                seconds,
                "--owner",
                owner,
            ] if _OWNER.fullmatch(owner) and re.fullmatch("[1-9][0-9]{0,8}", seconds):
                return cls("drain", owner, int(seconds))
            case _:
                raise ValueError("无效的 Worker 控制命令")


class Consumer(Protocol):
    def stop(self) -> None: ...

    async def run(self) -> None: ...


class WorkerControl:
    """在同一事件循环中串行运行消费者。只有 run 正常返回才允许确认排空。"""

    def __init__(self) -> None:
        self._phase_ns = time.monotonic_ns()
        self.worker_id = f"worker-{uuid4().hex}"
        self._worker: Consumer | None = None
        self._owner: str | None = None
        self._used: set[str] = set()
        self._running = asyncio.Event()
        self._idle = asyncio.Event()
        self._resume = asyncio.Event()
        self._drained = False
        self._closing = asyncio.Event()

    def terminate(self) -> None:
        self._closing.set()
        if self._worker is not None:
            self._worker.stop()
        self._resume.set()
        self._idle.set()
        self._running.set()

    async def run(self, factory: Callable[[str], Consumer]) -> None:
        try:
            while not self._closing.is_set():
                self._idle.clear()
                self._resume.clear()
                self._worker = factory(self.worker_id)
                self._phase_ns = time.monotonic_ns()
                self._running.set()
                # run 在首次 await 之前会清除 stop 标记，此处不能另建异步任务。
                await self._worker.run()
                self._worker = None
                if self._closing.is_set():
                    return
                if self._owner is None:
                    raise RuntimeError("Worker 消费者异常停止")
                self._idle.set()
                await self._resume.wait()
                self._owner = None
        finally:
            self.terminate()

    async def _apply(self, command: Command, deadline: float, reader: asyncio.StreamReader) -> bool:
        if (
            self._closing.is_set()
            or reader.at_eof()
            or reader.exception() is not None
            or time.monotonic() >= deadline
        ):
            return False
        if command.action == "status":
            return self._running.is_set() or self._owner is not None
        owner = command.owner
        assert owner is not None
        if command.action == "resume":
            if not self._drained or self._owner != owner:
                return False
            self._drained = False
            self._resume.set()
            await self._running.wait()
            return not self._closing.is_set() and self._owner is None
        if self._worker is None or self._owner is not None or owner in self._used:
            return False
        self._owner = owner
        self._used.add(owner)
        self._running.clear()
        self._worker.stop()
        try:
            # 超时只结束控制请求。旧 run 包括最后一次抓取、业务续租和结算，
            # 必须完整返回才能创建下一代消费者。
            async with asyncio.timeout(deadline - time.monotonic()):
                await self._idle.wait()
            # 确认前已经观察到调用方掉线则自动续接。确认后即使回执丢失也保持，
            # 由同 owner 查状态再显式恢复，不能让已放行的切换与领新任务并发。
            self._drained = (
                not self._closing.is_set()
                and not reader.at_eof()
                and reader.exception() is None
                and time.monotonic() < deadline
            )
            if self._drained:
                self._phase_ns = time.monotonic_ns()
            return self._drained
        except TimeoutError:
            return False
        finally:
            if not self._drained:
                self._resume.set()

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            async with asyncio.timeout(_IO_TIMEOUT):
                line = await reader.readuntil()
            started, *args = line.decode("ascii").split()
            command = Command.parse(args)
            # 本地进程共享单调时钟，排队和建连耗时也计入期限。
            issued_ns = int(started)
            age = (time.monotonic_ns() - issued_ns) / 1e9
            # 旧一轮的 drain 不能暂停刚续接的消费者；屏障前发出的 resume
            # 即使在排空成功后才送达，也不得解除刚获得的切换保护。
            stale = command.action != "status" and issued_ns < self._phase_ns
            if stale or not 0 <= age < _IO_TIMEOUT:
                raise ValueError("控制请求过期")
            ok = await self._apply(command, issued_ns / 1e9 + command.timeout, reader)
            if self._closing.is_set():
                return
            state = "running" if self._owner is None else "draining"
            result = {
                "worker_id": self.worker_id,
                "state": "drained" if self._drained else state,
                "owner": self._owner,
            }
            writer.write(json.dumps({"ok": ok, **result}).encode() + b"\n")
            await writer.drain()
        except (
            ValueError,
            OverflowError,
            OSError,
            TimeoutError,
            asyncio.LimitOverrunError,
            asyncio.IncompleteReadError,
        ):
            return
        finally:
            writer.close()

    async def serve(self, factory: Callable[[str], Consumer], path: Path = SOCKET) -> None:
        # 手动 bind 防止 start_unix_server(path=...) 移除另一进程的活动套接字。
        with socket.socket(socket.AF_UNIX) as sock:
            sock.bind(str(path))
            try:
                server = await asyncio.start_unix_server(self._handle, sock=sock, limit=512)
                async with server:
                    await self.run(factory)
            finally:
                await asyncio.to_thread(path.unlink, missing_ok=True)


async def request(args: list[str], path: Path = SOCKET) -> tuple[bool, dict[str, str | None]]:
    command = Command.parse(args)
    started = time.monotonic_ns()
    async with asyncio.timeout(command.timeout + _IO_TIMEOUT):
        reader, writer = await asyncio.open_unix_connection(path, limit=512)
        try:
            writer.write(f"{started} {' '.join(args)}\n".encode("ascii"))
            await writer.drain()
            line = await reader.readuntil()
        finally:
            writer.close()
            with suppress(OSError):
                await writer.wait_closed()
    result = json.loads(line)
    if not isinstance(result, dict):
        raise ValueError("控制响应无效")
    ok = result.pop("ok", False) is True
    worker_id, state, owner = (result.get(k) for k in ("worker_id", "state", "owner"))
    if (
        set(result) != {"worker_id", "state", "owner"}
        or not isinstance(worker_id, str)
        or not re.fullmatch("worker-[a-f0-9]{32}", worker_id)
        or state not in ("running", "draining", "drained")
        or (
            owner is not None
            if state == "running"
            else not isinstance(owner, str) or not _OWNER.fullmatch(owner)
        )
    ):
        raise ValueError("控制响应无效")
    if command.action == "drain":
        ok = ok and state == "drained" and owner == command.owner
    if command.action == "resume":
        ok = ok and state == "running"
    return ok, result


def main() -> int:
    try:
        ok, result = asyncio.run(request(sys.argv[1:]))
    except (
        ValueError,
        OSError,
        TimeoutError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ):
        ok, result = False, {"worker_id": None, "state": None, "owner": None}
    print(json.dumps(result, separators=(",", ":")))
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
