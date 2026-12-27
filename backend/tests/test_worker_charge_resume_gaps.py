"""M1-14 未划入修复范围的离线复现。用 pytest --runxfail 显示实际失败。"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from finintel.db.models import Task
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError
from finintel.timeline import analysis, whole_session
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.live_window import LiveWindow
from finintel.timeline.whole_session import WORKFLOW_STATE, WholeSessionRunner
from test_analysis_round_policy import pilot, snapshot
from test_summary_stage_recovery import _fixture


class UnsafeResume(AssertionError):
    """仅将已复现的接续缺口标为预期失败。"""


@pytest.mark.parametrize(
    "change",
    [
        "same",
        pytest.param(
            "fence",
            marks=pytest.mark.xfail(
                strict=True, raises=UnsafeResume, reason="M1-14 录制换代后同窗口重新生成付费任务"
            ),
        ),
        pytest.param(
            "prompt",
            marks=pytest.mark.xfail(
                strict=True,
                raises=UnsafeResume,
                reason="M1-14 提示词换版后同窗口重新生成付费任务",
            ),
        ),
    ],
)
def test_unknown_topic_window_never_gets_another_paid_draft(
    change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, content = uuid4(), uuid4()
    window = LiveWindow(session, content, 1, None, (uuid4(), uuid4()), {}, None)
    read_window = AsyncMock(return_value=window)
    monkeypatch.setattr(analysis, "next_window", read_window)
    stack = MagicMock()
    stack.prompts.published_snapshot = AsyncMock(return_value=snapshot("PT-003"))
    handler = AnalysisHandler(stack, pilot(session).model_copy(update={"session_id": "account"}))
    monkeypatch.setattr(handler, "allowed", AsyncMock(return_value=content))
    initial = asyncio.run(handler.plan(live=True, selected=session))
    assert initial
    old = Task(
        id=uuid4(),
        state="FAILED",
        control_reason="ANALYSIS_FAILED",
        kind="live.topics",
        content_id=content,
        input_manifest=initial.draft.manifest(),
        idempotency_key=initial.draft.idempotency_key(),
    )

    # 第一笔已发送，适配器确认费用未知。ADR-221 允许本地摘录，不允许再收费。
    db = Mock(spec=AsyncSession)
    db.scalars.return_value = Mock()
    db.scalars.return_value.all.return_value = []  # 没有 submitted
    db.execute.return_value = Mock()
    db.execute.return_value.all.return_value = [("unknown", None, "UNKNOWN_EXTERNAL", 1, "PT-003")]

    def by_key(statement: Select[tuple[Task]]) -> Task | None:
        # 仅有上面的同场失败任务。模拟 recoverable 按精确任务键查询。
        return old if old.idempotency_key in statement.compile().params.values() else None

    db.scalar.side_effect = by_key
    runtime = MagicMock()
    runtime.database.session.return_value.__aenter__.return_value = db
    runtime.create_task = AsyncMock(return_value=SimpleNamespace(task=SimpleNamespace(id=uuid4())))
    if change == "fence":
        read_window.return_value = replace(window, fence=2)
    elif change == "prompt":
        stack.prompts.published_snapshot.return_value = snapshot("PT-003")
    asyncio.run(handler.scan(runtime, live=True, selected=session))
    if runtime.create_task.await_count == 0:
        assert change != "same"
        return
    runtime.create_task.assert_awaited_once()
    candidate: TaskDraft = runtime.create_task.await_args.args[0]
    if candidate.external_side_effects:
        raise UnsafeResume(f"同一组锚点在 {change} 变化后再次创建允许外呼的主题任务")
    assert candidate.semantic_inputs["excerpt_after"] == str(old.id)


@pytest.mark.xfail(
    strict=True, raises=UnsafeResume, reason="M1-14 旧版整场恢复忽略本任务新增检查点"
)
def test_legacy_restart_keeps_pages_saved_after_first_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _fixture(20)
    ctx, handler = MagicMock(), MagicMock()
    spec = {"session_id": str(frozen.coverage.session_id), "digest": frozen.digest}
    inherited = {"output": {"title": "继承页"}, "digest": frozen.digest, "run_id": str(uuid4())}
    extra = {"output": {"title": "新增页"}, "digest": frozen.digest, "run_id": str(uuid4())}
    steps = {"summary.page.0": inherited, "summary.page.1": extra}
    ctx.manifest = {
        "report_prompt_versions": {
            snap.template.code: [str(v.id) for v in snap.versions]
            for snap in (frozen.rebuild, frozen.summary)
        },
        "resume_workflows": {WORKFLOW_STATE: {"steps": {"summary.page.0": inherited}}},
    }
    task = Task(result_manifest={"workflows": {WORKFLOW_STATE: {"steps": steps, "inflight": []}}})
    ctx.runtime.get_task = AsyncMock(return_value=SimpleNamespace(task=task))
    ctx.runtime.resume_workflow = AsyncMock()
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    handler.stack.prompts.historical_snapshot = AsyncMock(
        side_effect=[frozen.rebuild, frozen.summary]
    )
    handler.allowed = AsyncMock(return_value=frozen.coverage.content_id)
    monkeypatch.setattr(whole_session, "freeze_report", AsyncMock(return_value=frozen))
    runner = WholeSessionRunner(handler, ctx, spec)
    asyncio.run(runner._prepare())
    assert runner.steps["summary.page.0"].run_id == inherited["run_id"]
    if "summary.page.1" not in runner.steps:
        raise UnsafeResume("二次恢复遗漏已保存的 summary.page.1")
    assert runner.steps["summary.page.1"].run_id == extra["run_id"]


@pytest.mark.xfail(
    strict=True, raises=UnsafeResume, reason="M1-14 旧版整场并发分支等待掩盖费用未知"
)
def test_legacy_unknown_takes_precedence_over_budget_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    frozen = _fixture(3)
    runner = WholeSessionRunner(
        MagicMock(), MagicMock(), {"session_id": str(frozen.coverage.session_id)}
    )
    runner.frozen = frozen
    unknown = WorkerExecutionError(
        "UNKNOWN_EXTERNAL_EFFECT", "费用待对账", retryable=False, side_effect_state="unknown"
    )
    waiting = whole_session._Deferred(TaskState.WAITING_BUDGET, "budget_waiting")
    monkeypatch.setattr(runner, "_prepare", AsyncMock())
    monkeypatch.setattr(runner, "_timeline", AsyncMock(side_effect=unknown))
    monkeypatch.setattr(runner, "_summary", AsyncMock(side_effect=waiting))
    try:
        outcome = asyncio.run(runner.execute())
    except WorkerExecutionError as error:
        if error.side_effect_state != "unknown":
            raise
        return
    if outcome.state == TaskState.WAITING_BUDGET:
        raise UnsafeResume("同一轮另有未知费用，整场任务只返回预算等待")
    pytest.fail("整场任务没有报告未知费用")
