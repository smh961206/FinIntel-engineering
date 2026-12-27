"""M1-14 单进程排空，使用 Procrastinate 的真实消费循环和内存队列。"""

from __future__ import annotations

import asyncio
import json
import signal
import socket
import sys
import tempfile
import time
from collections.abc import Callable, Iterable, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import UUID, uuid4

import pytest
from procrastinate import App
from procrastinate.testing import InMemoryConnector
from procrastinate.worker import Worker

from finintel.app_runtime import RuntimeContext
from finintel.entrypoints import worker, worker_control
from finintel.entrypoints.worker_control import WorkerControl, request
from finintel.runtime import worker as runtime_worker
from finintel.runtime.config import load_runtime_config
from finintel.runtime.queue import RUNTIME_JOB_NAME
from finintel.runtime.service import ClaimedAttempt, HeartbeatResult
from finintel.runtime.states import TaskControl, TaskState
from finintel.runtime.worker import ExecutionContext, ExecutionOutcome

OWNER = "a" * 32
OTHER = "b" * 32
DRAIN = ["drain", "--owner", OWNER, "--timeout", "3"]
RESUME = ["resume", "--owner", OWNER]


@pytest.fixture
def path() -> Iterator[Path]:
    # macOS 的默认测试临时目录可能超过 Unix 套接字长度限制。
    with tempfile.TemporaryDirectory(dir="/tmp") as folder:
        yield Path(folder) / "control.sock"


class BarrierQueue(InMemoryConnector):
    def __init__(self) -> None:
        super().__init__()
        self.fetching = asyncio.Event()
        self.deliver = asyncio.Event()
        self.unregistering = asyncio.Event()
        self.unregister = asyncio.Event()
        self.finished = asyncio.Event()

    async def finish_job_run(self, job_id: int, status: str, delete_job: bool) -> None:
        await super().finish_job_run(job_id, status, delete_job)
        self.finished.set()

    async def fetch_job_one(self, queues: Iterable[str] | None, worker_id: int) -> dict[str, Any]:
        self.fetching.set()
        await self.deliver.wait()
        return await super().fetch_job_one(queues, worker_id)

    async def unregister_worker_run(self, worker_id: int) -> None:
        self.unregistering.set()
        await self.unregister.wait()
        await super().unregister_worker_run(worker_id)


class Payment:
    def __init__(self) -> None:
        self.sent = asyncio.Event()
        self.confirmed = asyncio.Event()
        self.claims: list[ClaimedAttempt] = []

    async def execute(self, context: ExecutionContext) -> ExecutionOutcome:
        self.claims.append(context.claim)
        self.sent.set()
        await self.confirmed.wait()
        context.lease.check()
        return ExecutionOutcome(TaskState.SUCCESS, {"side_effect_state": "confirmed"})


