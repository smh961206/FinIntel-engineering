"""M1-14 实时主题换代与旧版整场工作流的离线恢复验收。"""

import asyncio
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import UUID, uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from finintel.ai.resources import canonical_sha256
from finintel.db.models import Task
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.service import TaskDraft
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError
from finintel.timeline import analysis, whole_session
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.live_window import LiveWindow
from finintel.timeline.recovery import topic_draft, topic_window_hash
from finintel.timeline.whole_session import WORKFLOW_STATE, WholeSessionRunner
from test_analysis_round_policy import pilot, snapshot
from test_summary_stage_recovery import _fixture, _publish


class UnsafeResume(AssertionError):
    """仅将已复现的接续缺口标为预期失败。"""


def _topic_handler(window: LiveWindow, monkeypatch: pytest.MonkeyPatch) -> AnalysisHandler:
    monkeypatch.setattr(analysis, "next_window", AsyncMock(return_value=window))
    stack = MagicMock()
    stack.prompts.published_snapshot = AsyncMock(return_value=snapshot("PT-003"))
    handler = AnalysisHandler(
        stack, pilot(window.session_id).model_copy(update={"session_id": "account"})
    )
    monkeypatch.setattr(handler, "allowed", AsyncMock(return_value=window.content_id))
    return handler


