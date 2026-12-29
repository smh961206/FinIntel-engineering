"""PT-010 v1.3 逐请求校验和已结算失败接续。只使用离线冻结输入。"""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import Dialect

from finintel.ai.errors import SemanticValidationError
from finintel.ai.models import AgentOutcomeKind, ProviderUsage
from finintel.ai.prompts import PromptCompiler
from finintel.ai.runtime import AgentRuntime
from finintel.ai.scene_routing import FrozenRoute, default_route
from finintel.ai.validation import SemanticContext
from finintel.db.models import Task
from finintel.runtime.errors import RerunNotAllowed
from finintel.runtime.states import TaskState
from finintel.runtime.worker import ExecutionOutcome, WorkerExecutionError
from finintel.timeline import analysis, edition, summary_tasks, transcript_final
from finintel.timeline.analysis import AnalysisHandler, Plan
from finintel.timeline.summary_plan import settled_failures
from finintel.timeline.summary_tasks import (
    WORKFLOW,
    SummaryStage,
    chapter_excerpt,
    chapter_page,
    next_stage,
    pack_pages,
)
from finintel.timeline.summary_view import LOCAL_ASSEMBLY_NOTE, LOCAL_CHAPTER_NOTE, summary_view
from finintel.timeline.transcript_final import NO_TOOLS, FrozenInput, analysis_envelope
from test_ai_prompts import resources, snapshot
from test_ai_strict_validation import validator
from test_analysis_round_policy import pilot
from test_transcript_summary_plan import _coverage, _jobs


def _fixture(count: int = 72) -> FrozenInput:
    return FrozenInput(_coverage(count), snapshot("PT-004"), snapshot("PT-010"), "fixture")


def _task(plan: Plan, state: str) -> Task:
    return Task(
        id=uuid4(),
        kind=plan.draft.kind,
        state=state,
        content_id=plan.content,
        idempotency_key=plan.draft.idempotency_key(),
        input_manifest={
            **plan.draft.manifest(),
            "chat_policy": FrozenRoute(
                code="PT-010", revision=1, route=default_route("PT-010")
            ).model_dump(mode="json"),
        },
        result_manifest={},
    )


def _chapter(refs: list[str]) -> dict[str, Any]:
    return {
        "title": "分章标题",
        "brief": "主线整理",
        "brief_anchor_refs": refs[:1],
        "brief_evidence_refs": [],
        "sections": [
            {
                "heading": "主题",
                "text": "本页概括",
                "kind": "creator_statement",
                "anchor_refs": refs,
                "evidence_refs": [],
            }
        ],
        "limitations": [],
    }


def test_full_page_repair_rejects_partial_citations_and_restores_short_refs() -> None:
    frozen = _fixture(3)
    coverage = frozen.coverage
    node = chapter_page(coverage, coverage.lines)
    plan = Plan(_jobs(coverage)[0], frozen.summary, coverage.content_id, frozen=frozen, node=node)
    request = asyncio.run(plan.request(MagicMock(), MagicMock(), pilot(coverage.session_id)))
    envelope = request.envelope
    refs = [str(line.anchor_id) for line in coverage.lines]
    assert [anchor.ref for anchor in envelope.anchors] == ["s1", "s2", "s3"]
    assert [row["anchor_refs"] for row in envelope.payload["timeline"]] == [["s1"], ["s2"], ["s3"]]
    assert request.limits.max_rounds == 2
    assert request.limits.max_repairs == 1
    context = SemanticContext(envelope, None, NO_TOOLS)
    check = validator()
    with pytest.raises(SemanticValidationError, match=r"uncited_chapter_anchors.*s2, s3"):
        check.semantic("PT-010", _chapter(["s1"]), context, schema_path="report")
    with pytest.raises(SemanticValidationError, match="unknown_ref"):
        check.semantic("PT-010", _chapter(["s1", "s2", "s3", "s4"]), context, schema_path="report")
    corrected = _chapter(["s1", "s2", "s3"])
    check.semantic("PT-010", corrected, context, schema_path="report")
    assert edition.restore(corrected, envelope) == _chapter(refs)
    # 旧版按每个时间轴主题至少一条引用校验，不追溯增加全页约束。
    legacy = analysis_envelope(
        frozen.summary,
        coverage,
        coverage.lines,
        transcript_final.transcript_page_payload(coverage, coverage.lines),
    )
    check.semantic(
        "PT-010", _chapter(refs[:1]), SemanticContext(legacy, None, NO_TOOLS), schema_path="report"
    )


@pytest.mark.parametrize("count", [33, 500])
def test_page_repair_has_complete_checklist_within_runtime_limit(count: int) -> None:
    frozen = _fixture(count)
    coverage = frozen.coverage
    node = chapter_page(coverage, coverage.lines)
    plan = Plan(_jobs(coverage)[0], frozen.summary, coverage.content_id, frozen=frozen, node=node)
    request = asyncio.run(plan.request(MagicMock(), MagicMock(), pilot(coverage.session_id)))
    envelope = request.envelope
    PromptCompiler(resources()).compile(frozen.summary, envelope)
    missing = {3, 4, 10, 19, 21, 26, 27} if count == 33 else set(range(2, count + 1))
    output = _chapter([f"s{i}" for i in range(1, count + 1) if i not in missing])
    with pytest.raises(SemanticValidationError) as error:
        validator().semantic(
            "PT-010", output, SemanticContext(envelope, None, NO_TOOLS), schema_path="report"
        )
    message = str(error.value)
    assert len(message) < 4000
    assert ", ".join(f"s{i}" for i in sorted(missing)) in message
    assert "uncited_timeline" not in message
    assert f"全部 {count} 条" in message


