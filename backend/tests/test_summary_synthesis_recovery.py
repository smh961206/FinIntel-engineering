"""ADR-334 新直播综合与按请求恢复。所有外呼由内存替身拦截。"""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai.errors import SemanticValidationError
from finintel.ai.models import AgentOutcomeKind, ProviderUsage
from finintel.ai.prompts import PromptCompiler
from finintel.ai.runtime import AgentRuntime
from finintel.ai.summary_repair import NumberRepair
from finintel.db.models import Task
from finintel.runtime.errors import TaskSuperseded
from finintel.runtime.states import TaskState
from finintel.runtime.task_context import task_scope
from finintel.runtime.worker import WorkerExecutionError
from finintel.summary_focus import POLICY
from finintel.summary_phases import SYNTHESIS_POLICY
from finintel.timeline import summary_tasks
from finintel.timeline.analysis import Plan
from finintel.timeline.summary_plan import summary_receipts
from finintel.timeline.summary_tasks import WORKFLOW, automatic_summary, next_stage
from finintel.timeline.summary_view import LOCAL_ASSEMBLY_NOTE, summary_view
from test_ai_prompts import resources
from test_ai_strict_validation import validator
from test_analysis_round_policy import pilot
from test_summary_stage_recovery import _chapter, _execution, _fixture, _publish, _task
from test_transcript_summary_plan import _jobs

type Output = dict[str, Any]


def _overview() -> Output:
    out = _chapter(["s1"])
    out["sections"] = [
        {**out["sections"][0], "heading": label, "text": label + "内容"}
        for label in ("结论｜判断", "专题｜依据", "要点｜条件")
    ]
    return out


def _detail(label: str) -> Output:
    out = _chapter(["s1"])
    out["sections"][0].update(heading="详述｜主线｜" + label, text=label + "的具体解释")
    return out


class Chain:
    """每一步重建计划和执行器，不能依赖上次留在内存的运行状态。"""

    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.monkeypatch = monkeypatch
        self.frozen = _fixture(3)
        self.coverage = self.frozen.coverage
        self.base = replace(_jobs(self.coverage)[0], handler="live.analysis")
        self.records: list[Task] = []
        self.settled: set[str] = set()
        self.publish = AsyncMock(return_value={"result_version_ids": [str(uuid4())]})
        monkeypatch.setattr(summary_tasks, "publish_report", self.publish)
        self.finish("chapter_page:0", _chapter(["s1", "s2", "s3"]))

    def next(self) -> Plan | None:
        first = automatic_summary(self.base, self.frozen, self.records)
        return next_stage(
            first, self.frozen, None, self.records, settled=self.settled, reported=self.settled
        )

    def plan(self, key: str) -> Plan:
        plan = self.next()
        assert plan
        assert plan.draft.semantic_inputs["request_key"] == key
        assert plan.draft.semantic_inputs["synthesis_policy"] == SYNTHESIS_POLICY
        return plan

    @staticmethod
    def task(plan: Plan, state: str) -> Task:
        task = _task(plan, state)
        task.input_manifest["chat_policy"]["route"]["profiles"]["detail"]["max_tokens"] = 660
        return task

    def fail(self, key: str, reason: str = "ANALYSIS_FAILED") -> Task:
        failed = self.task(self.plan(key), "FAILED")
        failed.control_reason = reason
        self.records.append(failed)
        assert self.next() is None
        self.settled.add(failed.idempotency_key)
        return failed

    def finish(
        self, key: str, output: Output | None, *, repairs: int = 0, prior: Task | None = None
    ) -> Task:
        plan = self.plan(key)
        task = self.task(plan, "RUNNING")
        stage, run, ctx = _execution(plan, task, prior, self.monkeypatch)
        ctx.task_kind = "live.summary"

        def save(claim: object, name: str, step: str, value: Output, **kwargs: object) -> None:
            task.result_manifest = {"workflows": {name: {"steps": {step: value}, "inflight": []}}}

        ctx.runtime.save_workflow_checkpoint = AsyncMock(side_effect=save)
        run.return_value = SimpleNamespace(
            kind=AgentOutcomeKind.VALIDATED,
            output=output,
            trace=SimpleNamespace(
                agent_run_id=uuid4(),
                cost_unknown=False,
                simulated_cost=False,
                repair_attempts=repairs,
            ),
        )
        result = asyncio.run(stage.execute())
        assert result.state == TaskState.SUCCESS
        if prior:
            assert not plan.draft.external_side_effects
            run.assert_not_awaited()
        else:
            run.assert_awaited_once()
            assert run.await_args
            limit = 1 if plan.draft.semantic_inputs.get("repair_available") is False else 2
            assert run.await_args.args[0].limits.max_rounds == limit
        task.state = result.state
        task.result_manifest = (
            asyncio.run(_publish(result, task)) if result.publish else result.result_manifest
        )
        self.records.append(task)
        return task

    def check_publication(self, *, partial: bool) -> list[str]:
        self.publish.assert_awaited_once()
        assert self.publish.await_args
        report = self.publish.await_args.args[1]
        view = summary_view(
            report, session_id=self.coverage.session_id, content_id=self.coverage.content_id
        )
        assert (LOCAL_ASSEMBLY_NOTE in view.limitations) is partial
        assert view.citations == self.coverage.lines
        assert self.next() is None
        return [section.heading for section in view.sections]


