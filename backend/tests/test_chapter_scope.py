"""M1-07/08 分章任务展示。只使用冻结合成输入和本地补救，不调用供应商。"""

import asyncio
from copy import deepcopy
from dataclasses import replace
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from finintel.db.models import Task
from finintel.runtime.task_context import read_summary_results, task_scope
from finintel.timeline.coverage import Missing
from finintel.timeline.summary_tasks import WORKFLOW, chapter_material, next_stage
from finintel.timeline.transcript_final import FrozenInput
from test_summary_stage_recovery import _execution, _fixture, _publish, _task
from test_transcript_summary_plan import _jobs


@pytest.fixture(scope="module")
def frozen_seven() -> FrozenInput:
    frozen = _fixture(14)
    lines = frozen.coverage.lines
    gaps = tuple(
        Missing(
            start_ms=lines[i - 1].end_ms,
            end_ms=lines[i].start_ms,
            reason="ASR_MISSING",
            precision="SEGMENT",
        )
        for i in range(2, 14, 2)
    )
    return replace(
        frozen, coverage=frozen.coverage.model_copy(update={"gaps": gaps, "partial": True})
    )


@pytest.fixture(scope="module")
def seven(frozen_seven: FrozenInput) -> Task:
    frozen = frozen_seven
    base = _jobs(frozen.coverage)[0]
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    failed = _task(initial, "FAILED")
    plan = next_stage(base, frozen, None, [failed], settled={failed.idempotency_key})
    assert plan
    current = _task(plan, "RUNNING")
    with pytest.MonkeyPatch.context() as patch:
        stage, run, _ = _execution(plan, current, failed, patch)
        outcome = asyncio.run(stage.execute())
        current.result_manifest = asyncio.run(_publish(outcome, current))
        current.state = outcome.state
        run.assert_not_called()
    assert len(_steps(current)) == 7
    return current


def _steps(task: Task) -> dict[str, Any]:
    steps: dict[str, Any] = task.result_manifest["workflows"][WORKFLOW]["steps"]
    return steps


@pytest.mark.parametrize("missing", [6, 0, 3])
def test_missing_page_is_not_complete(seven: Task, missing: int) -> None:
    task = deepcopy(seven)
    assert task_scope(task) == "分章整理 · 已处理 7/7 页 · 本地摘录"
    del _steps(task)[f"chapter_page:{missing}"]
    assert task.state == "SUCCESS"
    assert task_scope(task) == "分章整理 · 已处理 6/7 页 · 本地摘录"


def test_simulated_missing_input_keeps_legacy_mode() -> None:
    task = Task(kind="runtime.fake", input_manifest={"fake_mode": "partial_success"})
    assert task_scope(task) == "模拟场景 · 输入缺失"
    assert task.input_manifest["fake_mode"] == "partial_success"


def test_old_recovery_needs_external_verification(seven: Task) -> None:
    task = deepcopy(seven)
    del task.result_manifest["chapter_plan"]
    assert task_scope(task) == "分章整理 · 已处理 7 页 · 本地摘录"
    task.state = "PARTIAL_SUCCESS"
    assert task_scope(task, delivered=True) == "分章整理 · 已处理 7/7 页 · 本地摘录"
    task.result_manifest["source_task_id"] = str(uuid4())
    assert task_scope(task, delivered=True) == "分章整理 · 已处理 7 页 · 本地摘录"
    task.state = "SUCCESS"
    del _steps(task)["chapter_page:6"]
    assert task_scope(task, delivered=True) == "分章整理 · 已处理 6 页 · 本地摘录"


@pytest.mark.parametrize("fault", ["digest", "duplicate", "anchor", "brief", "empty", "run"])
def test_invalid_or_shifted_checkpoint_not_counted(seven: Task, fault: str) -> None:
    task = deepcopy(seven)
    steps = _steps(task)
    step = steps["chapter_page:1"]
    if fault == "digest":
        step["digest"] = "earlier"
    elif fault == "duplicate":
        steps["chapter_page:1"] = steps["chapter_page:0"]
    elif fault == "anchor":
        step["output"]["sections"][0]["anchor_refs"].pop()
    elif fault == "brief":
        step["output"]["brief_anchor_refs"] = [str(uuid4())]
    elif fault == "empty":
        step["output"]["sections"][0]["text"] = "  "
    else:
        step["local"] = False
        step["run_id"] = "not-a-uuid"
    assert task_scope(task) == "分章整理 · 已处理 6/7 页 · 本地摘录"


def test_other_plan_does_not_supply_a_denominator(seven: Task) -> None:
    task = deepcopy(seven)
    task.result_manifest["chapter_plan"]["digest"] = "prior"
    assert task_scope(task) == "分章整理 · 已处理 7 页 · 本地摘录"
    task.input_manifest["semantic_inputs"]["digest"] = "changed"
    assert task_scope(task) == "分章整理 · 已处理 0 页"


