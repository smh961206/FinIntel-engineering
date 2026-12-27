"""旧进程退出后的分章续接。合成输入、内存会话和临时文件，不启动业务入口。"""

import asyncio
import json
import os
import subprocess
import sys
from collections.abc import Awaitable, Callable
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest
import worker_bootstrap_check as bootstrap
from finintel.ai.models import AgentOutcomeKind
from finintel.db.models import TaskAttempt
from finintel.runtime.errors import LeaseExpired
from finintel.runtime.service import TaskRuntime
from finintel.runtime.states import TaskControl, TaskState
from finintel.timeline import summary_tasks
from finintel.timeline.coverage import Coverage
from finintel.timeline.summary_tasks import WORKFLOW, next_stage
from test_summary_stage_recovery import _chapter, _execution, _fixture, _publish, _task
from test_transcript_summary_plan import _jobs

SCRIPT = Path(__file__).resolve()
ROOT = SCRIPT.parents[1]
FIRST = "chapter_page:0"


def _validated(size: int) -> SimpleNamespace:
    return SimpleNamespace(
        kind=AgentOutcomeKind.VALIDATED,
        trace=SimpleNamespace(cost_unknown=False, simulated_cost=False, agent_run_id=uuid4()),
        output=_chapter([f"s{i + 1}" for i in range(size)]),
    )


async def _checkpoint(patch: pytest.MonkeyPatch) -> dict[str, object]:
    patch.setattr(summary_tasks, "MAX_PAGE_ANCHORS", 3)
    frozen = _fixture(5)
    plan = next_stage(_jobs(frozen.coverage)[0], frozen, None, [], settled=set())
    assert plan
    task = _task(plan, "RUNNING")
    task.control, task.dispatch_generation = TaskControl.NONE, 1
    stage, send, ctx = _execution(plan, task, None, patch)
    attempt = TaskAttempt(id=uuid4(), task_id=task.id, state="RUNNING", fence=1, worker_id="worker")
    claim = ctx.claim
    claim.attempt_id, claim.dispatch_generation, claim.fence = attempt.id, 1, 1
    # 真实工作流写入与权限检查。仅替代四次 SQL 读取及事务存储。
    db = AsyncMock()
    database = MagicMock()
    database.session_factory.return_value = db
    runtime = TaskRuntime(database, limits=MagicMock())
    db.scalar.side_effect = [task, attempt, 1, True] * 2 + [task, attempt, 1, False]
    ctx.runtime.begin_workflow_step = runtime.begin_workflow_step
    ctx.runtime.save_workflow_checkpoint = runtime.save_workflow_checkpoint

    async def fake_send(
        *args: object, before_send: Callable[[], Awaitable[None]], **kwargs: object
    ) -> SimpleNamespace:
        await before_send()
        return _validated(3)

    send.side_effect = fake_send
    await stage.execute()
    send.assert_awaited_once()
    assert db.commit.await_count == 2
    with pytest.raises(LeaseExpired):
        await runtime.save_workflow_checkpoint(claim, WORKFLOW, FIRST, {"output": {}})
    db.rollback.assert_awaited_once()
    # 仅保留已提交检查点，丢弃本次 execute 返回的下一请求，模拟尚未发布即退出。
    return dict(
        pid=os.getpid(),
        task_id=str(task.id),
        coverage=frozen.coverage.model_dump(mode="json"),
        inputs=task.input_manifest,
        manifest=task.result_manifest,
        key=task.idempotency_key,
    )


def test_replay_checkpoint_across_processes_does_not_authorize_cutover(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    paths = (ROOT / "backend/src", ROOT / "backend/tests", SCRIPT.parent)
    with TemporaryDirectory() as directory:
        subprocess.run(
            [sys.executable, "-B", "-P", "-s", str(SCRIPT), "--fixture-child"],
            env={
                "HOME": directory,
                "TMPDIR": directory,
                "PYTHONPATH": os.pathsep.join(map(str, paths)),
            },
            cwd=directory,
            stdin=subprocess.DEVNULL,
            check=True,
            timeout=30,
        )
        record = json.loads((Path(directory) / "checkpoint.json").read_bytes())
        assert record["pid"] != os.getpid()
        counts = Path(directory) / "counts"
        counts.write_text("0|0|0")
        counts.chmod(0o600)
        args = ["--service", "batch-worker-1", "--target", "b" * 64, "--counts", str(counts)]
        assert bootstrap.main(args) == 3
        report = json.loads(capsys.readouterr().out)
        assert report["status"] == "blocked"
        assert {"counts_invalid", "counts_missing", "inflight", "unsettled"}.isdisjoint(
            report["blockers"]
        )
        assert "control_missing" in report["blockers"]
        assert {"restart_unfenced", "exit_unverified", "handoff_unbound"} <= report[
            "missing_sources"
        ].keys()

    monkeypatch.setattr(summary_tasks, "MAX_PAGE_ANCHORS", 3)
    frozen = replace(_fixture(5), coverage=Coverage.model_validate(record["coverage"]))
    base = _jobs(frozen.coverage)[0]
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    first = _task(initial, "RUNNING")
    assert first.idempotency_key == record["key"]
    assert first.input_manifest == record["inputs"]
    first.id, first.result_manifest = UUID(record["task_id"]), record["manifest"]
    first.dispatch_generation = 2
    assert first.result_manifest["side_effect_state"] == "confirmed"
    saved = first.result_manifest["workflows"][WORKFLOW]["steps"][FIRST]
    stage, replay, _ = _execution(initial, first, None, monkeypatch)
    restored = asyncio.run(stage.execute())
    replay.assert_not_awaited()
    assert restored.state == TaskState.SUCCESS
    assert restored.result_manifest["next_request"] == "chapter_page:1"
    first.state, first.result_manifest = restored.state, restored.result_manifest
    following = next_stage(base, frozen, None, [first], settled=set())
    assert following
    assert following.draft.semantic_inputs["request_key"] == "chapter_page:1"
    second = _task(following, "RUNNING")
    stage, send, ctx = _execution(following, second, None, monkeypatch)
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    send.return_value = _validated(2)
    outcome = asyncio.run(stage.execute())
    send.assert_awaited_once()
    assert send.await_args
    assert set(send.await_args.args[0].input_version_ids) == {
        version
        for line in frozen.coverage.lines[3:]
        for version in (line.raw_version_id, line.corrected_version_id)
    }
    published = asyncio.run(_publish(outcome, second))
    assert published["source_runs"] == [saved["run_id"]]
    assert published["run_ids"] == [str(send.return_value.trace.agent_run_id)]


if __name__ == "__main__" and sys.argv[1:] == ["--fixture-child"]:
    with pytest.MonkeyPatch.context() as patch:
        record = asyncio.run(_checkpoint(patch))
    with Path("checkpoint.json").open("x") as output:
        json.dump(record, output)