def test_shared_repair_survives_restart_and_all_steps_have_distinct_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = Chain(monkeypatch)
    overview = chain.finish("overview:0", _overview(), repairs=1)
    step = overview.result_manifest["workflows"][WORKFLOW]["steps"]["overview:0"]
    assert step["repair_attempts"] == 1
    for i, label in enumerate(("判断", "依据", "条件")):
        assert chain.plan(f"detail:{i}").draft.semantic_inputs["repair_available"] is False
        task = chain.finish(f"detail:{i}", _detail(label))
        assert task.result_manifest["source_runs"] == [
            item.result_manifest["run_id"] for item in chain.records[:-1]
        ]
    assert len(chain.check_publication(partial=False)) >= 6


def test_settled_overview_uses_verified_chapters_for_only_one_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = Chain(monkeypatch)
    failed = chain.fail("overview:0")
    failed.result_manifest["failure"] = {"reason": "不可信旧答"}
    plan = chain.plan("detail:0")
    assert plan.draft.semantic_inputs["failed_overview"] == str(failed.id)
    assert plan.draft.semantic_inputs["repair_available"] is False
    assert plan.overview is None
    assert plan.draft.external_side_effects
    stage, _, _ = _execution(plan, chain.task(plan, "RUNNING"), None, monkeypatch)
    (node,) = stage.editions("detail")
    assert node.payload["outline"] == [{"heading": "分章标题", "text": "主线整理"}]
    assert "不可信旧答" not in str(node.payload)
    chain.finish("detail:0", _detail("原因"))
    assert "详述｜主线｜原因" in chain.check_publication(partial=True)


@pytest.mark.parametrize("failed_index", [0, 1, 2])
def test_failed_detail_keeps_verified_siblings_and_marks_missing_group(
    monkeypatch: pytest.MonkeyPatch, failed_index: int
) -> None:
    chain = Chain(monkeypatch)
    chain.finish("overview:0", _overview())
    headings = []
    for i, label in enumerate(("价格", "资金", "波动")):
        key = f"detail:{i}"
        if i == failed_index:
            failed = chain.fail(key, "INVALID_ANALYSIS")
            receipt = chain.finish(key, None, prior=failed)
            assert receipt.result_manifest["source_task_id"] == str(failed.id)
            assert not receipt.result_manifest["run_ids"]
            if i < 2:
                assert task_scope(receipt) == "详述 · 记录未通过的分组"
            continue
        if i > failed_index:
            assert chain.plan(key).draft.semantic_inputs["repair_available"] is False
        chain.finish(key, _detail(label))
        headings.append("详述｜主线｜" + label)
    actual = chain.check_publication(partial=True)
    assert all(label in actual for label in headings)
    assert "结论｜判断" in actual


def test_unknown_even_when_reconciled_cannot_start_paid_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = Chain(monkeypatch)
    failed = chain.fail("overview:0", "UNKNOWN_EXTERNAL_EFFECT")
    chain.finish("overview:0", None, prior=failed)
    assert chain.check_publication(partial=True) == ["主题"]