def _model(task: Task, page: int) -> None:
    step = _steps(task)[f"chapter_page:{page - 1}"]
    step.pop("local")
    step["run_id"] = str(uuid4())
    step["output"].update(title="模型小结", brief="本页观点", limitations=[])
    step["output"]["sections"][0].update(heading="观点", text="模型正文")


def test_mixed_sources_show_sorted_local_page_numbers_and_preserve_preview(seven: Task) -> None:
    task = deepcopy(seven)
    for i in (1, 3, 5):
        _model(task, i)
    assert (
        task_scope(task) == "分章整理 · 已处理 7/7 页 · 模型 3/7 页、本地摘录 4/7 页 · "
        "第 2、4、6 页等 4 页使用本地摘录"
    )
    _model(task, 7)
    assert (
        task_scope(task)
        == "分章整理 · 已处理 7/7 页 · 模型 4/7 页、本地摘录 3/7 页 · 第 2、4、6 页使用本地摘录"
    )
    _check_preview(task, "本页观点")


def _check_preview(task: Task, expected: str | None) -> None:
    for detail in (False, True):
        results = asyncio.run(read_summary_results(AsyncMock(), [task], detail=detail))
        preview, _, body, _ = results[task.id]
        assert preview == expected
        if detail:
            assert body
            assert body.brief == expected


def test_only_remove_an_actual_duplicate_excerpt(seven: Task) -> None:
    task = deepcopy(seven)
    _check_preview(task, None)
    task.result_manifest["output"]["brief"] = "原文摘录：未在正文重复的事实"
    _check_preview(task, "原文摘录：未在正文重复的事实")


def test_local_anchor_supplement_does_not_make_the_whole_page_local(seven: Task) -> None:
    task = deepcopy(seven)
    for i in range(1, 8):
        _model(task, i)
    step = _steps(task)["chapter_page:0"]
    section = step["output"]["sections"][0]
    ref = section["anchor_refs"].pop()
    step["output"]["sections"].append(
        {"heading": "逐字稿原文", "text": "原文", "anchor_refs": [ref]}
    )
    step.update(local=True, local_anchor_refs=[ref], model_failure="uncited_chapter_anchors")
    assert (
        task_scope(task)
        == "分章整理 · 已处理 7/7 页 · 模型 6/7 页、本地补引 1/7 页 · 第 1 页使用本地补引"
    )
    _check_preview(task, "本页观点")
    task.input_manifest["external_side_effects"] = True
    task.result_manifest.pop("chapters")
    task.result_manifest["next_request"] = "chapter_page:1"
    assert task_scope(task) == "分章分页 · 第 1 页 · 本地补引"
    step["local_anchor_refs"] = [str(uuid4())]
    assert task_scope(task) == "分章分页 · 第 1 页"


def test_supplement_is_a_full_excerpt_only_if_it_replaces_all_model_text(seven: Task) -> None:
    task = deepcopy(seven)
    step = _steps(task)["chapter_page:0"]
    refs = step["output"]["sections"][0]["anchor_refs"]
    step.update(
        run_id=str(uuid4()), local_anchor_refs=refs, model_failure="uncited_chapter_anchors"
    )
    assert task_scope(task) == "分章整理 · 已处理 7/7 页 · 本地摘录"
    step["output"]["sections"][0]["heading"] = "模型观点"
    assert task_scope(task) == "分章整理 · 已处理 6/7 页 · 本地摘录"


def test_model_preview_is_preserved_even_if_it_mentions_the_first_line(seven: Task) -> None:
    task = deepcopy(seven)
    _model(task, 1)
    task.result_manifest["output"]["brief"] = "原文摘录：模型正文"
    _check_preview(task, "原文摘录：模型正文")


@pytest.mark.parametrize("fault", ["last", "shift", "duplicate", "source", "stale", "incomplete"])
def test_chapter_reuse_checks_frozen_and_manual_paths(
    seven: Task, frozen_seven: FrozenInput, fault: str
) -> None:
    task = deepcopy(seven)
    assert len(chapter_material(task)[1]) == len(chapter_material(task, frozen_seven)[1]) == 7
    steps = _steps(task)
    if fault == "last":
        del steps["chapter_page:6"]
    elif fault == "shift":
        a, b = steps["chapter_page:0"]["output"], steps["chapter_page:1"]["output"]
        b["sections"][0]["anchor_refs"].append(a["sections"][0]["anchor_refs"].pop())
    elif fault == "duplicate":
        task.result_manifest.pop("chapter_plan")
        steps["chapter_page:1"]["output"]["sections"][0]["anchor_refs"].append(
            steps["chapter_page:0"]["output"]["sections"][0]["anchor_refs"][0]
        )
    elif fault == "source":
        task.result_manifest["source_task_id"] = str(task.id)
    elif fault == "stale":
        task.result_manifest["chapter_plan"]["digest"] = "other"
    else:
        task.result_manifest["next_request"] = "chapter_page:7"
    with pytest.raises(ValueError, match="检查点"):
        chapter_material(task)
    with pytest.raises(ValueError, match="检查点"):
        chapter_material(task, frozen_seven)