@pytest.mark.parametrize("change", ["same", "fence", "prompt", "both"])
@pytest.mark.parametrize("legacy", [False, True])
def test_unknown_topic_window_never_gets_another_paid_draft(
    change: str, legacy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    session, content = uuid4(), uuid4()
    window = LiveWindow(session, content, 1, None, (uuid4(), uuid4()), {}, None)
    handler = _topic_handler(window, monkeypatch)
    initial = asyncio.run(handler.plan(live=True, selected=session))
    assert initial
    assert initial.batch
    versions = [str(v.id) for v in initial.snapshot.versions]
    # 对照旧版任务摘要，增加跨任务核账字段不得改变既有幂等键。
    digest = canonical_sha256(
        {"batch": initial.batch.model_dump(mode="json"), "versions": versions}
    )
    assert initial.draft.semantic_inputs["digest"] == digest
    old = Task(
        id=uuid4(),
        state="FAILED",
        control_reason="ANALYSIS_FAILED",
        kind="live.topics",
        content_id=content,
        input_manifest=initial.draft.manifest(),
        idempotency_key=initial.draft.idempotency_key(),
    )
    if legacy:
        del old.input_manifest["topic_window_hash"]
    assert replace(initial.draft, input_manifest={}).idempotency_key() == old.idempotency_key
    db = Mock(spec=AsyncSession)
    pending = Mock()
    pending.all.return_value = []  # 当前没有 submitted
    db.scalars.side_effect = [pending, [1, 2]]
    receipt = Mock()
    receipt.all.return_value = [("unknown", None, "UNKNOWN_EXTERNAL", 1, "PT-003")]
    sources = [(old.id, old.input_manifest.get("topic_window_hash"), digest, versions)]
    db.execute.side_effect = [receipt] if change == "same" else [sources, receipt]

    def by_key(statement: Select[tuple[Task]]) -> Task | None:
        values = statement.compile().params.values()
        return old if old.idempotency_key in values or old.id in values else None

    db.scalar.side_effect = by_key
    runtime = MagicMock()
    runtime.database.session.return_value.__aenter__.return_value = db
    runtime.create_task = AsyncMock(return_value=SimpleNamespace(task=SimpleNamespace(id=uuid4())))
    if change in ("fence", "both"):
        monkeypatch.setattr(
            analysis, "next_window", AsyncMock(return_value=replace(window, fence=2))
        )
    if change in ("prompt", "both"):
        monkeypatch.setattr(
            handler.stack.prompts, "published_snapshot", AsyncMock(return_value=snapshot("PT-003"))
        )
    asyncio.run(handler.scan(runtime, live=True, selected=session))
    runtime.create_task.assert_awaited_once()
    candidate: TaskDraft = runtime.create_task.await_args.args[0]
    assert not candidate.external_side_effects
    assert candidate.semantic_inputs["excerpt_after"] == str(old.id)
    if change != "same":
        assert candidate.semantic_inputs["digest"] != digest
        assert db.scalars.await_count == (2 if legacy else 1)

    # 新 Worker 按当前版本重建草稿，再核验旧任务，摘录只发布本地原文。
    db.scalars.side_effect = None
    db.scalars.return_value = [1, 2]
    db.execute.side_effect = [receipt, []] if change == "same" else [sources, receipt, []]
    agent = MagicMock()
    agent.run = AsyncMock()
    agent.database.session.return_value.__aenter__.return_value = db
    monkeypatch.setattr(handler.stack, "runtime", agent)
    request = MagicMock()
    request.envelope.anchors = [
        SimpleNamespace(ref=str(ref), text="原文") for ref in window.anchor_ids
    ]
    monkeypatch.setattr(analysis.Plan, "request", AsyncMock(return_value=request))
    ctx = MagicMock(task_kind=candidate.kind, manifest=candidate.manifest())
    local = Task(
        id=uuid4(),
        content_id=content,
        idempotency_key=candidate.idempotency_key(),
        input_manifest=ctx.manifest,
        result_manifest={},
    )
    ctx.claim.task_id = local.id
    ctx.runtime.get_task = AsyncMock(return_value=SimpleNamespace(task=local))
    publish = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(analysis, "publish", publish)
    outcome = asyncio.run(handler.execute(ctx))
    assert outcome.publish
    result = asyncio.run(_publish(outcome, local))
    assert result["source_task_id"] == str(old.id)
    agent.run.assert_not_awaited()
    publish.assert_awaited_once()
    assert publish.await_args
    assert publish.await_args.args[1].anchor_ids == window.anchor_ids


@pytest.mark.parametrize("legacy", [False, True])
def test_other_windows_and_settled_revisions_still_advance(
    legacy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = LiveWindow(uuid4(), uuid4(), 3, None, (uuid4(), uuid4()), {}, None)
    handler = _topic_handler(window, monkeypatch)
    plan = asyncio.run(handler.plan(live=True, selected=window.session_id))
    assert plan
    assert plan.batch
    versions = [str(uuid4()) for _ in range(3)]
    db = Mock(spec=AsyncSession)
    db.scalar.return_value = None
    db.scalars.return_value = [1, 3]
    for prior in (
        replace(window, anchor_ids=(window.anchor_ids[0], uuid4())),
        replace(window, anchor_ids=window.anchor_ids[::-1]),
        replace(window, corrected={window.anchor_ids[0]: uuid4()}),
        replace(window, entity_hash="other"),
        replace(window, base=uuid4()),
        replace(window, session_id=uuid4()),
    ):
        old = replace(prior, fence=1).replay(
            {"base_version_ref": str(prior.base) if prior.base else None}
        )
        digest = canonical_sha256({"batch": old.model_dump(mode="json"), "versions": versions})
        db.execute.return_value = [
            (uuid4(), None if legacy else topic_window_hash(old), digest, versions)
        ]
        assert asyncio.run(topic_draft(db, plan.draft, plan.batch)) == plan.draft

    # 已确认费用的旧版本不再出现在未决预留查询中，允许正常换版。
    db.execute.return_value = []
    assert asyncio.run(topic_draft(db, plan.draft, plan.batch)) == plan.draft
    query = db.execute.await_args.args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "usage_reservations.state IN ('reserved', 'submitted', 'unknown')" in sql
    assert "tasks.idempotency_key !=" in sql
    assert "tasks.content_id =" in sql
    assert "agent_runs.agent_kind = 'PT-003'" in sql
    assert "session_id" in sql
    assert "IS NOT DISTINCT FROM" in sql


@pytest.mark.parametrize("status", ["running", "mixed", "multiple"])
def test_unconfirmed_topic_without_excerpt_proof_stays_on_hold(
    status: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = LiveWindow(uuid4(), uuid4(), 1, None, (uuid4(),), {}, None)
    handler = _topic_handler(window, monkeypatch)
    plan = asyncio.run(handler.plan(live=True, selected=window.session_id))
    assert plan
    assert plan.batch
    db = Mock(spec=AsyncSession)
    source = Task(id=uuid4(), control_reason="ANALYSIS_FAILED")
    sources: list[tuple[UUID, str, str, list[str]]] = [
        (source.id, topic_window_hash(plan.batch), "old", [])
    ]
    if status == "multiple":
        sources.append((uuid4(), topic_window_hash(plan.batch), "older", []))
    db.scalar.side_effect = [None, source if status == "mixed" else None]
    receipt = Mock()
    receipt.all.return_value = [
        ("settled", "reported", "UNKNOWN_EXTERNAL", 1, "PT-003"),
        ("unknown", None, "UNKNOWN_EXTERNAL", 1, "PT-003"),
    ]
    db.execute.side_effect = [sources, receipt]
    assert asyncio.run(topic_draft(db, plan.draft, plan.batch)) is None


@pytest.mark.parametrize("before_send", [False, True])
def test_already_queued_topic_rechecks_unresolved_sibling_before_sending(
    before_send: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    window = LiveWindow(uuid4(), uuid4(), 2, None, (uuid4(),), {}, None)
    handler = _topic_handler(window, monkeypatch)
    plan = asyncio.run(handler.plan(live=True, selected=window.session_id))
    assert plan
    assert plan.batch
    task = Task(
        id=uuid4(),
        content_id=window.content_id,
        result_manifest={},
        idempotency_key=plan.draft.idempotency_key(),
    )
    ctx = MagicMock(task_kind=plan.draft.kind, manifest=plan.draft.manifest())
    ctx.claim.task_id = task.id
    ctx.runtime.get_task = AsyncMock(return_value=SimpleNamespace(task=task))
    ctx.runtime.record_side_effect_state = AsyncMock()
    db = Mock(spec=AsyncSession)
    pending = [(uuid4(), topic_window_hash(plan.batch), "old", None)]
    db.execute.side_effect = [[], [], pending] if before_send else [pending]
    agent = MagicMock()
    agent.database.session.return_value.__aenter__.return_value = db
    monkeypatch.setattr(handler.stack, "runtime", agent)
    monkeypatch.setattr(analysis.Plan, "request", AsyncMock())

    async def run(*args: object, **kwargs: object) -> None:
        check = kwargs["before_send"]
        assert callable(check)
        await check()
        pytest.fail("未决费用必须在发出前拦截")

    agent.run = AsyncMock(side_effect=run)
    with pytest.raises(TaskSuperseded, match="同一主题窗口"):
        asyncio.run(handler.execute(ctx))
    assert agent.run.await_count == int(before_send)
    ctx.runtime.record_side_effect_state.assert_not_awaited()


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
