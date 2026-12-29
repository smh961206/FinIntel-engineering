"""多进程确认不能用最后写入的共享标记代替。"""

import asyncio

from finintel.ai.worker_versions import progress
from finintel.entrypoints.worker_control import WorkerControl


def test_fleet_requires_agreement() -> None:
    workers: dict[str, dict[str, object]] = {
        "main": {"batch": False, "credential": 2, "deepseek.pro": 1}
    }
    assert progress(workers, "credential", 2, 2)[0] is None
    assert progress(workers, "deepseek.pro", 1, 1)[0] == 1
    workers["a"] = {"batch": True, "credential": 2}
    workers["b"] = {"batch": True, "credential": 1, "phase": "busy"}
    assert progress(workers, "credential", 2, 2) == (None, "2/3 台已加载 V2，等待在途任务完成")
    workers["b"].update(credential=2, phase="switching")
    assert progress(workers, "credential", 2, 2)[0] is None
    workers["b"]["phase"] = "running"
    assert progress(workers, "credential", 2, 2)[0] == 2
    assert progress(workers, "credential", 2, 1)[0] is None


def test_normal_drain_for_reload() -> None:
    async def exercise() -> None:
        control = WorkerControl()
        started = asyncio.Event()
        stopped = asyncio.Event()
        finish = asyncio.Event()

        class Consumer:
            async def run(self) -> None:
                started.set()
                await finish.wait()

            def stop(self) -> None:
                stopped.set()

        assert not control.reload_when_drained()
        task = asyncio.create_task(control.run(lambda _: Consumer()))
        await started.wait()
        assert control.reload_when_drained()
        assert stopped.is_set()
        assert not task.done()
        assert not control.reload_when_drained()
        finish.set()
        await task
        assert control.reloading

    asyncio.run(exercise())