def test_large_page_excerpt_is_schema_valid_and_preserves_every_line() -> None:
    frozen = _fixture(500)
    lines = frozen.coverage.lines
    output = chapter_excerpt(lines)
    validator().validate_output(output, schema=frozen.summary.task.output_schema)
    parts = output["sections"]
    assert len(parts) == 10
    assert [ref for p in parts for ref in p["anchor_refs"]] == [str(x.anchor_id) for x in lines]
    assert "\n".join(p["text"] for p in parts) == "\n".join(x.text for x in lines)
    assert LOCAL_CHAPTER_NOTE in output["limitations"]


@pytest.mark.parametrize("status", ["unknown", "submitted", "reserved"])
def test_unsettled_sibling_blocks_recovery(status: str) -> None:
    frozen = _fixture()
    base = _jobs(frozen.coverage)[0]
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    failed = _task(initial, "FAILED")
    failed.control_reason = "INVALID_ANALYSIS"
    db = AsyncMock()
    db.execute.return_value = [
        (
            failed.id,
            "settled",
            {"finish_reason": "stop", "real_supplier_spend": True},
            "reported",
            {"side_effect_state": "none"},
            None,
        ),
        (failed.id, status, None, None, None, None),
    ]
    truncated, invalid = asyncio.run(settled_failures(db, [failed]))
    assert next_stage(base, frozen, None, [failed], settled=truncated | invalid) is None