@pytest.mark.parametrize("fault", ["self", "run", "orphan"])
def test_recovery_provenance_agrees_in_display_and_reuse(seven: Task, fault: str) -> None:
    task = deepcopy(seven)
    spec = task.input_manifest["semantic_inputs"]
    if fault == "self":
        spec["recovered_from_task_id"] = task.result_manifest["source_task_id"] = str(task.id)
    elif fault == "run":
        task.result_manifest["run_ids"] = [str(uuid4())]
    else:
        del spec["recovered_from_task_id"]
    assert task_scope(task) == "分章整理 · 已处理 7 页 · 本地摘录"
    with pytest.raises(ValueError, match="检查点"):
        chapter_material(task)


def test_legacy_reuse_allows_repeated_citations_inside_page(
    seven: Task, frozen_seven: FrozenInput
) -> None:
    task = deepcopy(seven)
    task.result_manifest.pop("chapter_plan")
    _model(task, 1)
    sections = _steps(task)["chapter_page:0"]["output"]["sections"]
    sections.append({**sections[0], "text": "同一段的第二个观点"})
    assert chapter_material(task) == chapter_material(task, frozen_seven)


def test_manual_reuse_rejects_duplicate_refs_even_if_union_matches() -> None:
    from finintel.timeline.manual import published_chapters
    from test_summary_delivery import _publication

    publisher, head, report, chapter = _publication("SUCCESS", "overview")
    steps = _steps(chapter)
    steps["chapter_page:1"] = deepcopy(steps["chapter_page:0"])
    steps["chapter_page:1"]["run_id"] = str(uuid4())
    db = AsyncMock()
    db.scalars.return_value = [chapter]
    with pytest.raises(ValueError, match="检查点"):
        asyncio.run(published_chapters(db, head, publisher, report))


@pytest.mark.parametrize("fault", ["wrong", "extra", "outside"])
def test_retry_checks_owned_page_before_any_call(
    seven: Task, frozen_seven: FrozenInput, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    plan = next_stage(_jobs(frozen_seven.coverage)[0], frozen_seven, None, [], settled=set())
    assert plan
    task = _task(plan, "RUNNING")
    prior = deepcopy(seven)
    _model(prior, 1)
    _model(prior, 2)
    steps = {
        "chapter_page:1" if fault != "outside" else "chapter_page:7": _steps(prior)[
            "chapter_page:1"
        ]
    }
    if fault != "wrong":
        steps["chapter_page:0"] = _steps(prior)["chapter_page:0"]
    task.result_manifest = {"workflows": {WORKFLOW: {"steps": steps, "inflight": []}}}
    stage, send, ctx = _execution(plan, task, None, monkeypatch)
    send.side_effect = AssertionError("已结算的错页不能触发再次调用")
    ctx.runtime.save_workflow_checkpoint = AsyncMock()
    with pytest.raises(ValueError, match="检查点"):
        asyncio.run(stage.execute())
    send.assert_not_awaited()
    ctx.runtime.save_workflow_checkpoint.assert_not_awaited()


@pytest.mark.parametrize("fault", ["copy", "inflight", "run", "cycle", "skip"])
def test_intermediate_chapter_must_prove_exactly_one_completed_request(
    frozen_seven: FrozenInput, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from test_pt010_page_delivery import _stage
    from test_summary_stage_recovery import _chapter

    stage, agent, ctx, _ = _stage(frozen_seven, _chapter(["s1"]), monkeypatch)
    result = asyncio.run(stage.execute())
    task = asyncio.run(ctx.runtime.get_task(ctx.claim.task_id)).task
    task.state = result.state
    task.result_manifest = result.result_manifest
    assert task.result_manifest["next_request"] == "chapter_page:1"
    assert agent._chat_with_budget.await_count == 2
    base = replace(_jobs(frozen_seven.coverage)[0], handler="live.analysis")
    assert next_stage(base, frozen_seven, None, [task], settled=set())
    if fault == "copy":
        _steps(task)["chapter_page:1"] = deepcopy(_steps(task)["chapter_page:0"])
    elif fault == "inflight":
        task.result_manifest["workflows"][WORKFLOW]["inflight"] = ["chapter_page:0"]
    elif fault == "run":
        _steps(task)["chapter_page:0"]["run_id"] = str(uuid4())
    elif fault == "cycle":
        task.result_manifest["next_request"] = "chapter_page:0"
    else:
        task.result_manifest["next_request"] = "chapter_page:2"
    with pytest.raises(ValueError, match="检查点"):
        next_stage(base, frozen_seven, None, [task], settled=set())
    assert agent._chat_with_budget.await_count == 2


def test_distinct_runs_required_for_different_pages(seven: Task, frozen_seven: FrozenInput) -> None:
    task = deepcopy(seven)
    _model(task, 1)
    _model(task, 2)
    _steps(task)["chapter_page:1"]["run_id"] = _steps(task)["chapter_page:0"]["run_id"]
    for frozen in (None, frozen_seven):
        with pytest.raises(ValueError, match="检查点"):
            chapter_material(task, frozen)
