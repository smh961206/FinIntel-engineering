"""M1-14 排空、失租和跨尝试费用的交叉故障。仅用内存数据及合成回执。"""

import asyncio
import time
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy import create_engine

from finintel.db import local_retry
from finintel.db.models import AgentRun, Task, TaskAttempt
from finintel.entrypoints.worker_control import Command, WorkerControl
from finintel.runtime.config import load_runtime_config
from finintel.runtime.errors import InvalidTaskInput, LeaseExpired, StaleFence
from finintel.runtime.service import (
    UNKNOWN_SIDE_EFFECT_REASON,
    ClaimedAttempt,
    HeartbeatResult,
    TaskRuntime,
)
from finintel.runtime.states import AttemptState, TaskControl, TaskState
from finintel.runtime.worker import ExecutionOutcome, TaskHandler, TaskWorker
from finintel.timeline import summary_tasks
from finintel.timeline.summary_tasks import WORKFLOW, chapter_excerpt, next_stage, pack_pages
from test_summary_stage_recovery import _execution, _fixture, _task
from test_transcript_summary_plan import _jobs
from test_worker_charge_resume import _database


@pytest.mark.parametrize(
    "name", ["live.analysis", "transcript.reading_layout", "live_correct_real"]
)
@pytest.mark.parametrize("revoked", [False, True])
def test_drain_during_publication_backoff(
    name: str, revoked: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """模型已返回，首次本地发布冲突。排空期间由心跳决定能否再进发布事务。"""

    limits = load_runtime_config(Path(__file__).resolve().parents[2]).queues.limits

    async def scenario() -> None:
        control = WorkerControl()
        stopped, retrying, heartbeat_seen = asyncio.Event(), asyncio.Event(), asyncio.Event()
        runtime = MagicMock(spec=TaskRuntime)
        manifest: dict[str, object] = {"runtime_handler": name, "external_side_effects": True}
        claim = ClaimedAttempt(
            uuid4(), uuid4(), 1, 1, 1, control.worker_id, manifest, 0, "realtime_analysis"
        )
        runtime.claim.return_value = claim
        runtime.get_task.return_value.task.kind = name
        success = SimpleNamespace(task=SimpleNamespace(state=TaskState.SUCCESS))
        runtime.complete_attempt.side_effect = [local_retry.TextInFlight(), success]
        handler = Mock(spec=TaskHandler)
        outcome = ExecutionOutcome(
            TaskState.SUCCESS, {"side_effect_state": "confirmed"}, AsyncMock()
        )
        handler.execute.return_value = outcome
        worker = TaskWorker(
            runtime,
            limits=limits,
            handlers={name: handler},
        )

        async def heartbeat(owner: ClaimedAttempt, *, lease_seconds: float) -> HeartbeatResult:
            assert owner == claim
            assert lease_seconds > 0
            await stopped.wait()
            heartbeat_seen.set()
            reason = "lease_expired" if revoked else "ok"
            return HeartbeatResult(not revoked, TaskControl.NONE, reason)

        async def backoff(delay: float) -> None:
            assert delay > 0
            retrying.set()
            await heartbeat_seen.wait()
            assert not control.accepting()
            assert not control.is_closing()
            assert not control.reload_when_drained()
            if revoked:
                await handler.execute.await_args.args[0].lease.revoked.wait()

        # 只替换发布重试的等待点，保留真实心跳、排空和本地重试逻辑。
        runtime.heartbeat.side_effect = heartbeat
        monkeypatch.setattr(local_retry, "asyncio", SimpleNamespace(sleep=backoff))
        results: list[str] = []

        class Consumer:
            def stop(self) -> None:
                stopped.set()

            async def run(self) -> None:
                result = await worker.execute(
                    task_id=claim.task_id, dispatch_generation=1, worker_id=control.worker_id
                )
                results.append(result)

        async with asyncio.timeout(5), asyncio.TaskGroup() as group:
            process = group.create_task(control.run(lambda _: Consumer()))
            try:
                await retrying.wait()
                assert control.accepting()
                drain = Command("drain", "a" * 32, 4)
                assert await control._apply(drain, time.monotonic() + 4, asyncio.StreamReader())
                assert not process.done()
                assert not control.accepting()
                assert results == ["stale_result_rejected" if revoked else "completed:SUCCESS"]
            finally:
                control.terminate()

        runtime.claim.assert_awaited_once()
        handler.execute.assert_awaited_once()
        runtime.fail_attempt.assert_not_awaited()
        runtime.cancel_superseded.assert_not_awaited()
        assert runtime.complete_attempt.await_count == (1 if revoked else 2)
        for attempt in runtime.complete_attempt.await_args_list:
            assert attempt.args == (claim,)
            assert attempt.kwargs["publish"] is outcome.publish
            assert attempt.kwargs["result_manifest"] == {"side_effect_state": "confirmed"}

    asyncio.run(scenario())


@pytest.mark.parametrize("state", ["reserved", "submitted", "unknown"])
@pytest.mark.parametrize("via_tool", [False, True])
def test_redelivery_cannot_hide_old_reservation(
    state: str, via_tool: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """最新尝试已有对账凭据，旧尝试仍有未决预留。直接调用和工具调用均须阻断。"""
    database, db = _database()
    limits = load_runtime_config(Path(__file__).resolve().parents[2]).queues.limits
    runtime = TaskRuntime(database, limits=limits)
    receipt = uuid4()
    approval = "resend_ledger_id" if via_tool else "asr_resend_ledger_id"
    task = Task(
        id=uuid4(),
        kind="live.summary" if via_tool else "live_segment.asr",
        state=TaskState.QUEUED,
        control=TaskControl.NONE,
        dispatch_generation=3,
        result_manifest={"recovery": {"side_effect_state": "unknown"}, approval: str(receipt)},
    )
    original = deepcopy(task.result_manifest)
    monkeypatch.setattr(runtime, "_lock_task", AsyncMock(return_value=task))
    worker = TaskWorker(runtime, limits=limits)
    engine = create_engine("sqlite://")
    with engine.connect() as conn:
        sql = conn.exec_driver_sql
        sql("ATTACH DATABASE ':memory:' AS finintel")
        sql("CREATE TABLE finintel.task_attempts (id TEXT, task_id TEXT, attempt_no INT)")
        sql("CREATE TABLE finintel.agent_runs (id TEXT, task_attempt_id TEXT)")
        sql("CREATE TABLE finintel.tool_calls (id TEXT, agent_run_id TEXT)")
        sql("CREATE TABLE finintel.usage_ledger (id TEXT, reservation_id TEXT, quality TEXT)")
        sql(
            "CREATE TABLE finintel.usage_reservations "
            "(id TEXT, agent_run_id TEXT, tool_call_id TEXT, state TEXT)"
        )
        sql(
            "INSERT INTO finintel.task_attempts VALUES ('old',?,1),('new',?,2),('other',?,3)",
            (task.id.hex, task.id.hex, uuid4().hex),
        )
        sql("INSERT INTO finintel.agent_runs VALUES ('a','old'),('b','new'),('c','other')")
        sql("INSERT INTO finintel.tool_calls VALUES ('tool','a')")
        sql("INSERT INTO finintel.usage_ledger VALUES (?,'latest','reconciled')", (receipt.hex,))
        sql(
            "INSERT INTO finintel.usage_reservations VALUES "
            "('latest','b',NULL,'settled'),('outside','c',NULL,'unknown')"
        )
        db.scalar.side_effect = conn.scalar
        # 无关任务的未知费用不阻塞当前任务。随后加入同一任务旧尝试的未决费用。
        assert not asyncio.run(runtime.reconciliation_required(db, task))
        sql(
            "INSERT INTO finintel.usage_reservations VALUES ('first',?,?,?)",
            (None, "tool", state) if via_tool else ("a", None, state),
        )
        for generation in (2, 3, 3):
            result = asyncio.run(
                worker.execute(task_id=task.id, dispatch_generation=generation, worker_id="new")
            )
            reason = "stale_generation" if generation == 2 else UNKNOWN_SIDE_EFFECT_REASON
            assert result == f"noop:{reason}"
        assert sql("SELECT count(*) FROM finintel.usage_ledger").scalar_one() == 1
        pending = sql("SELECT state FROM finintel.usage_reservations WHERE id='first'")
        assert pending.scalar_one() == state
    engine.dispose()
    assert task.result_manifest == original
    assert task.state == TaskState.QUEUED
    assert task.dispatch_generation == 3
    db.execute.assert_not_awaited()
    db.commit.assert_not_awaited()


@pytest.mark.parametrize("fault", ["none", "pending", "duplicate", "truncated", "expired", "newer"])
def test_checkpoint_requires_both_receipts_and_current_lease(
    fault: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """首次输出截断、修复轮完成。按请求顺序核对两笔费用，写断点前再核一次租约。"""
    monkeypatch.setattr(summary_tasks, "MAX_PAGE_ANCHORS", 3)
    frozen = _fixture(5)
    plan = next_stage(_jobs(frozen.coverage)[0], frozen, None, [], settled=set())
    assert plan
    task = _task(plan, "RUNNING")
    task.control = TaskControl.NONE
    task.dispatch_generation = 1
    key = "chapter_page:0"
    task.result_manifest = {
        "side_effect_state": "submitted",
        "workflows": {WORKFLOW: {"inflight": [key]}},
    }
    original = deepcopy(task.result_manifest)
    claim = ClaimedAttempt(
        task.id, uuid4(), 1, 1, 1, "old", task.input_manifest, 0, "batch_analysis"
    )
    attempt = TaskAttempt(id=claim.attempt_id, state=AttemptState.RUNNING, fence=1)
    run = AgentRun(
        id=uuid4(),
        task_attempt_id=claim.attempt_id,
        agent_kind="PT-010",
        state="RUNNING",
        model_snapshot={
            "provider": "deepseek",
            "role": "live_analysis",
            "request_profile": "chapter_page",
        },
    )
    database, db = _database()
    runtime = TaskRuntime(database, limits=MagicMock())
    fence = 2 if fault == "newer" else 1
    db.scalar.side_effect = [task, attempt, 1, True, run, fence, fault != "expired"]
    first, repair = uuid4(), uuid4()
    usage = {"simulated": False, "real_supplier_spend": True}
    final = "length" if fault == "truncated" else "stop"
    prior = "unknown" if fault == "pending" else "settled"
    # 查询没有排序保证，修复轮故意排在第一行。
    db.execute.return_value = Mock()
    db.execute.return_value.all.return_value = [
        (repair, "settled", "reported", {**usage, "finish_reason": final}, "deepseek"),
        (first, prior, "reported", {**usage, "finish_reason": "length"}, "deepseek"),
    ]
    ids = (repair, repair) if fault == "duplicate" else (first, repair)
    stage, _, _ = _execution(plan, task, None, monkeypatch)
    pages = pack_pages(frozen.coverage, stage.route.resolve("chapter_page").max_tokens)
    assert len(pages) == 2
    output = chapter_excerpt(pages[0])
    output.update(title="已核验的第一章", limitations=[])
    saved: dict[str, object] = {"digest": frozen.digest, "run_id": str(run.id), "output": output}
    seal = runtime.save_workflow_checkpoint(
        claim, WORKFLOW, key, saved, validated_run=(run.id, ids)
    )
    if fault != "none":
        errors = {"expired": LeaseExpired, "newer": StaleFence}
        error = errors.get(fault, InvalidTaskInput)
        with pytest.raises(error):
            asyncio.run(seal)
        db.rollback.assert_awaited_once()
        db.commit.assert_not_awaited()
        assert task.result_manifest == original
        assert run.state == "RUNNING"
        assert run.finished_at is None
        assert TaskRuntime.retry_approval_required(task)
        return

    asyncio.run(seal)
    db.commit.assert_awaited_once()
    assert run.state == "VALIDATED"
    assert run.finished_at is not None
    assert task.result_manifest["side_effect_state"] == "confirmed"
    assert task.result_manifest["workflows"][WORKFLOW] == {"steps": {key: saved}, "inflight": []}
    # 刚写完断点就中断。两次读取同一结果均只能指向缺失页，不能重发第一页。
    for _ in range(2):
        resumed, send, _ = _execution(plan, task, None, monkeypatch)
        outcome = asyncio.run(resumed.execute())
        assert outcome.state == TaskState.SUCCESS
        assert outcome.result_manifest["next_request"] == "chapter_page:1"
        send.assert_not_awaited()
