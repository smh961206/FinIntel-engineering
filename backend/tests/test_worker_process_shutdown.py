"""M1-14：仅向本测试创建的临时 Worker 子进程发送真实 SIGTERM。"""

from __future__ import annotations

import asyncio
import os
import signal
import sys
import tempfile
import time
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

import pytest

from finintel.entrypoints.worker_control import WorkerControl, request

SCRIPT = Path(__file__).resolve()
OWNER = "c" * 32
SOCKET = "control.sock"
HEARTBEAT = "heartbeat.json"


async def _child(case: str) -> None:
    """保留正式入口、信号注册、Procrastinate 消费循环和控制套接字。"""
    from procrastinate import App
    from procrastinate.testing import InMemoryConnector

    from finintel.app_runtime import RuntimeContext
    from finintel.entrypoints import worker

    blocked = ""

    async def barrier(stage: str) -> None:
        nonlocal blocked
        blocked = stage
        print(stage, flush=True)
        release = await asyncio.to_thread(sys.stdin.readline)
        assert release == "continue\n"
        blocked = ""

    class ObservedControl(WorkerControl):
        def terminate(self) -> None:
            super().terminate()
            # run 自身的 finally 也调用 terminate，只有阻塞期间才回报信号。
            if blocked:
                print(f"stopping:{blocked}", flush=True)

    class Queue(InMemoryConnector):
        async def unregister_worker_run(self, worker_id: int) -> None:
            if case == "unregister":
                await barrier("unregister")
            await super().unregister_worker_run(worker_id)

    queue = os.environ["FININTEL_WORKER_QUEUES"]
    connector = Queue()
    app = App(connector=connector)
    started: list[int] = []
    finished: list[int] = []

    @app.task(name="fake.shutdown", queue=queue)
    async def fake(index: int) -> None:
        started.append(index)
        if index == 1:
            await barrier("inflight")
        finished.append(index)

    first = await fake.defer_async(index=1)
    second = await fake.defer_async(index=2)

    async def close() -> None:
        if case == "inflight":
            await barrier("cleanup")

    async def bootstrap(_role: object) -> Mock:
        if case == "bootstrap":
            await barrier("bootstrap")
        return context

    register = app.job_manager.register_worker

    async def register_worker() -> int:
        if case == "register":
            await barrier("register")
        return await register()

    context = Mock(close=AsyncMock(side_effect=close))
    context.settings.runtime = SimpleNamespace(
        mode="fake", capture_enabled=False, paid_calls_enabled=False
    )
    deployment = context.settings.deployment
    deployment.correction_pilot = deployment.reading_layout_pilot = deployment.analysis_pilot = None
    deployment.pro_authorized = deployment.asr_accounts = False
    deployment.config_dir = Path.cwd()
    deployment.heartbeat_file = Path(HEARTBEAT)
    config = Mock()
    config.queues.queues = {queue: SimpleNamespace(concurrency=1)}
    config.queues.limits.heartbeat_seconds = 0.1
    control = ObservedControl()
    build = AsyncMock(return_value=(Mock(app=app), Mock()))
    with (
        patch.object(RuntimeContext, "build", bootstrap),
        patch.object(app.job_manager, "register_worker", register_worker),
        patch.object(worker, "require_recovery_marker", AsyncMock()),
        patch.object(worker, "runtime_config_from_environment", return_value=config),
        patch.object(worker, "queue_database_url", return_value="unused"),
        patch.object(worker, "live_maintenance", MagicMock()),
        patch.object(worker, "build_application_worker", build),
        patch.object(worker, "WorkerControl", return_value=control),
        patch.object(control, "serve", partial(control.serve, path=Path(SOCKET))),
    ):
        await asyncio.wait_for(worker.run_worker(), 12)

    context.close.assert_awaited_once()
    startup = case in {"bootstrap", "register"}
    if case == "bootstrap":
        build.assert_not_called()
    assert started == ([] if startup else [1])
    assert finished == started
    assert connector.jobs[first]["status"] == ("todo" if startup else "succeeded")
    assert connector.jobs[second]["status"] == "todo"
    assert not connector.workers
    queries = [name for name, _ in connector.queries]
    assert queries.count("register_worker") == int(case != "bootstrap")
    assert queries.count("unregister_worker") == int(case != "bootstrap")
    assert queries.count("fetch_job") == int(not startup)
    print("closed", flush=True)


