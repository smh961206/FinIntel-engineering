"""M1-14 跨入口契约。用临时 Unix 套接字执行控制 CLI，用合成观测执行积压 CLI。

在合并后的快照运行 PYTHONPATH=backend/src:scripts python -m pytest -q 本文件。
所有外部进程均由 Simulation 接管，不启动 Docker、数据库或真实 Worker。
"""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys
import tempfile
from collections.abc import Iterator
from contextlib import redirect_stdout
from functools import partial
from io import StringIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
import worker_backlog as backlog
import worker_rollout as rollout
from finintel.entrypoints import worker_control
from test_worker_backlog import ASR, M, T, raw, snap, task
from test_worker_rollout import Simulation


class Consumer:
    def __init__(self) -> None:
        self.stopped = asyncio.Event()
        self.finish = asyncio.Event()
        self.finish.set()

    async def run(self) -> None:
        await self.stopped.wait()
        await self.finish.wait()

    def stop(self) -> None:
        self.stopped.set()


class Contract(Simulation):
    """复用发布测试的主机与 Compose 模拟。两个 CLI 的参数、状态机和输出均走真实实现。"""

    def __init__(self, root: Path, runner: asyncio.Runner, path: Path) -> None:
        super().__init__(root)
        self.runner = runner
        self.path = path
        self.samples: list[str] = []
        self.reports: list[dict[str, Any]] = []
        self.starts: list[str] = []
        self.replies: list[tuple[str, int, str, str | None]] = []
        self.lost: set[str] = set()
        self.runner.run(self.start_worker())
        self.original = self.server.worker_id

    async def start_worker(self) -> None:
        self.server = worker_control.WorkerControl()
        ready = asyncio.Event()

        def factory(worker_id: str) -> Consumer:
            self.starts.append(worker_id)
            self.consumer = Consumer()
            ready.set()
            return self.consumer

        self.process = asyncio.create_task(self.server.serve(factory, self.path))
        waiter = asyncio.create_task(ready.wait())
        await asyncio.wait([self.process, waiter], timeout=2, return_when=asyncio.FIRST_COMPLETED)
        if self.process.done():
            await self.process
            pytest.fail("模拟消费者提前退出")
        assert ready.is_set()

    def stop_worker(self) -> None:
        self.consumer.finish.set()
        self.server.terminate()
        self.runner.run(asyncio.wait_for(self.process, 2))

    def cli(self, *args: str) -> tuple[int, str]:
        # 客户端照常创建独立事件循环，服务端循环保留同一实例及其排空历史。
        with (
            patch.object(
                worker_control, "request", partial(worker_control.request, path=self.path)
            ),
            patch.object(sys, "argv", ["worker_control", *args]),
            redirect_stdout(StringIO()) as stdout,
        ):
            code = self.runner.run(asyncio.to_thread(worker_control.main))
        output = stdout.getvalue()
        assert len(output.splitlines()) == 1
        data = json.loads(output)
        assert data.keys() == {"worker_id", "state", "owner"}
        assert data["worker_id"] == self.server.worker_id
        assert re.fullmatch("worker-[0-9a-f]{32}", data["worker_id"])
        self.state, self.owner = data["state"], data["owner"]
        self.replies.append((args[0], code, self.state, self.owner))
        return code, output

    def control(self, cmd: tuple[str, ...]) -> tuple[int, str]:
        action = cmd[6]
        if action == "drain" and self.fault == "contended":
            assert self.cli("drain", "--owner", "c" * 32, "--timeout", "2")[0] == 0
        result = self.cli(*cmd[6:])
        if action in self.lost:
            # 控制进程已成功，模拟仅丢失向发布端传递的那一份回执。
            assert result[0] == 0
            self.lost.remove(action)
            return 0, ""
        return result

    def respond(self, cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        if cmd[:3] == (sys.executable, "-B", str(self.root / "scripts/worker_backlog.py")):
            mode = ("verify", "--baseline") if self.reports else ("snapshot", "--output")
            assert cmd[3:] == (*mode, str(self.pending / "baseline.json"))
            with redirect_stdout(StringIO()) as stdout:
                code = backlog.main(list(cmd[3:]))
            report = json.loads(stdout.getvalue())
            assert report["exit_code"] == code
            self.reports.append(report)
            return code, stdout.getvalue()
        if cmd[:3] == ("docker", "exec", "-i"):
            if stdin == rollout.CHECK:
                assert cmd[3] == self.before["db"]
                assert f"worker={self.original}" in cmd
                aborted = (self.pending / "decision.json").exists() and not self.changed
                assert self.state == ("running" if self.changed or aborted else "drained")
                return 0, self.counts
            assert cmd[3:5] == (self.before["db"][:12], "psql")
            assert "BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY" in stdin
            assert self.samples
            return 0, self.samples.pop(0)
        return super().respond(cmd, stdin)

    def compose(self, cmd: tuple[str, ...], stdin: str) -> tuple[int, str]:
        result = super().compose(cmd, stdin)
        if "up" in cmd:
            self.stop_worker()
            self.runner.run(self.start_worker())
        return result


@pytest.fixture
def harness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Contract]:
    # macOS 的用户临时目录可能超过 Unix 套接字的路径长度限制。
    with tempfile.TemporaryDirectory(dir="/tmp") as directory, asyncio.Runner() as runner:
        sim = Contract(tmp_path.resolve(), runner, Path(directory) / "ctl.sock")
        monkeypatch.setattr(rollout, "LOCK", sim.root / "deploy.lock")
        monkeypatch.setattr(subprocess, "run", sim.call)
        monkeypatch.delenv("DOCKER_HOST", raising=False)
        try:
            yield sim
        finally:
            sim.stop_worker()


