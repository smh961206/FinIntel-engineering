"""M1-14 跨阶段断点验收。所有模型调用和数据库读取均使用离线替身。"""

import asyncio
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.models import AgentOutcomeKind
from finintel.ai.resources import canonical_sha256
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.db.models import Task
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError
from finintel.timeline import analysis, summary_tasks
from finintel.timeline.analysis import AnalysisHandler
from finintel.timeline.live_window import LiveWindow
from finintel.timeline.summary_tasks import WORKFLOW, chapter_excerpt, next_stage, pack_pages
from finintel.transcription import reading_layout_jobs as layout
from finintel.transcription import real_correction as correction
from test_analysis_round_policy import pilot, snapshot
from test_live_reading_schedule import fragment
from test_summary_stage_recovery import _chapter, _execution, _fixture, _publish, _task
from test_transcript_summary_plan import _jobs


def _stage(
    code: str, ctx: MagicMock, agent: MagicMock, monkeypatch: pytest.MonkeyPatch
) -> correction.RealCorrectionHandler | layout.ReadingLayoutHandler | AnalysisHandler:
    session, content = uuid4(), uuid4()
    provider = Mock(spec=DeepSeekCorrectionProvider)
    agent.providers.registration_for_role.return_value.provider = provider
    line = fragment(0, "先说第一点。再说第二点。")
    ctx.claim.task_id = uuid4()
    task = Task(id=ctx.claim.task_id, content_id=content, result_manifest={})
    ctx.runtime.get_task = AsyncMock(return_value=SimpleNamespace(task=task))
    ctx.runtime.record_side_effect_state = AsyncMock()
    if code == "PT-025":
        auth = CorrectionPilot(session_id=session, limit_cny=Decimal(1), max_calls=2)
        provider.pilot = auth
        spec = correction.RealCorrection(
            session_id=session,
            content_id=content,
            segment_id=line.id,
            anchor_id=line.anchor_id,
            raw_version_id=line.raw_version_id,
            seed_hash=canonical_sha256([]),
        )
        ctx.claim.task_id = task.id = correction.task_id(spec.raw_version_id)
        ctx.task_kind = correction.KIND
        ctx.manifest = {
            "semantic_inputs": spec.model_dump(mode="json"),
            "config_signature": canonical_sha256(
                {"prompt": code, "pilot": auth.model_dump(mode="json"), "seed": spec.seed_hash}
            ),
        }
        monkeypatch.setattr(correction, "load_seed", lambda _: ())
        handler = correction.RealCorrectionHandler(agent, auth, Path("fixture"))
        raw = SimpleNamespace(id=line.raw_version_id, body=line.text)
        monkeypatch.setattr(handler, "_inputs", AsyncMock(return_value=(line, raw, {}, (), (), {})))
        return handler
    if code == "PT-026":
        reading = ReadingLayoutPilot(session_id=session, limit_cny=Decimal(1), max_calls=2)
        job = layout._layout_draft(
            content, 1, 0, (line,), (uuid4(), uuid4(), uuid4()), None, reading
        )
        ctx.task_kind, ctx.manifest = job.kind, job.manifest()
        monkeypatch.setattr(layout, "_authorize", AsyncMock())
        monkeypatch.setattr(layout, "read_window", AsyncMock(return_value=(line,)))
        monkeypatch.setattr(layout, "audio_boundaries", AsyncMock(return_value=frozenset()))
        agent.prompts.historical_snapshot = AsyncMock()
        return layout.ReadingLayoutHandler(agent, reading)
    assert code == "PT-003"
    stack = MagicMock(runtime=agent)
    stack.prompts.published_snapshot = AsyncMock(return_value=snapshot(code))
    topics = AnalysisHandler(stack, pilot(session).model_copy(update={"session_id": "account"}))
    window = LiveWindow(session, content, 1, None, (line.anchor_id,), {}, None)
    monkeypatch.setattr(analysis, "next_window", AsyncMock(return_value=window))
    monkeypatch.setattr(topics, "allowed", AsyncMock(return_value=content))
    monkeypatch.setattr(analysis.Plan, "request", AsyncMock())
    plan = asyncio.run(topics.plan(live=True, selected=session))
    assert plan
    task.idempotency_key = plan.draft.idempotency_key()
    ctx.task_kind, ctx.manifest = plan.draft.kind, plan.draft.manifest()
    return topics