def test_lost_attempt_only_reuses_a_confirmed_checkpoint_with_matching_run_and_digest() -> None:
    frozen = _fixture(510)
    base = _jobs(frozen.coverage)[0]
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    task = _task(initial, "FAILED")
    task.control_reason = "INVALID_ANALYSIS"
    run_id = uuid4()
    step = {"digest": frozen.digest, "run_id": str(run_id)}
    task.result_manifest = {"workflows": {WORKFLOW: {"steps": {"chapter_page:0": step}}}}
    receipt = {"finish_reason": "stop", "real_supplier_spend": True}
    lost = (task.id, "settled", receipt, "reported", {"code": "LEASE_EXPIRED"}, run_id)
    failed = (task.id, "settled", receipt, "reported", {"side_effect_state": "confirmed"}, None)
    db = AsyncMock()

    def recovery(*rows: tuple[object, ...]) -> Plan | None:
        db.execute.return_value = list(rows)
        truncated, invalid = asyncio.run(settled_failures(db, [task]))
        return next_stage(base, frozen, None, [task], settled=truncated | invalid)

    assert recovery(lost) is None
    plan = recovery(lost, failed)
    assert plan
    assert not plan.draft.external_side_effects
    assert plan.draft.semantic_inputs["recovered_from_task_id"] == str(task.id)
    query = db.execute.await_args.args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(query.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "task_attempts.state = 'LOST'" in sql
    assert "agent_runs.agent_kind = 'PT-010'" in sql
    assert "agent_runs.state = 'VALIDATED'" in sql
    assert "real_supplier_spend" in sql
    assert recovery((*failed[:2], dict(receipt, real_supplier_spend=False), *failed[3:])) is None
    assert recovery((*failed[:2], {"finish_reason": "stop"}, *failed[3:])) is None
    assert recovery((*lost[:-1], uuid4()), failed) is None
    assert recovery((*lost[:-1], None), failed) is None
    assert recovery((task.id, "unknown", *lost[2:]), failed) is None
    assert (
        recovery((*lost[:2], dict(receipt, real_supplier_spend=False), *lost[3:]), failed) is None
    )
    step["digest"] = "another-revision"
    assert recovery(lost, failed) is None


def _execution(
    plan: Plan, task: Task, prior: Task | None, monkeypatch: pytest.MonkeyPatch
) -> tuple[SummaryStage, AsyncMock, MagicMock]:
    assert plan.frozen
    coverage = plan.frozen.coverage
    ctx = MagicMock()
    ctx.manifest = task.input_manifest
    ctx.runtime.config = None
    ctx.claim.task_id = task.id
    ctx.runtime.get_task = AsyncMock(
        side_effect=lambda key: SimpleNamespace(task=task if key == task.id else prior)
    )
    ctx.runtime.database.session.return_value.__aenter__.return_value = AsyncMock()
    ctx.runtime.database.session.return_value.__aenter__.return_value.scalar.return_value = None
    handler = MagicMock()
    run = AsyncMock()
    handler.stack.runtime.run = run
    handler.stack.runtime.compiler = PromptCompiler(resources())
    handler.stack.validator = validator()
    handler.allowed = AsyncMock(return_value=coverage.content_id)
    handler.pilot = pilot(coverage.session_id)
    for module in (summary_tasks, transcript_final):
        monkeypatch.setattr(module, "ready_coverage", AsyncMock(return_value=coverage))
    if plan.draft.semantic_inputs.get("summary_stage") == "chapters":
        head = SimpleNamespace(id=plan.base) if plan.base else None
        monkeypatch.setattr(summary_tasks, "current", AsyncMock(return_value=(None, head)))
    return SummaryStage(handler, ctx, plan), run, ctx


async def _publish(result: ExecutionOutcome, task: Task) -> dict[str, object]:
    assert result.publish
    return await result.publish(AsyncMock(), task)


def test_scanner_resumes_a_failed_v13_chapter_then_dispatches_overview_and_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _fixture(3)
    coverage = frozen.coverage
    stack = MagicMock()
    stack.runtime.compiler = PromptCompiler(resources())
    stack.validator = validator()
    pilot_config = pilot(coverage.session_id).model_copy(update={"session_id": "account"})
    handler = AnalysisHandler(stack, pilot_config)
    monkeypatch.setattr(handler, "allowed", AsyncMock(return_value=coverage.content_id))
    monkeypatch.setattr(
        handler, "report_snapshots", AsyncMock(return_value=(frozen.rebuild, frozen.summary))
    )
    monkeypatch.setattr(analysis, "freeze_report", AsyncMock(return_value=frozen))
    monkeypatch.setattr(analysis, "current", AsyncMock(return_value=(None, None)))
    monkeypatch.setattr(summary_tasks, "current", AsyncMock(return_value=(None, None)))
    for module in (summary_tasks, transcript_final):
        monkeypatch.setattr(module, "ready_coverage", AsyncMock(return_value=coverage))
    publish = AsyncMock(return_value={"result_version_ids": [str(uuid4())]})
    monkeypatch.setattr(summary_tasks, "publish_report", publish)
    db = AsyncMock()
    db.scalar.return_value = "CLOSED"
    records: list[Task] = []
    db.scalars.return_value = records
    stack.runtime.database.session.return_value.__aenter__.return_value = db
    # 首次派发前新增转写或校对须等待，已有同一摘要与基线后可继续复核。
    db.scalar.side_effect = ["CLOSED", None, uuid4(), "CLOSED", None, None]
    assert asyncio.run(handler.plan(live=False, selected=coverage.session_id)) is None
    plan = asyncio.run(handler.plan(live=False, selected=coverage.session_id))
    db.scalar.side_effect = None
    assert plan
    assert plan.draft.semantic_inputs["summary_stage"] == "chapters"
    failed = _task(plan, "FAILED")
    failed.control_reason = "INVALID_ANALYSIS"
    records.append(failed)
    db.execute.return_value = [
        (
            failed.id,
            "settled",
            {"finish_reason": "stop", "real_supplier_spend": True},
            "reported",
            {"side_effect_state": "none"},
            None,
        )
    ]

    runtime = MagicMock()
    runtime.config = None
    runtime.release_waiting_tasks = AsyncMock()
    runtime.create_task = AsyncMock()
    runtime.save_workflow_checkpoint = AsyncMock()
    pending = MagicMock()
    pending.all.return_value = []
    worker_db = AsyncMock()
    worker_db.scalar.return_value = None
    worker_db.scalars.return_value = pending
    runtime.database.session.return_value.__aenter__.return_value = worker_db
    runtime.get_task = AsyncMock(
        side_effect=lambda key: SimpleNamespace(
            task=next(task for task in records if task.id == key)
        )
    )
    overview = _chapter(["s1"])
    section = overview["sections"][0]
    section.update(heading="结论｜主线", text="集中分析市场判断")
    overview["sections"].append({**section, "heading": "专题｜依据", "text": "说明观察条件"})
    detail = _chapter(["s1"])
    detail["sections"][0].update(heading="详述｜主线｜条件", text="等待条件得到确认")
    run = AsyncMock(
        side_effect=[
            SimpleNamespace(
                kind=AgentOutcomeKind.VALIDATED,
                output=output,
                trace=SimpleNamespace(
                    cost_unknown=False, simulated_cost=False, agent_run_id=uuid4()
                ),
            )
            for output in (overview, detail)
        ]
    )
    stack.runtime.run = run
    for phase in ("chapters", "overview", "detail"):
        task_id = uuid4()
        runtime.create_task.return_value = SimpleNamespace(task=SimpleNamespace(id=task_id))
        assert (
            asyncio.run(handler.scan(runtime, live=False, selected=coverage.session_id)) == task_id
        )
        assert runtime.create_task.await_args
        draft = runtime.create_task.await_args.args[0]
        assert draft.semantic_inputs["summary_stage"] == phase
        assert draft.external_side_effects == (phase != "chapters")
        task = _task(replace(plan, draft=draft), "RUNNING")
        task.id = task_id
        task.result_manifest = {"workflows": {WORKFLOW: {}}}
        records.append(task)
        ctx = MagicMock(task_kind=task.kind, runtime=runtime, manifest=task.input_manifest)
        ctx.claim.task_id = task.id
        outcome = asyncio.run(handler.execute(ctx))
        task.result_manifest = asyncio.run(_publish(outcome, task))
        task.state = outcome.state
        if phase == "chapters":
            run.assert_not_awaited()
    assert records[-1].state == TaskState.SUCCESS
    assert run.await_count == 2
    assert asyncio.run(handler.scan(runtime, live=False, selected=coverage.session_id)) is None
    assert runtime.create_task.await_count == 3
    publish.assert_awaited_once()
    assert publish.await_args
    report = publish.await_args.args[1]
    assert LOCAL_CHAPTER_NOTE in report.limitations
    assert failed.state == "FAILED"


@pytest.mark.parametrize(
    ("state", "reason"),
    [
        ("FAILED", "INVALID_ANALYSIS"),
        ("FAILED", "UNKNOWN_EXTERNAL_EFFECT"),
        ("RETRY_WAITING", "unknown_external_side_effect"),
    ],
)
def test_settled_page_failure_reuses_checkpoint_and_advances_once(
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    reason: str,
) -> None:
    frozen = _fixture(510)
    coverage = frozen.coverage
    base = _jobs(coverage)[0]
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    failed = _task(initial, state)
    failed.control_reason = reason
    pages = pack_pages(coverage, default_route("PT-010").resolve("chapter_page").max_tokens)
    assert len(pages) == 2
    completed = chapter_excerpt(pages[0])
    completed.update(title="已校验分页", limitations=[])
    saved = {"output": completed, "run_id": str(uuid4()), "digest": frozen.digest}
    failed.result_manifest = {
        "workflows": {
            WORKFLOW: {"steps": {"chapter_page:0": saved}, "inflight": ["chapter_page:1"]}
        }
    }
    db = AsyncMock()
    db.execute.return_value = [
        (
            failed.id,
            "settled",
            {"finish_reason": "stop", "real_supplier_spend": True},
            "reported",
            {"side_effect_state": "none"},
            None,
        )
    ]
    if reason != "INVALID_ANALYSIS":
        failed.result_manifest["failure"] = {"side_effect_state": "unknown"}
        assert asyncio.run(settled_failures(db, [failed])) == (set(), set())
        db.execute.return_value.append(
            (
                failed.id,
                "settled",
                {"real_supplier_spend": True},
                "reconciled",
                {"side_effect_state": "unknown"},
                None,
            )
        )
        db.scalar.side_effect = [False, False, False, True]
        assert asyncio.run(settled_failures(db, [failed])) == (set(), set())
    truncated, invalid = asyncio.run(settled_failures(db, [failed]))
    settled = truncated | invalid
    recovery = next_stage(base, frozen, None, [failed], settled=settled)
    assert recovery
    assert not recovery.draft.external_side_effects
    assert recovery.draft.semantic_inputs["recovered_from_task_id"] == str(failed.id)
    current = _task(recovery, "RUNNING")
    repeat = next_stage(base, frozen, None, [failed, current], settled=settled)
    assert repeat
    assert repeat.draft.idempotency_key() == current.idempotency_key
    stage, run, _ = _execution(recovery, current, failed, monkeypatch)
    result = asyncio.run(stage.execute())
    assert result.state == TaskState.SUCCESS
    current.result_manifest = asyncio.run(_publish(result, current))
    current.state = result.state
    assert current.result_manifest["source_task_id"] == str(failed.id)
    assert current.result_manifest["run_ids"] == []
    assert current.result_manifest["source_runs"] == [saved["run_id"]]
    workflows = current.result_manifest["workflows"]
    assert isinstance(workflows, dict)
    steps = workflows[WORKFLOW]["steps"]
    assert steps["chapter_page:0"] == saved
    assert "run_id" not in steps["chapter_page:1"]
    assert steps["chapter_page:1"]["output"] == chapter_excerpt(pages[1])
    assert failed.result_manifest["workflows"][WORKFLOW]["inflight"] == ["chapter_page:1"]
    run.assert_not_called()
    following = next_stage(base, frozen, None, [failed, current], settled=settled)
    assert following
    assert following.draft.semantic_inputs["summary_stage"] == "overview"
    assert following.source_runs == (saved["run_id"],)
    assert following.leaf_chapters == (completed, chapter_excerpt(pages[1]))
    current.state = "FAILED"
    assert next_stage(base, frozen, None, [failed, current], settled=settled) is None


@pytest.mark.parametrize("phase", ["overview", "detail"])
def test_failed_edition_publishes_only_checked_material_with_diagnostics(
    phase: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = _fixture(3)
    coverage = frozen.coverage
    base = _jobs(coverage)[0]
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    chapters = _task(initial, "SUCCESS")
    output = _chapter([str(line.anchor_id) for line in coverage.lines])
    step = {"digest": frozen.digest, "output": output, "run_id": str(uuid4())}
    chapters.result_manifest = {
        "chapters": [output],
        "workflows": {WORKFLOW: {"steps": {"chapter_page:0": step}}},
        "run_ids": [step["run_id"]],
    }
    records = [chapters]
    if phase == "detail":
        overview = next_stage(base, frozen, None, records, settled=set())
        assert overview
        done = _task(overview, "SUCCESS")
        section = output["sections"][0]
        done.result_manifest = {
            "output": {
                **output,
                "title": "市场与风险",
                "brief": "已校验概览",
                "sections": [
                    {**section, "heading": "结论｜判断", "text": "结论正文"},
                    {**section, "heading": "专题｜原因", "text": "专题正文"},
                ],
            },
            "run_ids": [str(uuid4())],
        }
        records.append(done)
    selected = next_stage(base, frozen, None, records, settled=set())
    assert selected
    assert selected.draft.semantic_inputs["summary_stage"] == phase
    failed = _task(selected, "FAILED")
    failed.control_reason = "ANALYSIS_FAILED"
    records.append(failed)
    recovery = next_stage(base, frozen, None, records, settled={failed.idempotency_key})
    assert recovery
    assert not recovery.draft.external_side_effects
    current = _task(recovery, "RUNNING")
    stage, run, _ = _execution(recovery, current, failed, monkeypatch)
    publish = AsyncMock(return_value={"result_version_ids": [str(uuid4())]})
    monkeypatch.setattr(summary_tasks, "publish_report", publish)
    result = asyncio.run(stage.execute())
    assert result.state == TaskState.SUCCESS
    asyncio.run(_publish(result, current))
    assert publish.await_args is not None
    report = publish.await_args.args[1]
    assert publish.await_args.args[-1] is None
    run.assert_not_called()
    view = summary_view(report, session_id=coverage.session_id, content_id=coverage.content_id)
    assert not coverage.partial
    assert LOCAL_ASSEMBLY_NOTE in view.limitations
    assert view.citations == coverage.lines
    publish.return_value = {"result_version_ids": []}
    with pytest.raises(ValueError, match="本次发布版本"):
        asyncio.run(_publish(result, current))
    if phase == "detail":
        assert view.title == "市场与风险"
        assert view.brief.heading == "主题摘要"
        assert [item.heading for item in view.sections] == ["结论｜判断", "专题｜原因", "主题"]
    else:
        assert view.title == "下播分章汇编"
        assert view.brief.heading == "核心摘要"


def test_rejected_host_output_clears_only_its_inflight_step(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _fixture(3)
    coverage = frozen.coverage
    plan = next_stage(_jobs(coverage)[0], frozen, None, [], settled=set())
    assert plan
    stage, run, ctx = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    ctx.runtime.abort_workflow_step = AsyncMock()
    run.return_value = SimpleNamespace(
        kind=AgentOutcomeKind.VALIDATED,
        output=_chapter(["s1"]),
        trace=SimpleNamespace(cost_unknown=False, simulated_cost=False),
    )
    with pytest.raises(WorkerExecutionError) as error:
        asyncio.run(stage.call("chapter_page:0", chapter_page(coverage, coverage.lines)))
    assert error.value.code == "INVALID_ANALYSIS"
    assert error.value.side_effect_state == "confirmed"
    ctx.runtime.abort_workflow_step.assert_awaited_once_with(
        stage.context.claim, WORKFLOW, "chapter_page:0", side_effect_state="confirmed"
    )


@pytest.mark.parametrize("repaired", [True, False])
@pytest.mark.parametrize("fault", ["omission", "number", "points", "overflow"])
def test_page_citation_repair_runs_once_in_real_agent_loop(repaired: bool, fault: str) -> None:
    frozen = _fixture(2)
    coverage = frozen.coverage
    page = chapter_page(coverage, coverage.lines)
    base = replace(_jobs(coverage)[0], handler="live.analysis")
    plan = Plan(base, frozen.summary, coverage.content_id, frozen=frozen, node=page)
    request = asyncio.run(plan.request(MagicMock(), MagicMock(), pilot(coverage.session_id)))
    claim = MagicMock(input_manifest=_task(plan, "RUNNING").input_manifest)
    agent = MagicMock(spec=AgentRuntime)
    agent.compiler = PromptCompiler(resources())
    agent.validator = validator()
    agent.providers = MagicMock()
    agent.providers.registration_for_role.return_value.provider_name = "deepseek"
    agent._create_run.return_value = uuid4()

    def response(correct: bool) -> SimpleNamespace:
        result = _chapter(["s1", "s2"])
        if not correct:
            if fault == "omission":
                result = _chapter(["s1"])
            elif fault in ("number", "points"):
                result["sections"][0]["text"] = (
                    "未证实的涨幅15%" if fault == "number" else "上证3500点"
                )
            else:
                result["sections"][0]["anchor_refs"] = ["s1"] * 50 + ["s2"]
        return SimpleNamespace(
            reservation_id=uuid4(),
            cost_unknown=False,
            simulated_cost=False,
            response=SimpleNamespace(
                usage=ProviderUsage(),
                finish_reason="stop",
                content=json.dumps({"decision": "final", "output": result}),
            ),
        )

    agent._chat_with_budget.side_effect = [
        response(False),
        response(repaired),
    ]
    outcome = asyncio.run(AgentRuntime.run(agent, request, claim, frozen_snapshot=frozen.summary))
    assert outcome.kind == (AgentOutcomeKind.VALIDATED if repaired else AgentOutcomeKind.FAILURE)
    assert outcome.trace.repair_attempts == 1
    assert agent._chat_with_budget.await_count == 2
    original, retry = agent._chat_with_budget.await_args_list
    assert "anchor_coverage" in original.kwargs["messages"][-1].content
    feedback = retry.kwargs["messages"][-1].content
    if fault == "omission":
        assert "uncited_chapter_anchors" in feedback
        assert "s2" in feedback
    elif fault in ("number", "points"):
        assert "summary_number@sections.0.text" in feedback
        assert "15%" not in feedback
        assert "3500" not in feedback
    else:
        assert "sections.0.anchor_refs" in feedback
        assert "每节最多 50 条" in feedback
        assert "拆成多个小节" in feedback
        assert "s1" not in feedback


@pytest.mark.parametrize(
    ("status", "code", "effect"),
    [
        ("settled", "INVALID_ANALYSIS", "confirmed"),
        ("unknown", "UNKNOWN_EXTERNAL_EFFECT", "unknown"),
        ("submitted", "UNKNOWN_EXTERNAL_EFFECT", "unknown"),
    ],
)
def test_reclaimed_incomplete_step_never_resends(
    status: str, code: str, effect: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = _fixture(3)
    plan = next_stage(_jobs(frozen.coverage)[0], frozen, None, [], settled=set())
    assert plan
    stage, run, ctx = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    db = ctx.runtime.database.session.return_value.__aenter__.return_value
    db.scalar.return_value = status
    with pytest.raises(WorkerExecutionError) as error:
        asyncio.run(stage.execute())
    assert error.value.code == code
    assert error.value.side_effect_state == effect
    run.assert_not_called()


def test_detail_after_local_merge_keeps_diagnostics(monkeypatch: pytest.MonkeyPatch) -> None:
    frozen = _fixture(3)
    coverage = frozen.coverage
    base = _jobs(coverage)[0]
    refs = [str(line.anchor_id) for line in coverage.lines]
    draft = replace(base, semantic_inputs={**base.semantic_inputs, "summary_stage": "detail"})
    overview = _chapter(refs)
    overview["sections"][0]["heading"] = "结论｜判断"
    plan = Plan(
        draft,
        frozen.summary,
        coverage.content_id,
        frozen=frozen,
        chapters=(chapter_excerpt(coverage.lines),),
        leaf_chapters=(_chapter(refs),),
        overview=overview,
    )
    current = _task(plan, "RUNNING")
    current.result_manifest = {"workflows": {WORKFLOW: {}}}
    stage, run, ctx = _execution(plan, current, None, monkeypatch)
    monkeypatch.setattr(summary_tasks, "current", AsyncMock(return_value=(None, None)))
    publish = AsyncMock(return_value={"result_version_ids": [str(uuid4())]})
    monkeypatch.setattr(summary_tasks, "publish_report", publish)
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    detail = _chapter(["s1"])
    detail["sections"][0].update(heading="详述｜观点｜条件", text="需要满足约束")
    run.return_value = SimpleNamespace(
        kind=AgentOutcomeKind.VALIDATED,
        output=detail,
        trace=SimpleNamespace(cost_unknown=False, simulated_cost=False, agent_run_id=uuid4()),
    )
    result = asyncio.run(stage.execute())
    assert result.state == TaskState.SUCCESS
    asyncio.run(_publish(result, current))
    assert publish.await_args is not None
    report = publish.await_args.args[1]
    view = summary_view(report, session_id=coverage.session_id, content_id=coverage.content_id)
    assert not coverage.partial
    assert LOCAL_CHAPTER_NOTE in view.limitations


def test_manual_preview_requires_the_original_reconciled_hold_and_matching_recovery(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from finintel.timeline import manual

    frozen = _fixture(3)
    initial = next_stage(_jobs(frozen.coverage)[0], frozen, None, [], settled=set())
    assert initial
    held = _task(initial, "RETRY_WAITING")
    held.control = "none"
    held.control_reason = "unknown_external_side_effect"
    chapter = _task(initial, "PARTIAL_SUCCESS")
    report = MagicMock(coverage=frozen.coverage, input_hash=frozen.digest)
    db = AsyncMock()
    db.scalars.return_value = [held]
    db.scalar.return_value = chapter.id
    receipts = AsyncMock(return_value=(set(), set()))
    monkeypatch.setattr(manual, "settled_failures", receipts)

    def allowed() -> bool:
        return asyncio.run(manual.only_recovered_holds(db, chapter, report))

    assert not allowed()
    receipts.return_value = (set(), {held.idempotency_key})
    assert allowed()
    db.scalar.return_value = None
    assert not allowed()
    db.scalar.return_value = chapter.id
    held.result_manifest["resend_ledger_id"] = str(uuid4())
    assert not allowed()
    held.result_manifest.clear()
    held.input_manifest["semantic_inputs"] = {
        **held.input_manifest["semantic_inputs"],
        "base": str(uuid4()),
    }
    assert not allowed()


@pytest.mark.parametrize("resume", ["fresh", "same_task", "FAILED", "CANCELLED", "conflicting"])
def test_manual_regeneration_reuses_published_pages_after_local_assembly(
    monkeypatch: pytest.MonkeyPatch, resume: str
) -> None:
    from finintel import live_reprocess
    from finintel.db.models import DocumentVersion
    from finintel.timeline import manual

    frozen = _fixture(3)
    coverage = frozen.coverage
    sid, cid = coverage.session_id, coverage.content_id
    base = replace(_jobs(coverage)[0], handler="live.analysis")
    chapter_plan = next_stage(base, frozen, None, [], settled=set())
    assert chapter_plan
    chapter = _task(chapter_plan, "SUCCESS")
    page = _chapter([str(line.anchor_id) for line in coverage.lines])
    step = {"digest": frozen.digest, "run_id": str(uuid4()), "output": page}
    chapter.result_manifest = {
        "workflows": {WORKFLOW: {"steps": {"chapter_page:0": step}, "inflight": []}},
        "run_ids": [step["run_id"]],
        "chapters": [page],
    }
    overview_plan = next_stage(base, frozen, None, [chapter], settled=set())
    assert overview_plan
    prior = _task(overview_plan, "FAILED")
    prior.control_reason = "INVALID_ANALYSIS"
    recovery = next_stage(base, frozen, None, [chapter, prior], settled={prior.idempotency_key})
    assert recovery
    publisher = _task(recovery, "RUNNING")
    stage, no_calls, _ = _execution(recovery, publisher, prior, monkeypatch)
    version = uuid4()
    publish = AsyncMock(return_value={"result_version_ids": [str(version)], "partial": True})
    monkeypatch.setattr(summary_tasks, "publish_report", publish)
    outcome = asyncio.run(stage.execute())
    publisher.result_manifest = asyncio.run(_publish(outcome, publisher))
    publisher.state = outcome.state
    no_calls.assert_not_awaited()
    assert publish.await_args
    report = publish.await_args.args[1]
    head = DocumentVersion(
        id=version,
        origin="ai",
        agent_run_id=None,
        input_hash=frozen.digest,
        payload={
            **report.model_dump(mode="json"),
            "task_id": str(publisher.id),
            "simulated": False,
        },
    )
    for module in (manual, live_reprocess, summary_tasks):
        monkeypatch.setattr(module, "current", AsyncMock(return_value=(None, head)))
        monkeypatch.setattr(module, "ready_coverage", AsyncMock(return_value=coverage))
    monkeypatch.setattr(live_reprocess, "authorized_session", AsyncMock(return_value=sid))
    preview_db = AsyncMock()
    preview_db.scalar.side_effect = [
        SimpleNamespace(content_id=cid, state="CLOSED"),
        None,
        None,
        publisher,
        False,
    ]
    preview_db.scalars.side_effect = [[chapter], []]
    preview = asyncio.run(
        live_reprocess.prepare(
            preview_db, sid, live_reprocess.LiveReprocessRequest(stage="summary")
        )
    )
    assert "分别调用模型" in preview.preview.cost
    assert preview.draft.semantic_inputs["chapter_task_id"] == str(chapter.id)
    assert preview.draft.external_side_effects
    assert "recovered_from_task_id" not in preview.draft.semantic_inputs
    statement = preview_db.scalars.await_args_list[0].args[0]
    dialect: type[Dialect] = postgresql.dialect
    sql = str(statement.compile(dialect=dialect(), compile_kwargs={"literal_binds": True}))
    assert "IS NOT DISTINCT FROM NULL" in sql
    assert "chapters" in sql

    job = _task(replace(recovery, draft=preview.draft), "RUNNING")
    job.rerun_of_task_id = publisher.id
    overview = _chapter(["s1"])
    first = overview["sections"][0]
    first.update(heading="结论｜主线", text="集中分析市场判断")
    overview["sections"].append({**first, "heading": "专题｜依据", "text": "说明观察条件"})
    detail = _chapter(["s1"])
    detail["sections"][0].update(heading="详述｜主线｜条件", text="等待条件得到确认")
    if resume != "fresh":
        completed: dict[str, Any] = {
            **step,
            "output": edition.restore(
                overview,
                asyncio.run(
                    replace(chapter_plan, node=chapter_page(coverage, coverage.lines)).request(
                        MagicMock(), MagicMock(), pilot(sid)
                    )
                ).envelope,
            ),
            "run_id": str(uuid4()),
        }
        job.result_manifest = {
            "workflows": {WORKFLOW: {"steps": {"overview:0": completed}, "inflight": []}}
        }
    else:
        job.result_manifest = {"workflows": {WORKFLOW: {}}}
    retry = resume in ("FAILED", "CANCELLED", "conflicting")
    if retry:
        previous = job
        previous.state = "CANCELLED" if resume == "CANCELLED" else "FAILED"
        previous.control_reason = "user_cancelled" if resume == "CANCELLED" else "INVALID_ANALYSIS"
        receipts = [(completed["run_id"], "overview", "settled", "reported", True)]
        if resume == "conflicting":
            # 详述单页合格，但与概览重复。上次失败后不能反复用同一组检查点汇编。
            conflict = {
                **completed,
                "run_id": str(uuid4()),
                "output": {
                    **completed["output"],
                    "sections": [
                        {**completed["output"]["sections"][0], "heading": "详述｜主线｜条件"}
                    ],
                },
            }
            previous.result_manifest["workflows"][WORKFLOW]["steps"]["detail:0"] = conflict
            receipts.append((conflict["run_id"], "detail", "settled", "reported", True))

        def configure(db: AsyncMock) -> None:
            db.scalar.side_effect = [
                SimpleNamespace(content_id=cid, state="CLOSED"),
                None,
                None,
                publisher,
                False,
                False,  # 历次重算没有未决预留
                False,
            ]
            db.scalars.side_effect = [[chapter], [previous]]
            db.execute.return_value = receipts

        async def freeze(db: AsyncMock, manifest: dict[str, object]) -> None:
            manifest["chat_policy"] = previous.input_manifest["chat_policy"]

        monkeypatch.setattr(manual, "freeze_task_route", freeze)
        req = live_reprocess.LiveReprocessRequest(stage="summary")
        configure(preview_db)
        again = asyncio.run(live_reprocess.prepare(preview_db, sid, req))
        assert again.preview.digest != preview.preview.digest
        assert again.draft.idempotency_key() != preview.draft.idempotency_key()
        assert again.draft.semantic_inputs["retry_after"] == str(previous.id)
        if resume == "conflicting":
            assert "1 页详述" in again.preview.cost
            assert "计费" in again.preview.cost
            assert again.draft.semantic_inputs["conflicting_detail_pages"] == ["detail:0"]
            assert previous.result_manifest["workflows"][WORKFLOW]["steps"]["detail:0"] == conflict
        else:
            assert "仅缺失的详述页" in again.preview.cost
        job = _task(replace(recovery, draft=again.draft), "RUNNING")
        job.rerun_of_task_id = publisher.id
        runtime = MagicMock()
        replay = runtime.database.session.return_value.__aenter__.return_value
        replay.scalar = AsyncMock(return_value=previous)
        runtime._create_task_transaction = AsyncMock()
        old_confirmation = req.model_copy(update={"confirm": preview.preview.digest})
        assert (
            asyncio.run(live_reprocess.reprocess(runtime, sid, old_confirmation)).task_id
            == previous.id
        )
        runtime._create_task_transaction.assert_not_awaited()
        new_confirmation = req.model_copy(update={"confirm": again.preview.digest})
        runtime._create_task_transaction.return_value = SimpleNamespace(task=job)
        configure(replay)
        replay.scalar.side_effect = [
            None,
            SimpleNamespace(content_id=cid, state="CLOSED"),
            None,
            None,
            publisher,
            False,
            False,  # 重新确认时复查历次预留
            False,
            job,
        ]
        for _ in range(2):
            confirmed = asyncio.run(live_reprocess.reprocess(runtime, sid, new_confirmation))
            assert confirmed.task_id == job.id
        runtime._create_task_transaction.assert_awaited_once()
        configure(preview_db)
        preview_db.execute.return_value = [
            (completed["run_id"], "overview", "settled", "reported", False)
        ]
        with pytest.raises(ValueError, match="费用未核实"):
            asyncio.run(live_reprocess.prepare(preview_db, sid, req))
        configure(preview_db)
        preview_db.scalar.side_effect = [
            SimpleNamespace(content_id=cid, state="CLOSED"),
            None,
            None,
            publisher,
            False,
            False,
            True,
        ]
        with pytest.raises(RerunNotAllowed, match="先核对费用"):
            asyncio.run(live_reprocess.prepare(preview_db, sid, req))
    _, run, ctx = _execution(recovery, job, None, monkeypatch)
    ctx.task_kind = "live.summary"
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    db = ctx.runtime.database.session.return_value.__aenter__.return_value
    db.get.return_value = publisher
    db.scalars.return_value = [chapter]
    if retry:
        db.scalars.side_effect = [[chapter], [previous]]
        db.execute.return_value = receipts
    stack = MagicMock()
    stack.runtime.compiler = PromptCompiler(resources())
    stack.runtime.run = run
    stack.validator = validator()
    run.side_effect = [
        SimpleNamespace(
            kind=AgentOutcomeKind.VALIDATED,
            output=output,
            trace=SimpleNamespace(cost_unknown=False, simulated_cost=False, agent_run_id=uuid4()),
        )
        for output in ([overview, detail] if resume == "fresh" else [detail])
    ]
    handler = manual.ManualReport(stack, pilot(sid))
    monkeypatch.setattr(handler, "allowed", AsyncMock(return_value=cid))
    monkeypatch.setattr(
        handler, "report_snapshots", AsyncMock(return_value=(frozen.rebuild, frozen.summary))
    )
    monkeypatch.setattr(manual, "freeze_report", AsyncMock(return_value=frozen))
    new_publish = AsyncMock(return_value={"result_version_ids": [str(uuid4())], "partial": False})
    monkeypatch.setattr(summary_tasks, "publish_report", new_publish)
    result = asyncio.run(handler.execute(ctx))
    assert result.state == TaskState.SUCCESS
    receipt = asyncio.run(_publish(result, job))
    assert receipt["source_runs"] == [step["run_id"]] + ([completed["run_id"]] if retry else [])
    profiles = [call.args[0].extra_metadata["request_profile"] for call in run.await_args_list]
    assert profiles == (["overview", "detail"] if resume == "fresh" else ["detail"])
    assert new_publish.await_args
    assert new_publish.await_args.args[2] == version
    assert new_publish.await_args.args[3] == job.id
    assert new_publish.await_args.args[4] is not None
    assert LOCAL_ASSEMBLY_NOTE not in new_publish.await_args.args[1].limitations
    db.scalars.side_effect = None
    for bad in ([], [chapter, chapter]):
        db.scalars.return_value = bad
        with pytest.raises(ValueError, match="唯一"):
            asyncio.run(manual.published_chapters(db, head, publisher, report))
    db.scalars.return_value = [chapter]
    publisher.input_manifest = {**publisher.input_manifest, "external_side_effects": True}
    with pytest.raises(ValueError, match="发布凭据"):
        asyncio.run(manual.published_chapters(db, head, publisher, report))


def test_detail_groups_only_own_their_request_and_reuse_prior_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _fixture(3)
    coverage = frozen.coverage
    base = _jobs(coverage)[0]
    records: list[Task] = []
    prior: list[str] = []
    publish = AsyncMock(return_value={"result_version_ids": [str(uuid4())]})
    monkeypatch.setattr(summary_tasks, "publish_report", publish)
    for index, key in enumerate(
        ("chapter_page:0", "overview:0", "detail:0", "detail:1", "detail:2")
    ):
        plan = next_stage(base, frozen, None, records, settled=set())
        assert plan
        assert plan.draft.semantic_inputs["request_key"] == key
        task = _task(plan, "RUNNING")
        task.input_manifest["chat_policy"]["route"]["profiles"]["detail"]["max_tokens"] = 660
        stage, run, ctx = _execution(plan, task, None, monkeypatch)
        ctx.runtime.save_workflow_checkpoint = AsyncMock()
        output = _chapter(["s1"])
        if index == 0:
            output = _chapter(["s1", "s2", "s3"])
        elif index == 1:
            output["sections"] = [
                {**output["sections"][0], "heading": label, "text": label + "内容"}
                for label in ("结论｜观点", "专题｜案例", "要点｜条件")
            ]
        else:
            output["sections"][0].update(heading=f"详述｜观点｜依据{index}", text=f"论述{index}")
        run_id = uuid4()
        run.return_value = SimpleNamespace(
            kind=AgentOutcomeKind.VALIDATED,
            output=output,
            trace=SimpleNamespace(cost_unknown=False, simulated_cost=False, agent_run_id=run_id),
        )
        result = asyncio.run(stage.execute())
        run.assert_awaited_once()
        task.state = result.state
        task.result_manifest = {"workflows": {WORKFLOW: {"steps": {key: stage.saved[key]}}}}
        task.result_manifest = (
            asyncio.run(_publish(result, task)) if result.publish else result.result_manifest
        )
        assert task.result_manifest["run_ids"] == [str(run_id)]
        assert task.result_manifest["source_runs"] == prior
        prior.append(str(run_id))
        records.append(task)
    publish.assert_awaited_once()
    assert publish.await_args
    assert str(publish.await_args.args[-1]) == prior[-1]


def test_automatic_template_regression_never_dispatches_old_timeline(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _fixture(3)
    monkeypatch.setattr(frozen.summary.task, "body", "旧模板")
    sid = frozen.coverage.session_id
    stack = MagicMock()
    handler = AnalysisHandler(stack, pilot(sid).model_copy(update={"session_id": "account"}))
    monkeypatch.setattr(handler, "allowed", AsyncMock(return_value=frozen.coverage.content_id))
    monkeypatch.setattr(
        handler, "report_snapshots", AsyncMock(return_value=(frozen.rebuild, frozen.summary))
    )
    monkeypatch.setattr(analysis, "freeze_report", AsyncMock(return_value=frozen))
    monkeypatch.setattr(analysis, "current", AsyncMock(return_value=(None, None)))
    db = AsyncMock()
    db.scalar.side_effect = ["CLOSED", None, None]
    db.scalars.return_value = []
    stack.runtime.database.session.return_value.__aenter__.return_value = db
    with pytest.raises(ValueError, match="已阻止旧时间轴"):
        asyncio.run(handler.plan(live=False, selected=sid))
    stack.runtime.run.assert_not_called()


def test_unit_seals_validated_output_before_return(monkeypatch: pytest.MonkeyPatch) -> None:
    from finintel.runtime.errors import TaskSuperseded

    frozen = _fixture(2)
    coverage = frozen.coverage
    plan = next_stage(_jobs(coverage)[0], frozen, None, [], settled=set())
    assert plan
    stage, run, ctx = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    ctx.task_kind = "live.summary"
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    key = "chapter_page:0"
    node = chapter_page(coverage, coverage.lines)
    run_id = uuid4()
    ids = (uuid4(),)

    async def answer(*args: Any, **kwargs: Any) -> Any:
        seal = kwargs["seal_summary"]
        assert not await seal(run_id, ids, _chapter(["s1"]))
        ctx.runtime.save_workflow_checkpoint.assert_not_awaited()
        value = _chapter(["s1", "s2"])
        assert await seal(run_id, ids, value)
        ctx.runtime.save_workflow_checkpoint.assert_awaited_once()
        return SimpleNamespace(
            kind=AgentOutcomeKind.VALIDATED,
            output=value,
            trace=SimpleNamespace(cost_unknown=False, simulated_cost=False),
        )

    run.side_effect = answer
    first = asyncio.run(stage.call(key, node))
    assert asyncio.run(stage.call(key, node)) == first
    run.assert_awaited_once()
    ctx.runtime.save_workflow_checkpoint.assert_awaited_once_with(
        ctx.claim, WORKFLOW, key, stage.saved[key], validated_run=(run_id, ids)
    )
    stage.saved.clear()
    monkeypatch.setattr(
        summary_tasks, "current", AsyncMock(return_value=(None, SimpleNamespace(id=uuid4())))
    )
    with pytest.raises(TaskSuperseded):
        asyncio.run(stage.call(key, node))
    run.assert_awaited_once()


def test_historical_frozen_audio_does_not_rebill_after_gap_projection() -> None:
    from finintel.db.models import DocumentVersion
    from finintel.timeline.late_tail import may_summarize

    db = AsyncMock()
    db.scalar.return_value = {"state": "FROZEN"}
    assert not asyncio.run(may_summarize(db, _fixture(), DocumentVersion(origin="ai")))