def test_new_work_does_not_hide_unfinished_or_unverifiable_baseline(
    harness: Contract, capsys: pytest.CaptureFixture[str]
) -> None:
    sim = harness
    args = sim.preflight(capsys)
    verify = ["--service", sim.service, "--verify"]
    old = task(1)
    arrived = task(2, "SUCCESS", minute=1)
    sim.samples = [
        raw(snap(old)),
        raw(snap(task(1, "RUNNING", dispatch_generation=1, updated_us=T + M), arrived, minute=2)),
        "invalid-observation",
        raw(snap(arrived, total=2, minute=3)),
        raw(
            snap(task(1, "SUCCESS", dispatch_generation=1, updated_us=T + 3 * M), arrived, minute=4)
        ),
    ]
    assert rollout.main(args) == 2
    baseline = sim.pending / "baseline.json"
    frozen = baseline.read_bytes()
    assert backlog.load(baseline).tasks == [old]
    assert sim.starts == [sim.original, sim.server.worker_id]
    assert sim.original != sim.server.worker_id
    assert sim.replies[-1] == ("status", 0, "running", None)
    progress = sim.reports[-1]
    assert progress["old"]["unfinished"] == 1
    assert progress["new"]["success"] == 1
    assert progress["stages"][ASR]["redispatched_old"] == 1
    for failure in ("observation_unavailable", "missing_tasks"):
        assert rollout.main(verify) == 3
        assert failure in sim.reports[-1]["alerts"]
        assert baseline.read_bytes() == frozen
        assert rollout.main(["--service", "worker", *args[2:]]) == 3
    assert rollout.main(verify) == 0
    assert [r["status"] for r in sim.reports] == [
        "snapshot",
        "catching_up",
        "indeterminate",
        "abnormal",
        "complete",
    ]
    assert all(r["media_coverage_verified"] is False for r in sim.reports if "scope" in r)
    assert not sim.pending.exists()
    assert sim.actions == ["snapshot", "drain", "up", "verify", "verify", "verify", "verify"]


def test_no_drain_without_observation(
    harness: Contract, capsys: pytest.CaptureFixture[str]
) -> None:
    sim = harness
    sim.samples = ["{}"]
    assert rollout.main(sim.preflight(capsys)) == 3
    assert sim.reports[0]["status"] == "indeterminate"
    assert sim.actions == ["snapshot"]
    assert sim.starts == [sim.original]