@pytest.mark.parametrize(
    ("code", "blocked"),
    [
        ("PT-025", "CORRECTION_PRIOR_USAGE"),
        ("PT-026", "READING_PRIOR_USAGE"),
        ("PT-003", "ANALYSIS_PRIOR_USAGE"),
    ],
)
@pytest.mark.parametrize(
    "prior", ["reserved", "submitted", "unknown", "reported", "reconciled", "mixed", "new"]
)
def test_worker_checks_all_previous_attempts_before_model(
    code: str, blocked: str, prior: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx, agent = MagicMock(), MagicMock()
    db = Mock(spec=AsyncSession)
    agent.database.session.return_value.__aenter__.return_value = db
    agent.run = AsyncMock(
        return_value=SimpleNamespace(
            kind=AgentOutcomeKind.WAITING_BUDGET,
            reason="budget_waiting",
            trace=SimpleNamespace(reservation_ids=(), cost_unknown=False),
        )
    )
    handler = _stage(code, ctx, agent, monkeypatch)
    rows: list[tuple[str, object, str | None]] = []
    if prior == "mixed":
        # 前一笔虽有单独重发许可，另一笔未知仍需挂起。
        receipt = uuid4()
        ctx.runtime.get_task.return_value.task.result_manifest = {"resend_ledger_id": str(receipt)}
        rows = [("settled", receipt, "reconciled"), ("unknown", None, None)]
    elif prior in ("reported", "reconciled"):
        rows = [("settled", uuid4(), prior)]
    elif prior != "new":
        rows = [(prior, None, None)]
    result = MagicMock()
    result.all.return_value = rows
    result.__iter__.return_value = rows
    db.execute.return_value = result
    if code == "PT-003":
        # 同窗其他任务没有未决预留，随后才核验本任务的所有尝试。
        db.execute.side_effect = [[], result]
    if prior == "new":
        # 无既往费用的独立单位可到达准入检查，首次预算不足保留等待。
        assert asyncio.run(handler.execute(ctx)).state == TaskState.WAITING_BUDGET
        agent.run.assert_awaited_once()
    else:
        with pytest.raises(WorkerExecutionError) as error:
            asyncio.run(handler.execute(ctx))
        assert error.value.code == blocked
        assert error.value.side_effect_state == "unknown"
        assert not error.value.retryable
        agent.run.assert_not_awaited()
    ctx.runtime.record_side_effect_state.assert_not_awaited()


def test_restart_after_chapter_checkpoint_sends_only_the_missing_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(summary_tasks, "MAX_PAGE_ANCHORS", 3)
    frozen = _fixture(5)
    base = _jobs(frozen.coverage)[0]
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    first = _task(initial, "RUNNING")
    stage, run, _ = _execution(initial, first, None, monkeypatch)
    pages = pack_pages(frozen.coverage, stage.route.resolve("chapter_page").max_tokens)
    assert len(pages) == 2
    original = chapter_excerpt(pages[0])
    original.update(title="已核验的第一章", limitations=[])
    saved = {"digest": frozen.digest, "run_id": str(uuid4()), "output": original}
    first.result_manifest = {
        "workflows": {WORKFLOW: {"steps": {"chapter_page:0": saved}, "inflight": []}}
    }
    # 进程在校验结果落盘后、写入下一请求之前中断。
    result = asyncio.run(stage.execute())
    run.assert_not_awaited()
    assert result.state == TaskState.SUCCESS
    assert result.result_manifest["next_request"] == "chapter_page:1"
    first.result_manifest = result.result_manifest
    first.state = result.state
    following = next_stage(base, frozen, None, [first], settled=set())
    assert following
    assert following.draft.semantic_inputs["request_key"] == "chapter_page:1"
    second = _task(following, "RUNNING")
    restarted, send, ctx = _execution(following, second, None, monkeypatch)
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    run_id = uuid4()
    send.return_value = SimpleNamespace(
        kind=AgentOutcomeKind.VALIDATED,
        trace=SimpleNamespace(cost_unknown=False, simulated_cost=False, agent_run_id=run_id),
        output=_chapter([f"s{i + 1}" for i in range(len(pages[1]))]),
    )
    outcome = asyncio.run(restarted.execute())
    send.assert_awaited_once()
    assert send.await_args
    request = send.await_args.args[0]
    assert set(request.input_version_ids) == {
        version for line in pages[1] for version in (line.raw_version_id, line.corrected_version_id)
    }
    ctx.runtime.save_workflow_checkpoint.assert_awaited_once()
    assert ctx.runtime.save_workflow_checkpoint.await_args.args[2] == "chapter_page:1"
    published = asyncio.run(_publish(outcome, second))
    assert published["source_runs"] == [saved["run_id"]]
    assert published["run_ids"] == [str(run_id)]
    chapters = published["chapters"]
    assert isinstance(chapters, list)
    assert chapters[0] == original


@pytest.mark.parametrize(
    ("inflight", "bill", "expected"),
    [
        (["chapter_page:1"], None, "UNKNOWN_EXTERNAL_EFFECT"),
        ([], "reserved", "UNKNOWN_EXTERNAL_EFFECT"),
        ([], "unknown", "UNKNOWN_EXTERNAL_EFFECT"),
        ([], "submitted", "UNKNOWN_EXTERNAL_EFFECT"),
        ([], "settled", "INVALID_ANALYSIS"),
    ],
)
def test_saved_page_does_not_authorize_replaying_another_unresolved_request(
    monkeypatch: pytest.MonkeyPatch, inflight: list[str], bill: str | None, expected: str
) -> None:
    frozen = _fixture(3)
    plan = next_stage(_jobs(frozen.coverage)[0], frozen, None, [], settled=set())
    assert plan
    task = _task(plan, "RUNNING")
    saved = {"digest": frozen.digest, "run_id": str(uuid4()), "output": _chapter(["s1"])}
    task.result_manifest = {
        "workflows": {WORKFLOW: {"steps": {"chapter_page:0": saved}, "inflight": inflight}}
    }
    stage, send, ctx = _execution(plan, task, None, monkeypatch)
    db = ctx.runtime.database.session.return_value.__aenter__.return_value
    db.scalar.return_value = bill
    with pytest.raises(WorkerExecutionError) as error:
        asyncio.run(stage.execute())
    assert error.value.code == expected
    assert not error.value.retryable
    assert error.value.side_effect_state == ("confirmed" if bill == "settled" else "unknown")
    send.assert_not_awaited()
    ctx.runtime.save_workflow_checkpoint.assert_not_called()
