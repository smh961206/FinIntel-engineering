"""PT-010 末轮仅漏引时只补当前页。真实编译及校验，模型、数据库和结算均为替身。"""

import asyncio
import json
from copy import deepcopy
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai.models import AgentRequest, AgentRunState, ProviderUsage
from finintel.ai.runtime import AgentRuntime
from finintel.runtime.errors import StaleFence, TaskSuperseded
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError
from finintel.timeline.coverage import Missing
from finintel.timeline.summary_tasks import WORKFLOW, SummaryStage, next_stage, pack_pages
from finintel.timeline.summary_view import LOCAL_CHAPTER_NOTE
from finintel.timeline.transcript_final import FrozenInput
from test_pt010_chapter_coverage import _page_output, _session
from test_summary_stage_recovery import _chapter, _execution, _fixture, _publish, _task
from test_transcript_summary_plan import _jobs


def _stage(
    frozen: FrozenInput, final: dict[str, Any], patch: pytest.MonkeyPatch
) -> tuple[SummaryStage, MagicMock, MagicMock, MagicMock]:
    base = replace(_jobs(frozen.coverage)[0], handler="live.analysis")
    plan = next_stage(base, frozen, None, [], settled=set())
    assert plan
    task = _task(plan, "RUNNING")
    stage, run, ctx = _execution(plan, task, None, patch)
    ctx.claim.input_manifest = task.input_manifest
    ctx.claim.attempt_id = uuid4()
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    ctx.runtime.abort_workflow_step = AsyncMock()
    agent = MagicMock(spec=AgentRuntime)
    agent.compiler = stage.handler.stack.runtime.compiler
    agent.validator = stage.handler.stack.validator
    agent.providers = MagicMock()
    agent.providers.registration_for_role.return_value.provider_name = "deepseek"
    agent._create_run.return_value = uuid4()
    receipts = MagicMock()
    receipts.all.return_value = []
    replies = []
    for output in (_chapter(["s1"]), final):
        reservation = uuid4()
        receipts.all.return_value.append(
            (
                reservation,
                "settled",
                "reported",
                {"finish_reason": "stop", "real_supplier_spend": True},
            )
        )
        replies.append(
            SimpleNamespace(
                reservation_id=reservation,
                cost_unknown=False,
                simulated_cost=False,
                response=SimpleNamespace(
                    usage=ProviderUsage(),
                    finish_reason="stop",
                    content=json.dumps({"decision": "final", "output": output}, ensure_ascii=False),
                ),
            )
        )
    db = ctx.runtime.database.session.return_value.__aenter__.return_value
    db.execute.return_value = receipts
    agent._chat_with_budget.side_effect = replies

    async def invoke(request: AgentRequest, claim: Any, **kwargs: Any) -> Any:
        return await AgentRuntime.run(agent, request, claim, **kwargs)

    run.side_effect = invoke
    return stage, agent, ctx, receipts