@pytest.mark.parametrize("drop_resume", [False, True])
def test_lost_receipts_restore_same_worker_once_and_retire_owner(
    harness: Contract, capsys: pytest.CaptureFixture[str], drop_resume: bool
) -> None:
    sim = harness
    sim.samples = [raw(snap(task(1)))]
    sim.lost = {"drain", "resume"} if drop_resume else {"drain"}
    assert rollout.main(sim.preflight(capsys)) == 3
    assert not sim.lost
    assert sim.actions == ["snapshot", "drain", "resume"]
    drain, resume = [cmd for cmd in sim.commands if cmd[6:7] in (("drain",), ("resume",))]
    owner = drain[8]
    assert re.fullmatch("[0-9a-f]{32}", owner)
    assert drain[6:] == ("drain", "--owner", owner, "--timeout", "12")
    assert resume[6:] == ("resume", "--owner", owner)
    assert sim.replies[-4:] == [
        ("drain", 0, "drained", owner),
        ("status", 0, "drained", owner),
        ("resume", 0, "running", None),
        ("status", 0, "running", None),
    ]
    assert sim.starts == [sim.original, sim.original]
    assert not sim.pending.exists()
    assert sim.cli(*drain[6:])[0] == 1
    assert sim.cli(*resume[6:])[0] == 1
    assert sim.replies[-1] == ("resume", 1, "running", None)


def test_other_owner_wins_between_preflight_and_drain(
    harness: Contract, capsys: pytest.CaptureFixture[str]
) -> None:
    sim = harness
    sim.fault = "contended"
    sim.samples = [raw(snap())]
    assert rollout.main(sim.preflight(capsys)) == 3
    assert sim.actions == ["snapshot", "drain"]
    assert sim.replies[-2:] == [
        ("drain", 1, "drained", "c" * 32),
        ("status", 0, "drained", "c" * 32),
    ]
    assert sim.starts == [sim.original]
    assert sim.pending.exists()


def test_drain_timeout_blocks_rollout_until_consumer_can_finish(
    harness: Contract, capsys: pytest.CaptureFixture[str]
) -> None:
    sim = harness
    args = sim.preflight(capsys)
    args[args.index("--timeout") + 1] = "1"
    sim.samples = [raw(snap(task(1))), raw(snap(task(1, "SUCCESS", updated_us=T + M), minute=2))]
    verify = ["--service", sim.service, "--verify-aborted"]
    old = sim.consumer
    old.finish.clear()
    assert rollout.main(args) == 3
    assert old.stopped.is_set()
    assert sim.starts == [sim.original]
    owner = sim.owner
    assert owner is not None
    assert ("drain", 1, "draining", owner) in sim.replies
    assert rollout.main(verify) == 3
    before_finish = sim.replies[-1]
    assert before_finish == ("status", 0, "draining", owner)
    assert not sim.changed
    # 超时尚在收尾时控制端拒绝提前恢复。收尾一结束自行续接，不需要再次发令。
    old.finish.set()
    assert sim.cli("status")[0] == 0
    assert sim.replies[-1] == ("status", 0, "running", None)
    assert sim.starts == [sim.original, sim.original]
    assert sim.pending.exists()
    assert rollout.main(args) == 3
    assert sim.actions.count("drain") == 1
    capsys.readouterr()
    assert rollout.main(verify) == 0
    assert json.loads(capsys.readouterr().out)["state"] == "aborted_verified"
    assert sim.actions == ["snapshot", "drain", "verify"]
    assert not sim.pending.exists()


def test_late_unknown_cost_keeps_successful_task_unverified(
    harness: Contract, capsys: pytest.CaptureFixture[str]
) -> None:
    sim = harness
    sim.samples = [
        raw(snap(task(1))),
        raw(snap(task(1, "SUCCESS", updated_us=T + M, unknown=1), minute=2)),
        raw(snap(task(1, "SUCCESS", updated_us=T + M), minute=3)),
    ]
    assert rollout.main(sim.preflight(capsys)) == 3
    report = sim.reports[-1]
    assert report["old"]["success"] == 1
    assert "reconciliation_required" in report["alerts"]
    assert sim.pending.exists()
    assert rollout.main(["--service", sim.service, "--verify"]) == 0
    assert sim.actions == ["snapshot", "drain", "up", "verify", "verify"]
    assert not sim.pending.exists()
