"""单次离线 Collector，父进程关闭标准输入后回收整个合成会话。"""

import asyncio
import os
import stat
import sys
import time
from pathlib import Path

from m101_handoff_http import HTTPTrial, dispatch
from m101_handoff_wire import COMMAND, MAX_REQUEST, Read, Reply, Send, Start
from m101_sandbox import check
from playwright.async_api import Error, async_playwright

from finintel.auth.douyin_scan import LOGIN
from finintel.auth.handoff import Rejected


class CollectorTrial(HTTPTrial):
    first_read: asyncio.Event

    async def simulate_scan(self) -> None:
        await self.first_read.wait()
        await asyncio.sleep(1)
        if self.ended:
            return
        if self.sequence != 1 or self.busy or not self.png:
            self.stop()
            return
        original = self.deadline
        try:
            await self.begin()
            if self.deadline != original or self.png or self.sequence != 2:
                self.stop()
        except (RuntimeError, Error, OSError):
            self.stop()

    def panel_valid(self) -> bool:
        # 操作页在另一进程。只承认本轮已绑定的请求，独立看门狗限制失联时间。
        return self.lease is not None and not self.ended

    async def cancelled(self) -> bool:
        return self.ended


async def handle(
    trial: CollectorTrial, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
) -> None:
    sensitive = False
    reading_qr = False
    try:
        async with asyncio.timeout(1.4):
            try:
                cmd = COMMAND.validate_json(await reader.readuntil(b"\n"))
                sensitive = isinstance(cmd, (Start, Send))
                reading_qr = isinstance(cmd, Read) and cmd.action == "qr"
                operation = asyncio.create_task(dispatch(trial, cmd))
                disconnected = asyncio.create_task(reader.read(1))
                try:
                    done, _ = await asyncio.wait(
                        (operation, disconnected), return_when=asyncio.FIRST_COMPLETED
                    )
                    if disconnected in done:
                        if sensitive and (not operation.done() or operation.exception() is None):
                            trial.stop()
                        return
                    reply = await operation
                finally:
                    disconnected.cancel()
                    operation.cancel()
                    await asyncio.gather(operation, disconnected, return_exceptions=True)
            except Rejected as exc:
                sensitive = False
                reply = Reply.model_validate({"status": exc.status})
            except (ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
                reply = Reply(status=400)
            writer.write(reply.model_dump_json(exclude_none=True).encode() + b"\n")
            await writer.drain()
            if reading_qr and reply.status == 200:
                trial.first_read.set()
    except (TimeoutError, OSError, asyncio.CancelledError):
        if sensitive:
            trial.stop()
    finally:
        writer.close()


def validate(path: Path) -> None:
    directory = path.parent.lstat()
    if (
        not stat.S_ISDIR(directory.st_mode)
        or directory.st_uid != os.getuid()
        or directory.st_mode & 0o077
        or path.exists()
        or path.is_symlink()
    ):
        raise PermissionError("需要独占的私有目录")


async def run(path: Path, *, check_container: bool = False) -> None:
    validate(path)
    os.umask(0o077)
    async with async_playwright() as driver:
        browser = await driver.chromium.launch(
            channel="chromium" if sys.platform == "linux" else "chrome",
            chromium_sandbox=True,
            args=["--host-resolver-rules=MAP * ~NOTFOUND"],
        )
        try:
            source = await browser.new_page(offline=True, service_workers="block")
            clean = await browser.new_page(
                offline=True, service_workers="block", java_script_enabled=False
            )
            trial = CollectorTrial(source, None, clean)
            if "--short-deadline" in sys.argv:
                trial.deadline = min(trial.deadline, time.monotonic() + 7)
            trial.first_read = asyncio.Event()
            trial.repeat_qr = "--repeat" in sys.argv
            await source.context.route("**/*", trial.fixture)
            await source.context.route_web_socket("**/*", lambda ws: ws.close())
            await source.goto(LOGIN)
            if check_container:
                check()
            loop = asyncio.get_running_loop()
            pipe = asyncio.StreamReader()
            transport, _ = await loop.connect_read_pipe(
                lambda: asyncio.StreamReaderProtocol(pipe), sys.stdin.buffer
            )
            async with await asyncio.start_unix_server(
                lambda r, w: handle(trial, r, w),
                path=path,
                limit=MAX_REQUEST,
            ) as server:
                os.chmod(path, 0o600)
                print("ready", flush=True)
                watcher = asyncio.create_task(trial.watch())
                parent = asyncio.create_task(pipe.read(1))
                repeat = asyncio.create_task(trial.simulate_scan()) if trial.repeat_qr else None
                try:
                    # 撤销后保留拒绝应答能力，直到父进程结束本次演练。
                    await asyncio.wait_for(parent, 95)
                except TimeoutError:
                    pass
                finally:
                    server.close()
                    trial.stop()
                    if repeat:
                        repeat.cancel()
                        await asyncio.gather(repeat, return_exceptions=True)
                    transport.close()
                    await watcher
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(run(Path(sys.argv[1])))