def test_six_omissions_in_382_preserve_model_and_resume_next_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _session()
    # 保持 1448 条分量，在首 382 条后按合成缺口切出七页，逐页验证正常派发。
    lines = frozen.coverage.lines
    gaps = tuple(
        Missing(
            start_ms=lines[i - 1].end_ms,
            end_ms=lines[i].start_ms,
            reason="ASR_MISSING",
            precision="SEGMENT",
        )
        for i in (512, 646, 823, 980, 1120, 1310)
    )
    frozen = replace(
        frozen, coverage=frozen.coverage.model_copy(update={"gaps": gaps, "partial": True})
    )
    pages = pack_pages(frozen.coverage, 16384)
    assert len(pages) == 8
    assert len(pages[0]) == 382
    missing = {1, 49, 50, 51, 100, 382}
    final = _page_output([f"s{i}" for i in range(1, 383) if i not in missing])
    stage, agent, ctx, _ = _stage(frozen, final, monkeypatch)
    result = asyncio.run(stage.execute())
    assert result.state == TaskState.SUCCESS
    assert result.result_manifest["next_request"] == "chapter_page:1"
    assert agent._chat_with_budget.await_count == 2
    run_id = agent._create_run.return_value
    agent._finish_run.assert_awaited_once_with(run_id, AgentRunState.FAILED)
    ctx.runtime.abort_workflow_step.assert_not_called()
    ctx.runtime.save_workflow_checkpoint.assert_awaited_once()
    saved = stage.saved["chapter_page:0"]
    assert saved["run_id"] == str(run_id)
    assert saved["model_failure"] == "uncited_chapter_anchors"
    lines = tuple(line for i, line in enumerate(pages[0], 1) if i in missing)
    assert saved["local_anchor_refs"] == [str(line.anchor_id) for line in lines]
    output = saved["output"]
    model = _page_output([str(x.anchor_id) for i, x in enumerate(pages[0], 1) if i not in missing])
    assert output["sections"][:-1] == model["sections"]
    assert output["brief_anchor_refs"] == model["brief_anchor_refs"]
    assert output["sections"][-1]["anchor_refs"] == saved["local_anchor_refs"]
    assert output["sections"][-1]["text"] == "\n".join(x.text for x in lines)
    assert output["limitations"] == [LOCAL_CHAPTER_NOTE]

    # 已保存但尚未提交任务终态时中断，重新领取只读原检查点。
    task = _task(stage.plan, "RUNNING")
    task.result_manifest = {"workflows": {WORKFLOW: {"steps": deepcopy(stage.saved)}}}
    resumed, model_run, _ = _execution(stage.plan, task, None, monkeypatch)
    repeated = asyncio.run(resumed.execute())
    assert repeated.result_manifest == result.result_manifest
    model_run.assert_not_called()
    task.result_manifest = repeated.result_manifest
    task.state = repeated.state
    records = [task]
    base = replace(_jobs(frozen.coverage)[0], handler="live.analysis")
    for i, page in enumerate(pages[1:], 1):
        plan = next_stage(base, frozen, None, records, settled=set())
        assert plan
        assert plan.draft.semantic_inputs["request_key"] == f"chapter_page:{i}"
        assert plan.draft.external_side_effects
        current = _task(plan, "RUNNING")
        following, run, context = _execution(plan, current, None, monkeypatch)
        context.runtime.save_workflow_checkpoint = AsyncMock()
        run.return_value = SimpleNamespace(
            kind="validated",
            output=_page_output([f"s{n}" for n in range(1, len(page) + 1)]),
            trace=SimpleNamespace(cost_unknown=False, simulated_cost=False, agent_run_id=uuid4()),
        )
        outcome = asyncio.run(following.execute())
        run.assert_awaited_once()
        assert outcome.state == TaskState.SUCCESS
        current.state = outcome.state
        current.result_manifest = (
            asyncio.run(_publish(outcome, current)) if outcome.publish else outcome.result_manifest
        )
        records.append(current)
    overview = next_stage(base, frozen, None, records, settled=set())
    assert overview
    assert overview.draft.semantic_inputs["summary_stage"] == "overview"
    assert len(overview.leaf_chapters) == len(pages)
    assert overview.leaf_chapters[0] == output
    assert all(not ch["limitations"] for ch in overview.leaf_chapters[1:])
    assert overview.source_runs.count(str(run_id)) == 1
    # 即使前一任务有 SUCCESS 字样，丢失最后一页也不能据此派发概览。
    records[-1].result_manifest["workflows"][WORKFLOW]["steps"].pop("chapter_page:7")
    with pytest.raises(ValueError, match="未覆盖全部"):
        next_stage(base, frozen, None, records, settled=set())


