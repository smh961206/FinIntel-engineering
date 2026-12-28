"""M1-14 B7：只向本测试创建的旧版配置批消费者子进程发一次 SIGTERM。"""

import asyncio
import os
import signal
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path
from typing import Protocol

from procrastinate import App
from procrastinate.testing import InMemoryConnector
from procrastinate.worker import Worker


class Consumer(Protocol):
    # 3.12.0 未标注 run 的返回类型。
    async def run(self) -> None: ...


async def _consume(long_wait: bool) -> None:
    assert version("procrastinate") == "3.12.0"
    queue = InMemoryConnector()
    app = App(connector=queue)
    # 517d6130 的批消费者无控制套接字，无应用层排空超时。
    worker = Worker(
        app,
        queues=["batch_analysis"],
        name="worker",
        concurrency=1,
        install_signal_handlers=True,
        update_heartbeat_interval=10 if long_wait else 0.1,
    )
    calls: list[int] = []
    release = asyncio.Event()

    @app.task(queue="batch_analysis")
    async def fake(index: int) -> None:
        calls.append(index)
        print("inflight", flush=True)
        await release.wait()

    async with asyncio.timeout(55), app.open_async(), asyncio.TaskGroup() as group:
        first = await fake.defer_async(index=1)
        consumer: Consumer = worker
        running = group.create_task(consumer.run())
        try:
            async with asyncio.timeout(10):
                # 只读测试观察点，旧版对外没有此回执。
                await worker._stop_event.wait()
            loop = asyncio.get_running_loop()
            start = loop.time()
            owner = worker.worker_id
            assert owner is not None
            before = queue.workers[owner]
            second = await fake.defer_async(index=2)
            # 等待超时只检查状态，不能取消消费者或再次发送信号。
            done, _ = await asyncio.wait([running], timeout=31 if long_wait else 0.35)
            elapsed = loop.time() - start
            assert not done
            assert elapsed > (30 if long_wait else 0.3)
            assert queue.workers[owner] > before
            assert queue.jobs[first]["status"] == "doing"
            assert queue.jobs[second]["status"] == "todo"
        finally:
            release.set()
        await running
        assert calls == [1]
        assert queue.jobs[first]["status"] == "succeeded"
        assert queue.jobs[second]["status"] == "todo"
        assert not queue.workers
        queries = [name for name, _ in queue.queries]
        assert queries.count("fetch_job") == 1
        assert queries.count("unregister_worker") == 1
        print(f"wait={elapsed:.2f}s heartbeats={queries.count('update_heartbeat')}", flush=True)


def test_legacy_worker_one_sigterm(tmp_path: Path) -> None:
    mode = "long" if os.environ.get("M114_LONG_WAIT") == "1" else "short"
    with subprocess.Popen(
        [sys.executable, "-I", "-B", str(Path(__file__).resolve()), mode],
        cwd=tmp_path,
        env={"HOME": str(tmp_path), "TMPDIR": str(tmp_path)},
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        text=True,
    ) as child:
        assert child.stdout is not None
        assert child.stdout.readline() == "inflight\n"
        child.send_signal(signal.SIGTERM)
        output, _ = child.communicate()
        assert child.returncode == 0
        assert output.startswith("wait=")
        print(output, end="")


if __name__ == "__main__":
    asyncio.run(_consume(sys.argv[1] == "long"))