async def _exercise(directory: Path, case: str, queue: str) -> None:
    # 显式构造环境，隔离本机配置、凭据、临时文件和控制路径。
    process = await asyncio.create_subprocess_exec(
        sys.executable,
        "-B",
        "-P",
        "-s",
        str(SCRIPT),
        "--child",
        case,
        cwd=directory,
        env={
            "HOME": str(directory),
            "TMPDIR": str(directory),
            "PYTHONPATH": str(SCRIPT.parents[1] / "src"),
            "FININTEL_WORKER_QUEUES": queue,
            "FININTEL_WORKER_CONCURRENCY": "1",
            "FININTEL_WORKER_MAINTENANCE": "0" if queue == "batch_analysis" else "1",
        },
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    stdin, stdout = process.stdin, process.stdout
    assert stdin is not None
    assert stdout is not None
    path = directory / SOCKET

    async def expect(stage: str) -> None:
        observed = await stdout.readline()
        assert observed == f"{stage}\n".encode(), observed.decode(errors="replace")

    async def signal_while_blocked(stage: str) -> None:
        assert process.returncode is None
        process.send_signal(signal.SIGTERM)
        await expect(f"stopping:{stage}")
        # 调用侧等待过期不应终止子进程或跳过收尾。
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(process.wait(), 0.05)
        assert process.returncode is None

    try:
        async with asyncio.timeout(20):
            startup = case in {"bootstrap", "register"}
            await expect(case if startup else "inflight")
            if case != "bootstrap":
                ok, running = await request(["status"], path)
                assert ok
                assert running["state"] == "running"
                assert running["owner"] is None
            if startup:
                await signal_while_blocked(case)
                stdin.write(b"continue\n")
            elif case == "inflight":
                await signal_while_blocked("inflight")
                stdin.write(b"continue\n")
                await expect("cleanup")
                await signal_while_blocked("cleanup")
                stdin.write(b"continue\n")
            elif case == "timeout":
                started = time.monotonic()
                async with asyncio.timeout(4):
                    ok, snapshot = await request(
                        ["drain", "--owner", OWNER, "--timeout", "1"], path
                    )
                # 留出事件循环计时精度的余量，立即拒绝不能算作等待超时。
                assert time.monotonic() - started >= 0.95
                assert not ok
                assert snapshot == {**running, "state": "draining", "owner": OWNER}
                assert await request(["status"], path) == (True, snapshot)
                await signal_while_blocked("inflight")
                stdin.write(b"continue\n")
            else:
                drain = asyncio.create_task(
                    request(["drain", "--owner", OWNER, "--timeout", "5"], path)
                )
                while (await request(["status"], path))[1]["state"] == "running":
                    assert not drain.done()
                stdin.write(b"continue\n")
                if case == "unregister":
                    await expect("unregister")
                    await signal_while_blocked("unregister")
                    with pytest.raises(asyncio.IncompleteReadError):
                        await drain
                    stdin.write(b"continue\n")
                else:
                    assert await drain == (True, {**running, "state": "drained", "owner": OWNER})
                    assert process.returncode is None
                    process.send_signal(signal.SIGTERM)
            await expect("closed")
            assert await asyncio.wait_for(process.wait(), 5) == 0
            assert not await stdout.read()
    finally:
        stdin.close()
        if process.returncode is None:
            await asyncio.wait_for(process.wait(), 16)


@pytest.mark.skipif(os.name != "posix", reason="需要 POSIX 信号和 Unix 套接字")
@pytest.mark.parametrize(
    ("case", "queue"),
    [
        ("bootstrap", "realtime_analysis"),
        ("register", "batch_analysis"),
        ("inflight", "realtime_analysis"),
        ("drained", "batch_analysis"),
        ("unregister", "realtime_analysis"),
        ("timeout", "batch_analysis"),
    ],
)
def test_sigterm_waits_for_cleanup_without_restarting(case: str, queue: str) -> None:
    # 保持 macOS Unix 套接字路径足够短。
    with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
        directory = Path(tmp)
        asyncio.run(_exercise(directory, case, queue))
        assert not (directory / SOCKET).exists()
        assert not (directory / HEARTBEAT).exists()


if __name__ == "__main__" and sys.argv[1:2] == ["--child"]:
    asyncio.run(_child(sys.argv[2]))