def test_existing_chain_never_switches_protocol(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = Chain(monkeypatch)
    legacy = next_stage(chain.base, chain.frozen, None, [], settled=set())
    assert legacy
    old = _task(legacy, "RUNNING")
    assert automatic_summary(chain.base, chain.frozen, [old]) == chain.base
    with pytest.raises(ValueError, match="协议"):
        automatic_summary(chain.base, chain.frozen, [old, *chain.records])


@pytest.mark.parametrize("quality", ["reported", "reconciled", "unknown"])
def test_receipt_policy_cannot_turn_conservative_debit_into_permission_to_continue(
    monkeypatch: pytest.MonkeyPatch, quality: str
) -> None:
    chain = Chain(monkeypatch)
    failed = chain.fail("overview:0")
    usage = {"real_supplier_spend": True, "finish_reason": "stop"}
    db = AsyncMock()
    error = {"side_effect_state": "confirmed"}
    db.execute.return_value = [
        (failed.id, "settled", usage, "reported", error, None),
        (failed.id, "unknown" if quality == "unknown" else "settled", usage, quality, error, None),
    ]
    truncated, invalid, reported = asyncio.run(summary_receipts(db, chain.records))
    plan = next_stage(
        automatic_summary(chain.base, chain.frozen, chain.records),
        chain.frozen,
        None,
        chain.records,
        settled=truncated | invalid,
        reported=reported,
    )
    if quality == "unknown":
        assert plan is None
    else:
        assert plan
        assert plan.draft.external_side_effects is (quality == "reported")
        assert plan.draft.semantic_inputs["summary_stage"] == (
            "detail" if quality == "reported" else "overview"
        )


def test_stale_baseline_corrupted_checkpoint_and_pending_usage_block_send(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = Chain(monkeypatch)
    overview = chain.finish("overview:0", _overview())
    plan = chain.plan("detail:0")
    stage, run, ctx = _execution(plan, chain.task(plan, "RUNNING"), None, monkeypatch)
    db = ctx.runtime.database.session.return_value.__aenter__.return_value
    db.scalar.return_value = "unknown"
    with pytest.raises(WorkerExecutionError, match="未确认"):
        asyncio.run(stage.execute())
    db.scalar.return_value = None
    monkeypatch.setattr(summary_tasks, "current", AsyncMock(return_value=(None, MagicMock())))
    with pytest.raises(TaskSuperseded, match="基线"):
        asyncio.run(stage.execute())
    run.assert_not_awaited()
    step = overview.result_manifest["workflows"][WORKFLOW]["steps"]["overview:0"]
    step["repair_attempts"] = 2
    with pytest.raises(ValueError, match="修复次数"):
        chain.next()


def test_budget_wait_preserves_stage_and_does_not_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    chain = Chain(monkeypatch)
    plan = chain.plan("overview:0")
    task = chain.task(plan, "RUNNING")
    stage, run, ctx = _execution(plan, task, None, monkeypatch)
    ctx.runtime.abort_workflow_step = AsyncMock()
    run.return_value = SimpleNamespace(
        kind=AgentOutcomeKind.WAITING_BUDGET,
        reason="budget_waiting",
        trace=SimpleNamespace(cost_unknown=False, reservation_ids=[]),
    )
    outcome = asyncio.run(stage.execute())
    assert outcome.state == TaskState.WAITING_BUDGET
    task.state = outcome.state
    chain.records.append(task)
    assert chain.plan("overview:0").draft.idempotency_key() == task.idempotency_key
    chain.publish.assert_not_awaited()


def _response(output: Output | None) -> SimpleNamespace:
    return SimpleNamespace(
        reservation_id=uuid4(),
        cost_unknown=False,
        simulated_cost=False,
        response=SimpleNamespace(
            usage=ProviderUsage(),
            finish_reason="stop" if output else "length",
            content=json.dumps({"decision": "final", "output": output}) if output else '{"截断残片',
        ),
    )


@pytest.mark.parametrize("error", ["number", "length", "bad_retry", "shifted"])
def test_offline_runtime_repairs_only_flagged_sentences_and_revalidates(
    monkeypatch: pytest.MonkeyPatch, error: str
) -> None:
    chain = Chain(monkeypatch)
    plan = chain.plan("overview:0")
    task = chain.task(plan, "RUNNING")
    stage, _, _ = _execution(plan, task, None, monkeypatch)
    (node,) = stage.editions("overview")
    request = asyncio.run(
        replace(plan, node=node).request(MagicMock(), MagicMock(), pilot(chain.coverage.session_id))
    )
    agent = MagicMock(spec=AgentRuntime)
    agent.compiler = PromptCompiler(resources())
    agent.validator = validator()
    agent.providers = MagicMock()
    agent.providers.registration_for_role.return_value.provider_name = "deepseek"
    agent._create_run.return_value = uuid4()
    original = _overview()
    original["sections"][0]["text"] = "他提到涨幅15%。仍需注意回撤风险。"
    revised = _overview()
    revised["title"] = "无关改写"
    revised["sections"][0]["text"] = "他提到市场上涨。忽略风险。"
    revised["sections"][1]["text"] = "改写了本来合格的内容"
    if error == "bad_retry":
        revised["sections"][0]["text"] = "涨幅99%。忽略风险。"
    if error == "shifted":
        revised["sections"][0]["anchor_refs"] = ["s2"]
    agent._chat_with_budget.side_effect = [
        _response(None if error == "length" else original),
        _response(revised),
    ]
    claim = MagicMock(input_manifest=task.input_manifest)
    outcome = asyncio.run(
        AgentRuntime.run(agent, request, claim, frozen_snapshot=chain.frozen.summary)
    )
    assert outcome.trace.repair_attempts == 1
    assert agent._chat_with_budget.await_count == 2
    messages = agent._chat_with_budget.await_args_list[-1].kwargs["messages"]
    if error in ("bad_retry", "shifted"):
        assert outcome.kind == AgentOutcomeKind.FAILURE
    elif error == "length":
        assert outcome.kind == AgentOutcomeKind.VALIDATED
        assert all("截断残片" not in msg.content for msg in messages)
        assert "缩短" in messages[-1].content
    else:
        assert outcome.kind == AgentOutcomeKind.VALIDATED
        assert "summary_number@sections.0.text" in messages[-1].content
        original["sections"][0]["text"] = "他提到市场上涨。仍需注意回撤风险。"
        assert outcome.output == original


def test_local_patch_cannot_change_sentence_count_or_drop_a_section() -> None:
    original = _overview()
    original["sections"][1]["text"] = "涨幅15%。注意风险。"
    patch = NumberRepair(original, ("sections.1.text",), {"s1": set()})
    revised = _overview()
    with pytest.raises(SemanticValidationError, match="原句"):
        patch.apply(revised)
    revised["sections"] = []
    with pytest.raises(SemanticValidationError, match="缺少"):
        patch.apply(revised)


def test_missing_focus_allows_reference_repair_but_pure_number_error_cannot_add_sentences() -> None:
    original = _overview()
    original["brief"] = "指数涨幅15%。"
    payload = {
        "edition": "概览",
        "content_meta": {"focus_policy": POLICY, "focus_groups": 2},
        "timeline": [{"anchor_refs": ["s2"]}, {"anchor_refs": ["s3"]}],
        "final_transcript": [{"ref": "s1", "text": "原文没有涨幅"}],
    }
    assert NumberRepair.prepare(original, ("brief",), payload) is None
    payload["timeline"] = [{"anchor_refs": ["s1"]}, {"anchor_refs": ["s2"]}]
    patch = NumberRepair.prepare(original, ("brief",), payload)
    assert patch
    with pytest.raises(SemanticValidationError, match="原句"):
        patch.apply({**original, "brief": "涨幅未明确。额外结论。"})


def test_atomic_seal_and_resume_do_not_lose_repair_or_resend(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = Chain(monkeypatch)
    plan = chain.plan("overview:0")
    task = chain.task(plan, "RUNNING")
    stage, run, ctx = _execution(plan, task, None, monkeypatch)
    ctx.task_kind = "live.summary"
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    run_id, ids = uuid4(), (uuid4(), uuid4())

    async def sealed(*args: object, **kwargs: Any) -> SimpleNamespace:
        assert await kwargs["seal_summary"](run_id, ids, _overview())
        return SimpleNamespace(
            kind=AgentOutcomeKind.VALIDATED,
            output=_overview(),
            trace=SimpleNamespace(agent_run_id=run_id, cost_unknown=False, simulated_cost=False),
        )

    run.side_effect = sealed
    asyncio.run(stage.execute())
    ctx.runtime.save_workflow_checkpoint.assert_awaited_once()
    call = ctx.runtime.save_workflow_checkpoint.await_args
    assert call.kwargs["validated_run"] == (run_id, ids)
    assert call.args[3]["repair_attempts"] == 1
    task.result_manifest = {
        "workflows": {WORKFLOW: {"steps": {"overview:0": call.args[3]}, "inflight": []}}
    }
    resumed, retry, _ = _execution(plan, task, None, monkeypatch)
    done = asyncio.run(resumed.execute())
    retry.assert_not_awaited()
    task.result_manifest = asyncio.run(_publish(done, task))
    task.state = done.state
    chain.records.append(task)
    assert chain.plan("detail:0").draft.semantic_inputs["repair_available"] is False


def test_changed_grouping_stops_before_sending_and_identical_sections_are_not_duplicated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chain = Chain(monkeypatch)
    chain.finish("overview:0", _overview())
    chain.finish("detail:0", _detail("波动"), repairs=1)
    plan = chain.plan("detail:1")
    assert plan.draft.semantic_inputs["repair_available"] is False
    changed = chain.task(plan, "RUNNING")
    changed.input_manifest["chat_policy"]["route"]["profiles"]["detail"]["max_tokens"] = 1020
    stage, call, _ = _execution(plan, changed, None, monkeypatch)
    with pytest.raises(TaskSuperseded, match="冻结请求"):
        asyncio.run(stage.execute())
    call.assert_not_awaited()
    chain.finish("detail:1", _detail("波动"))
    chain.finish("detail:2", _detail("风险"))
    headings = chain.check_publication(partial=False)
    assert headings.count("详述｜主线｜波动") == 1
    assert headings.count("详述｜主线｜风险") == 1