@pytest.mark.parametrize("queue", ["batch_analysis", "realtime_analysis"])
def test_entrypoint_waits_for_fetch_payment_and_unregister(
    queue: str, path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        connector = BarrierQueue()
        app = App(connector=connector)
        config = load_runtime_config()
        monkeypatch.setattr(runtime_worker, "create_queue_app", lambda _: app)
        payment = Payment()
        wrapped = runtime_worker.build_runtime_worker(
            database=Mock(),
            queue_database_url="unused",
            config=config,
            handlers={"paid": payment},
            heartbeat_seconds=0.01,
        )

        async def claim(
            *, task_id: UUID, dispatch_generation: int, worker_id: str
        ) -> ClaimedAttempt:
            return ClaimedAttempt(
                task_id,
                uuid4(),
                1,
                1,
                dispatch_generation,
                worker_id,
                {"runtime_handler": "paid", "external_side_effects": True},
                0,
                queue,
            )

        runtime = wrapped.runtime
        renewed = asyncio.Event()

        async def heartbeat(*args: Any, **kwargs: Any) -> HeartbeatResult:
            renewed.set()
            return HeartbeatResult(True, TaskControl.NONE, "ok")

        completed = AsyncMock(return_value=SimpleNamespace(task=SimpleNamespace(state="SUCCESS")))
        monkeypatch.setattr(runtime, "claim", claim)
        monkeypatch.setattr(runtime, "heartbeat", heartbeat)
        monkeypatch.setattr(runtime, "get_task", AsyncMock(return_value=Mock()))
        monkeypatch.setattr(runtime, "complete_attempt", completed)

        async def submit() -> int:
            return await app.configure_task(RUNTIME_JOB_NAME, queue=queue).defer_async(
                task_id=str(uuid4()), dispatch_generation=1
            )

        first = await submit()
        second = await submit()
        context = Mock(close=AsyncMock())
        deployment = context.settings.deployment
        deployment.correction_pilot = deployment.reading_layout_pilot = None
        deployment.pro_authorized = deployment.asr_accounts = False
        deployment.analysis_pilot = None
        deployment.heartbeat_file = path.with_suffix(".health")
        deployment.config_dir = path.parent
        context.settings.runtime = SimpleNamespace(
            mode="fake", capture_enabled=False, paid_calls_enabled=False
        )
        maintenance = MagicMock()
        monkeypatch.setenv("FININTEL_WORKER_QUEUES", queue)
        monkeypatch.setenv("FININTEL_WORKER_CONCURRENCY", "1")
        monkeypatch.setenv("FININTEL_WORKER_MAINTENANCE", "0" if queue == "batch_analysis" else "1")
        monkeypatch.setattr(worker, "live_maintenance", maintenance)
        monkeypatch.setattr(RuntimeContext, "build", AsyncMock(return_value=context))
        monkeypatch.setattr(worker, "runtime_config_from_environment", lambda: config)
        monkeypatch.setattr(worker, "require_recovery_marker", AsyncMock())
        monkeypatch.setattr(worker, "queue_database_url", lambda _: "unused")
        monkeypatch.setattr(
            worker, "build_application_worker", AsyncMock(return_value=(wrapped, Mock()))
        )
        control = WorkerControl()
        serve = control.serve
        monkeypatch.setattr(control, "serve", lambda factory: serve(factory, path))
        monkeypatch.setattr(worker, "WorkerControl", lambda: control)
        loop = asyncio.get_running_loop()
        signals: dict[signal.Signals, Callable[[], None]] = {}
        monkeypatch.setattr(loop, "add_signal_handler", signals.__setitem__)
        monkeypatch.setattr(loop, "remove_signal_handler", signals.pop)

        pulse = asyncio.Event()

        async def short_sleep(_: int) -> None:
            pulse.set()
            await asyncio.sleep(0.01)

        monkeypatch.setattr(
            worker,
            "asyncio",
            Mock(wraps=asyncio, sleep=short_sleep, CancelledError=asyncio.CancelledError),
        )
        process = asyncio.create_task(worker.run_worker())
        fetching = asyncio.create_task(connector.fetching.wait())
        await asyncio.wait({process, fetching}, return_when=asyncio.FIRST_COMPLETED)
        if process.done():
            await process
            pytest.fail("消费者提前退出")
        assert maintenance.call_count == int(queue != "batch_analysis")
        running = {"state": "running", "owner": None, "worker_id": control.worker_id}
        assert await request(["status"], path) == (True, running)
        pending = asyncio.create_task(request(DRAIN, path))
        while (await request(["status"], path))[1]["state"] == "running":
            assert not pending.done()
        assert not pending.done()
        assert not (await request(DRAIN, path))[0]
        assert not (await request(["drain", "--owner", OTHER, "--timeout", "2"], path))[0]
        assert not (await request(RESUME, path))[0]
        connector.deliver.set()
        await payment.sent.wait()
        renewed.clear()
        await renewed.wait()
        pulse.clear()
        await pulse.wait()
        assert not pending.done()
        assert payment.claims[0].worker_id == control.worker_id
        assert not completed.called
        payment.confirmed.set()
        await connector.unregistering.wait()
        completed.assert_awaited_once()
        assert not pending.done()
        assert (await request(["status"], path))[1]["state"] == "draining"
        connector.unregister.set()
        drained = {"state": "drained", "owner": OWNER, "worker_id": control.worker_id}
        assert await pending == (True, drained)
        assert not connector.workers
        assert connector.jobs[first]["status"] == "succeeded"
        assert connector.jobs[second]["status"] == "todo"
        assert await request(["resume", "--owner", OTHER], path) == (False, drained)
        assert await request(["status"], path) == (True, drained)
        assert not process.done()
        assert not context.close.called
        pulse.clear()
        await pulse.wait()
        connector.finished.clear()
        assert await request(RESUME, path) == (True, running)
        assert await request(DRAIN, path) == (False, running)
        await connector.finished.wait()
        assert connector.jobs[second]["status"] == "succeeded"
        assert [c.worker_id for c in payment.claims] == [control.worker_id] * 2
        assert completed.await_count == 2
        signals[signal.SIGTERM]()
        await process
        context.close.assert_awaited_once()
        assert not connector.workers

    asyncio.run(asyncio.wait_for(scenario(), 6))


class HeldConsumer:
    """模拟慢收尾，stop 只停领。异常、超时和信号均不能越过收尾。"""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.stopping = asyncio.Event()
        self.finish = asyncio.Event()
        self.returned = asyncio.Event()

    async def run(self) -> None:
        self.started.set()
        await self.stopping.wait()
        await self.finish.wait()
        self.returned.set()

    def stop(self) -> None:
        self.stopping.set()


@pytest.mark.parametrize("interruption", ["timeout", "disconnect", "sigterm"])
def test_interruption_never_starts_two_consumers(path: Path, interruption: str) -> None:
    async def scenario() -> None:
        control = WorkerControl()
        old, new = HeldConsumer(), HeldConsumer()

        def factory(worker_id: str) -> HeldConsumer:
            assert worker_id == control.worker_id
            if not old.started.is_set():
                return old
            assert old.returned.is_set()
            assert not new.started.is_set()
            return new

        process = asyncio.create_task(control.serve(factory, path))
        await old.started.wait()
        if interruption == "disconnect":
            _, writer = await asyncio.open_unix_connection(path)
            writer.write(f"{time.monotonic_ns()} {' '.join(DRAIN)}\n".encode())
            await writer.drain()
            await old.stopping.wait()
            writer.close()
            await writer.wait_closed()
        else:
            pending = asyncio.create_task(request([*DRAIN[:-1], "1"], path))
            await old.stopping.wait()
            if interruption == "sigterm":
                control.terminate()
                control.terminate()
                with pytest.raises(asyncio.IncompleteReadError):
                    await pending
            else:
                ok, snapshot = await pending
                assert not ok
                assert snapshot["state"] == "draining"
                assert snapshot["owner"] == OWNER
        if interruption != "sigterm":
            assert not (await request(RESUME, path))[0]
            assert (await request(["status"], path))[1]["state"] == "draining"
        assert not new.started.is_set()
        assert not old.returned.is_set()
        old.finish.set()
        if interruption != "sigterm":
            await new.started.wait()
            assert await request(["status"], path) == (
                True,
                {"worker_id": control.worker_id, "state": "running", "owner": None},
            )
            assert not (await request(DRAIN, path))[0]
            assert not (await request(RESUME, path))[0]
            new.finish.set()
            control.terminate()
        await process
        assert old.returned.is_set()
        assert new.returned.is_set() == (interruption != "sigterm")

    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_held_drain_is_local_and_sigterm_does_not_restart(path: Path) -> None:
    async def scenario() -> None:
        previous = time.monotonic_ns()
        control, other = WorkerControl(), WorkerControl()
        first, second = HeldConsumer(), HeldConsumer()
        other_path = path.with_suffix(".other")
        factory = Mock(return_value=first)
        process = asyncio.create_task(control.serve(factory, path))
        peer = asyncio.create_task(other.serve(lambda _: second, other_path))
        await first.started.wait()
        await second.started.wait()
        assert other.worker_id != control.worker_id
        with pytest.raises(OSError, match="Address already in use"):
            await WorkerControl().serve(lambda _: second, path)
        reader, writer = await asyncio.open_unix_connection(path)
        writer.write(f"{previous} {' '.join(DRAIN)}\n".encode())
        await writer.drain()
        assert not await reader.read()
        writer.close()
        await writer.wait_closed()
        assert not first.stopping.is_set()
        first.finish.set()
        assert (await request(DRAIN, path))[0]
        assert (await request(["status"], other_path))[1]["state"] == "running"
        assert not (await request(RESUME, other_path))[0]
        assert not second.stopping.is_set()
        assert not (await request(DRAIN, path))[0]
        assert (await request(["status"], path))[1]["state"] == "drained"
        control.terminate()
        await process
        factory.assert_called_once_with(control.worker_id)
        second.finish.set()
        other.terminate()
        await peer

    asyncio.run(asyncio.wait_for(scenario(), 4))


@pytest.mark.parametrize("failure", ["fetch_timeout", "unregister", "unexpected_return"])
def test_unverifiable_shutdown_fails_closed(
    path: Path, failure: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        connector = BarrierQueue()
        app = App(connector=connector)
        control = WorkerControl()

        def factory(worker_id: str) -> Worker:
            return worker._QueueWorker(
                app,
                name=worker_id,
                install_signal_handlers=False,
                wait=failure != "unexpected_return",
            )

        if failure == "fetch_timeout":
            monkeypatch.setattr("procrastinate.worker.STOP_FETCH_JOB_TIMEOUT", 0.01)
        if failure == "unregister":
            monkeypatch.setattr(
                connector, "unregister_worker_run", AsyncMock(side_effect=RuntimeError("注销失败"))
            )
        async with app.open_async():
            process = asyncio.create_task(control.serve(factory, path))
            await connector.fetching.wait()
            if failure == "unexpected_return":
                connector.deliver.set()
                connector.unregister.set()
            else:
                pending = asyncio.create_task(request(DRAIN, path))
                if failure == "unregister":
                    while (await request(["status"], path))[1]["state"] == "running":
                        assert not pending.done()
                    connector.deliver.set()
                with pytest.raises(asyncio.IncompleteReadError):
                    await pending
            with pytest.raises(RuntimeError, match=r"抓取未确认|注销失败|异常停止"):
                await process

    asyncio.run(asyncio.wait_for(scenario(), 4))


@pytest.mark.parametrize(
    "args",
    [
        [],
        ["drain"],
        ["drain", "--owner", OWNER, "--timeout", "0"],
        ["drain", "--owner", OWNER, "--timeout", "1.5"],
        ["resume", "--owner", OWNER.upper()],
        ["resume", "--owner", "abc"],
        ["status", "--owner", OWNER],
    ],
)
def test_cli_rejects_invalid_arguments(
    args: list[str], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(sys, "argv", ["worker_control", *args])
    assert worker_control.main() != 0
    output = capsys.readouterr()
    assert len(output.out.splitlines()) == 1
    assert json.loads(output.out) == {"worker_id": None, "state": None, "owner": None}
    assert not output.err


def test_delayed_commands_cannot_cross_drain_or_resume(path: Path) -> None:
    async def scenario() -> None:
        control = WorkerControl()
        first, second = HeldConsumer(), HeldConsumer()
        factory = Mock(side_effect=[first, second])
        process = asyncio.create_task(control.serve(factory, path))
        await first.started.wait()

        async def delayed(issued: int, args: list[str]) -> None:
            reader, writer = await asyncio.open_unix_connection(path)
            writer.write(f"{issued} {' '.join(args)}\n".encode())
            await writer.drain()
            assert not await reader.read()
            writer.close()
            await writer.wait_closed()

        draining = asyncio.create_task(request(DRAIN, path))
        await first.stopping.wait()
        premature_resume = time.monotonic_ns()
        first.finish.set()
        assert (await draining)[0]
        await delayed(premature_resume, RESUME)
        assert (await request(["status"], path))[1]["state"] == "drained"
        previous_drain = time.monotonic_ns()
        assert (await request(RESUME, path))[0]
        await delayed(previous_drain, ["drain", "--owner", OTHER, "--timeout", "1"])
        assert not second.stopping.is_set()
        assert (await request(["status"], path))[1]["state"] == "running"
        second.finish.set()
        control.terminate()
        await process

    asyncio.run(asyncio.wait_for(scenario(), 4))


def test_cli_json_and_exit_codes_including_lost_response(
    path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def scenario() -> None:
        control = WorkerControl()
        first, second = HeldConsumer(), HeldConsumer()
        process = asyncio.create_task(control.serve(Mock(side_effect=[first, second]), path))
        await first.started.wait()
        monkeypatch.setattr(worker_control, "request", partial(request, path=path))

        async def cli(args: list[str], status: int, state: str | None, owner: str | None) -> None:
            monkeypatch.setattr(sys, "argv", ["worker_control", *args])
            assert await asyncio.to_thread(worker_control.main) == status
            output = capsys.readouterr()
            assert not output.err
            assert len(output.out.splitlines()) == 1
            assert json.loads(output.out) == {
                "worker_id": control.worker_id if state else None,
                "state": state,
                "owner": owner,
            }

        await cli(["status"], 0, "running", None)
        # 对端已确认，调用方未收到回执时只能按原 owner 查验并恢复。
        _, writer = await asyncio.open_unix_connection(path)
        writer.write(f"{time.monotonic_ns()} {' '.join(DRAIN)}\n".encode())
        await writer.drain()
        await first.stopping.wait()
        await cli(["status"], 0, "draining", OWNER)
        first.finish.set()
        while (await request(["status"], path))[1]["state"] != "drained":
            assert not process.done()
        writer.close()
        await writer.wait_closed()
        await cli(["status"], 0, "drained", OWNER)
        await cli(["resume", "--owner", OTHER], 1, "drained", OWNER)
        await cli(RESUME, 0, "running", None)
        second.finish.set()
        await cli(["drain", "--owner", OTHER, "--timeout", "2"], 0, "drained", OTHER)
        control.terminate()
        await process
        await cli(["status"], 1, None, None)

    asyncio.run(asyncio.wait_for(scenario(), 5))


def test_restart_reclaims_abandoned_socket_but_rejects_old_owner(path: Path) -> None:
    async def scenario() -> None:
        old, current = WorkerControl(), WorkerControl()
        first, second = HeldConsumer(), HeldConsumer()
        previous = asyncio.create_task(old.serve(lambda _: first, path))
        await first.started.wait()
        first.finish.set()
        assert (await request(DRAIN, path))[0]
        old.terminate()
        await previous
        # 模拟异常退出，内核已关闭监听端，但私有 tmpfs 上仍留有 socket 节点。
        with socket.socket(socket.AF_UNIX) as abandoned:
            abandoned.bind(str(path))
            abandoned.listen()

        factory = Mock(return_value=second)
        process = asyncio.create_task(current.serve(factory, path))
        ready = asyncio.create_task(second.started.wait())
        await asyncio.wait({process, ready}, return_when=asyncio.FIRST_COMPLETED)
        if process.done():
            await process
            pytest.fail("重启后未恢复控制通道")
        assert current.worker_id != old.worker_id
        assert not (await request(RESUME, path))[0]
        second.finish.set()
        ok, snapshot = await request(["drain", "--owner", OTHER, "--timeout", "2"], path)
        assert ok
        assert snapshot == {"worker_id": current.worker_id, "owner": OTHER, "state": "drained"}
        assert await request(RESUME, path) == (False, snapshot)
        assert await request(["status"], path) == (True, snapshot)
        current.terminate()
        await process
        factory.assert_called_once_with(current.worker_id)

    asyncio.run(asyncio.wait_for(scenario(), 4))


@pytest.mark.parametrize("kind", ["listening", "file", "symlink"])
def test_restart_does_not_replace_live_or_unexpected_path(path: Path, kind: str) -> None:
    with socket.socket(socket.AF_UNIX) as listener:
        if kind == "listening":
            listener.bind(str(path))
            listener.listen()
        elif kind == "symlink":
            path.symlink_to(path.with_suffix(".other"))
        else:
            path.write_text("保留")
        original = path.lstat()
        factory = Mock(side_effect=AssertionError("不应启动消费者"))
        with pytest.raises(OSError, match="Address already in use"):
            asyncio.run(WorkerControl().serve(factory, path))
        factory.assert_not_called()
        assert path.lstat().st_ino == original.st_ino
        if kind == "listening":
            with socket.socket(socket.AF_UNIX) as probe:
                probe.settimeout(1)
                probe.connect(str(path))