def test_short_page_restart_checks_digest_and_excerpt_before_reuse(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _fixture(2)
    stage, agent, ctx, receipts = _stage(frozen, _chapter(["s1"]), monkeypatch)
    receipts.all.return_value[0][-1]["finish_reason"] = "length"
    result = asyncio.run(stage.execute())
    assert result.state == TaskState.SUCCESS
    assert agent._chat_with_budget.await_count == 2
    task = asyncio.run(ctx.runtime.get_task(ctx.claim.task_id)).task
    task.result_manifest = {"workflows": {WORKFLOW: {"steps": deepcopy(stage.saved)}}}
    steps = task.result_manifest["workflows"][WORKFLOW]["steps"]
    manifest = asyncio.run(_publish(result, task))
    assert manifest["chapters"] == [steps["chapter_page:0"]["output"]]
    assert "next_request" not in manifest
    for fault in ("digest", "excerpt", "source", "failure", "foreign"):
        step = deepcopy(stage.saved["chapter_page:0"])
        if fault == "digest":
            step["digest"] = "different"
        elif fault == "excerpt":
            step["output"]["sections"][-1]["text"] = "替换摘录"
        elif fault == "source":
            step["local_anchor_refs"] = [str(frozen.coverage.lines[0].anchor_id)]
        elif fault == "failure":
            del step["model_failure"]
        else:
            step["output"]["brief_anchor_refs"] = [str(uuid4())]
        steps["chapter_page:0"] = step
        task.state = "SUCCESS"
        task.result_manifest = manifest
        base = replace(_jobs(frozen.coverage)[0], handler="live.analysis")
        with pytest.raises(ValueError, match="检查点"):
            next_stage(base, frozen, None, [task], settled=set())
        if fault == "foreign":
            continue
        task.state = "RUNNING"
        resumed, run, _ = _execution(stage.plan, task, None, monkeypatch)
        with pytest.raises(ValueError, match="检查点"):
            asyncio.run(resumed.execute())
        run.assert_not_called()


@pytest.mark.parametrize(
    "problem",
    ["unknown", "kind", "brief", "schema", "empty", "blank", "number", "heading", "title"],
)
def test_mixed_validation_failures_never_use_local_omission_path(
    problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    candidate = _chapter(["s1"])
    section = candidate["sections"][0]
    if problem == "unknown":
        section["anchor_refs"].append("s4")
    elif problem == "kind":
        section["kind"] = "verified_fact"
    elif problem == "brief":
        candidate["brief_anchor_refs"] = []
    elif problem == "schema":
        section["anchor_refs"] = ["s1"] * 51
    elif problem == "empty":
        section["anchor_refs"] = []
    elif problem == "blank":
        section["text"] = " "
    elif problem == "heading":
        section["heading"] = "涨幅999%"
    elif problem == "title":
        candidate["title"] = "收入达999亿元"
    else:
        section["text"] = "收入达999亿元"
    stage, agent, ctx, _ = _stage(_fixture(3), candidate, monkeypatch)
    with pytest.raises(WorkerExecutionError) as error:
        asyncio.run(stage.execute())
    assert error.value.code in {"ANALYSIS_FAILED", "INVALID_ANALYSIS"}
    assert agent._chat_with_budget.await_count == 2
    ctx.runtime.save_workflow_checkpoint.assert_not_called()
    ctx.runtime.abort_workflow_step.assert_awaited_once()


@pytest.mark.parametrize(
    "problem", ["missing", "unknown", "foreign", "estimated", "simulated", "truncated"]
)
def test_two_complete_matching_receipts_required(
    problem: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    stage, agent, ctx, receipts = _stage(_fixture(3), _chapter(["s1"]), monkeypatch)
    rows = receipts.all.return_value
    key, state, quality, usage = rows[-1]
    if problem == "missing":
        rows.pop()
    elif problem == "unknown":
        rows[-1] = (key, "unknown", quality, usage)
    elif problem == "foreign":
        rows[-1] = (uuid4(), state, quality, usage)
    elif problem == "estimated":
        rows[-1] = (key, state, "estimated", usage)
    elif problem == "simulated":
        usage["real_supplier_spend"] = False
    else:
        usage["finish_reason"] = "length"
    with pytest.raises(WorkerExecutionError) as error:
        asyncio.run(stage.execute())
    assert error.value.side_effect_state == "unknown"
    assert agent._chat_with_budget.await_count == 2
    ctx.runtime.save_workflow_checkpoint.assert_not_called()
    ctx.runtime.abort_workflow_step.assert_not_called()


def test_stale_input_after_final_response_cannot_save_an_excerpt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage, agent, ctx, _ = _stage(_fixture(3), _chapter(["s1"]), monkeypatch)
    agent._finish_run.side_effect = lambda *_: setattr(stage.handler.allowed, "return_value", None)
    with pytest.raises(TaskSuperseded) as error:
        asyncio.run(stage.execute())
    assert error.value.confirmed
    ctx.runtime.save_workflow_checkpoint.assert_not_called()


def test_lease_loss_before_checkpoint_keeps_settled_page_from_resending(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    stage, agent, ctx, _ = _stage(_fixture(3), _chapter(["s1"]), monkeypatch)
    ctx.runtime.save_workflow_checkpoint.side_effect = StaleFence()
    with pytest.raises(StaleFence):
        asyncio.run(stage.execute())
    assert not stage.saved
    db = ctx.runtime.database.session.return_value.__aenter__.return_value
    db.scalar.return_value = "settled"
    with pytest.raises(WorkerExecutionError) as error:
        asyncio.run(stage.execute())
    assert error.value.code == "INVALID_ANALYSIS"
    assert error.value.side_effect_state == "confirmed"
    assert agent._chat_with_budget.await_count == 2
    ctx.runtime.save_workflow_checkpoint.assert_awaited_once()


@pytest.mark.parametrize("limit", ["sections", "limitations"])
def test_no_room_for_extra_section_uses_only_frozen_page(
    limit: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = _fixture(3)
    candidate = _chapter(["s1"])
    if limit == "sections":
        candidate["sections"] *= 100
    else:
        candidate["limitations"] = [f"说明{i}" for i in range(50)]
    stage, agent, _, _ = _stage(frozen, candidate, monkeypatch)
    assert asyncio.run(stage.execute()).state == TaskState.SUCCESS
    step = stage.saved["chapter_page:0"]
    assert step["local_anchor_refs"] == [str(line.anchor_id) for line in frozen.coverage.lines]
    assert step["output"]["sections"][0]["text"] == "\n".join(x.text for x in frozen.coverage.lines)
    assert step["output"]["limitations"] == [LOCAL_CHAPTER_NOTE]
    assert agent._chat_with_budget.await_count == 2


@pytest.mark.parametrize("when", ["before", "supplement", "model", "publish"])
def test_new_report_version_blocks_late_chapter_without_losing_receipts(
    when: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    from finintel.timeline import summary_tasks

    final = _chapter(["s1", "s2", "s3"] if when == "model" else ["s1"])
    stage, agent, ctx, _ = _stage(_fixture(3), final, monkeypatch)
    current = AsyncMock(return_value=(None, None))
    monkeypatch.setattr(summary_tasks, "current", current)

    def changed(*_: Any) -> None:
        if when == "model":
            current.return_value = (None, SimpleNamespace(id=uuid4()))
        else:
            current.side_effect = ValueError("报告已人工修改、归档或版本不兼容")

    if when == "publish":
        outcome = asyncio.run(stage.execute())
        task = asyncio.run(ctx.runtime.get_task(ctx.claim.task_id)).task
        task.result_manifest = {"workflows": {WORKFLOW: {"steps": deepcopy(stage.saved)}}}
        changed()
        with pytest.raises(ValueError, match="人工修改"):
            asyncio.run(_publish(outcome, task))
        assert current.await_args is not None
        assert current.await_args.kwargs["lock"] is True
        assert agent._chat_with_budget.await_count == 2
        ctx.runtime.save_workflow_checkpoint.assert_awaited_once()
        return
    if when == "before":
        changed()
    else:
        agent._finish_run.side_effect = changed
    with pytest.raises(TaskSuperseded) as error:
        asyncio.run(stage.execute())
    assert error.value.confirmed is (when != "before")
    assert agent._chat_with_budget.await_count == (0 if when == "before" else 2)
    ctx.runtime.save_workflow_checkpoint.assert_not_awaited()
