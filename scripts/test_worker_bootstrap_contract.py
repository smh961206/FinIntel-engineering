"""复现旧 Worker 首次切换的反例。只用内存队列，不安装信号、不启业务服务。"""

import asyncio
from collections.abc import Iterable
from typing import Any, Protocol
from unittest.mock import patch

import pytest
from procrastinate import App, JobContext, signals
from procrastinate.testing import InMemoryConnector
from procrastinate.worker import Worker


class QueueWorker(Protocol):
    """3.12.0 的 run 和 stop 没有返回类型标注。"""

    async def run(self) -> None: ...
    def stop(self) -> None: ...


class PendingFetch(InMemoryConnector):
    """固定取单中的两个时点，避免依赖轮询或墙钟时间。"""

    def __init__(self, *, selected: bool) -> None:
        super().__init__()
        self.selected = selected
        self.pending = asyncio.Event()
        self.resume = asyncio.Event()

    async def fetch_job_one(self, queues: Iterable[str] | None, worker_id: int) -> dict[str, Any]:
        row = await super().fetch_job_one(queues, worker_id) if self.selected else None
        self.pending.set()
        await self.resume.wait()
        return row if row is not None else await super().fetch_job_one(queues, worker_id)


@pytest.mark.parametrize("selected", [False, True], ids=["before-select", "after-select"])
def test_fetch_can_start_handler_after_stop(selected: bool) -> None:
    async def scenario() -> None:
        queue = PendingFetch(selected=selected)
        app = App(connector=queue)
        worker: QueueWorker = Worker(app, install_signal_handlers=False)
        started = asyncio.Event()
        finish = asyncio.Event()
        calls: list[int] = []

        @app.task()
        async def handle(sequence: int) -> None:
            calls.append(sequence)
            started.set()
            await finish.wait()

        async with asyncio.timeout(5), app.open_async(), asyncio.TaskGroup() as group:
            if selected:
                await handle.defer_async(sequence=1)
            running = group.create_task(worker.run())
            try:
                await queue.pending.wait()
                if selected:
                    assert [row["status"] for row in queue.jobs.values()] == ["doing"]
                else:
                    assert not queue.jobs
                assert not calls
                worker.stop()
                if not selected:
                    await handle.defer_async(sequence=1)
                await handle.defer_async(sequence=2)
                queue.resume.set()
                await started.wait()
                assert not running.done()
                assert calls == [1]
            finally:
                queue.resume.set()
                finish.set()
            await running
            assert [row["status"] for row in queue.jobs.values()] == ["succeeded", "todo"]
            assert not queue.workers

    asyncio.run(scenario())


def test_stop_before_run_does_not_survive_startup() -> None:
    async def scenario() -> None:
        queue = InMemoryConnector()
        app = App(connector=queue)
        worker: QueueWorker = Worker(app, wait=False, install_signal_handlers=False)

        @app.task()
        async def handle() -> None:
            pass

        async with asyncio.timeout(5), app.open_async():
            job = await handle.defer_async()
            worker.stop()
            await worker.run()
            assert queue.jobs[job]["status"] == "succeeded"

    asyncio.run(scenario())


def test_same_name_is_not_an_instance_identifier() -> None:
    async def scenario() -> None:
        queue = InMemoryConnector()
        app = App(connector=queue)
        started = asyncio.Event()
        finish = asyncio.Event()
        observed: dict[int | None, str | None] = {}

        @app.task(queue="batch_analysis", pass_context=True)
        async def handle(context: JobContext) -> None:
            observed[context.job.worker_id] = context.worker_name
            if len(observed) == 2:
                started.set()
            await finish.wait()

        async with asyncio.timeout(5), app.open_async(), asyncio.TaskGroup() as group:
            for _ in range(2):
                await handle.defer_async()
            workers: list[QueueWorker] = [
                Worker(app, queues=["batch_analysis"], name="worker", install_signal_handlers=False)
                for _ in range(2)
            ]
            for worker in workers:
                group.create_task(worker.run())
            try:
                await started.wait()
                assert set(observed) == set(queue.workers)
                assert list(observed.values()) == ["worker", "worker"]
            finally:
                for worker in workers:
                    worker.stop()
                finish.set()
        assert [row["status"] for row in queue.jobs.values()] == ["succeeded"] * 2

    asyncio.run(scenario())


def test_first_signal_restores_previous_handlers_before_stop() -> None:
    events: list[str] = []
    with (
        patch.object(signals, "install") as install,
        patch.object(signals, "uninstall", side_effect=lambda **_: events.append("restore")),
        signals.on_stop(lambda: events.append("stop")),
    ):
        install.call_args.kwargs["handler"]()
        assert events == ["restore", "stop"]
    assert events == ["restore", "stop"]


def test_unregister_can_leave_doing_job_without_owner() -> None:
    async def scenario() -> None:
        queue = InMemoryConnector()
        app = App(connector=queue)
        manager = app.job_manager

        async with asyncio.timeout(5), app.open_async():
            job_id = await app.configure_task(
                "bootstrap.probe", queue="batch_analysis"
            ).defer_async()
            owner = await manager.register_worker()
            job = await manager.fetch_job(queues=["batch_analysis"], worker_id=owner)
            assert job is not None
            assert job.id == job_id
            await manager.unregister_worker(owner)
            assert queue.jobs[job_id]["worker_id"] is None
            assert queue.jobs[job_id]["status"] == "doing"

            # 新进程即使监听同一队列，也取不到遗留的 doing。
            replacement = await manager.register_worker()
            assert await manager.fetch_job(queues=["batch_analysis"], worker_id=replacement) is None
            await manager.unregister_worker(replacement)

    asyncio.run(scenario())
