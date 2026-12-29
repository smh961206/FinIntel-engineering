"""逐任务下播总结必须闭合归并树，并把已确认产出节点的运行来源带入综述。"""

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.ai.scene_routing import FrozenRoute, default_route
from finintel.db.models import Task
from finintel.runtime.service import TaskDraft
from finintel.timeline.coverage import Coverage, Line
from finintel.timeline.hierarchy import SummaryNode, node_count
from finintel.timeline.summary_plan import plan_transcript_tasks, recoverable_transcript_jobs
from finintel.timeline.summary_tasks import SummaryStage, pack_pages
from finintel.timeline.transcript_final import windows


def _coverage(count: int = 72) -> Coverage:
    now = datetime(2026, 12, 24, tzinfo=UTC)
    lines = tuple(
        Line(
            anchor_id=uuid4(),
            raw_version_id=uuid4(),
            corrected_version_id=uuid4(),
            start_ms=index * 2000,
            end_ms=index * 2000 + 900,
            precision="SEGMENT",
            raw_text=f"原始稿{index}",
            text=f"最终稿{index}",
        )
        for index in range(count)
    )
    return Coverage(
        session_id=uuid4(),
        content_id=uuid4(),
        ended_at=now,
        sealed_at=now,
        duration_ms=count * 2000,
        audio_ms=count * 2000,
        transcribed_ms=count * 2000,
        corrected_ms=count * 2000,
        audio_bps=10_000,
        transcribed_bps=10_000,
        corrected_bps=10_000,
        partial=False,
        gaps=(),
        lines=lines,
    )


def test_page_budget_never_drops_or_reorders_anchors() -> None:
    coverage = _coverage()
    default = pack_pages(coverage, 8000)
    constrained = pack_pages(coverage, 600)
    assert len(default) == 1
    assert len(constrained) > len(default)
    assert all(len(page) > 0 for page in constrained)
    for pages in (default, constrained):
        assert tuple(line for page in pages for line in page) == coverage.lines


def test_five_thousand_anchor_session_compiles_in_bounded_pages() -> None:
    from finintel.ai.errors import PromptVariableError
    from finintel.ai.models import PromptAnchor, PromptEnvelope, RunMode
    from finintel.ai.prompts import PromptCompiler
    from test_ai_prompts import resources, snapshot

    coverage = _coverage(5000)
    pages = pack_pages(coverage, 16384)
    assert len(pages) == 12
    assert all(0 < len(page) <= 500 for page in pages)
    assert tuple(line for page in pages for line in page) == coverage.lines
    compiler = PromptCompiler(resources())
    frozen = snapshot("PT-010")

    def compile_count(count: int) -> None:
        anchors = tuple(
            PromptAnchor(
                ref=f"s{i}",
                text=f"文{i}",
                location={"start_ms": i, "end_ms": i + 1, "precision": "SEGMENT"},
            )
            for i in range(count)
        )
        envelope = PromptEnvelope(
            task_code="PT-010",
            mode=RunMode.PIPELINE,
            as_of=datetime(2026, 12, 24, tzinfo=UTC),
            knowledge_cutoff=None,
            payload={
                "content_meta": {},
                "timeline": [
                    {
                        "heading": "窗口",
                        "summary": "摘要",
                        "anchor_refs": [f"s{i}" for i in range(count)],
                        "state": "closed",
                    }
                ],
                "coverage": {},
                "intelligence": [],
            },
            anchors=anchors,
        )
        compiled = compiler.compile(frozen, envelope)
        assert compiled.compiler_version == "summary-compiler-v2"
        assert f'"s{count - 1}"' in compiled.messages[-1].content

    compile_count(500)
    with pytest.raises(PromptVariableError):
        compile_count(501)
    for page in pages:
        refs = [str(line.anchor_id) for line in page]
        anchors = tuple(
            PromptAnchor(
                ref=ref,
                text=line.text,
                location={"start_ms": line.start_ms, "end_ms": line.end_ms, "precision": "SEGMENT"},
            )
            for ref, line in zip(refs, page, strict=True)
        )
        envelope = PromptEnvelope(
            task_code="PT-010",
            mode=RunMode.PIPELINE,
            as_of=datetime(2026, 12, 24, tzinfo=UTC),
            knowledge_cutoff=None,
            payload={
                "content_meta": {},
                "timeline": [
                    {
                        "heading": "窗口",
                        "summary": "摘要",
                        "anchor_refs": refs,
                        "state": "closed",
                    }
                ],
                "coverage": {},
                "intelligence": [],
            },
            anchors=anchors,
        )
        assert compiler.compile(frozen, envelope).compiler_version == "summary-compiler-v2"


def test_five_thousand_anchors_keep_order_gap_and_full_coverage() -> None:
    coverage = _coverage(5000)
    pages = pack_pages(coverage, 16384)
    assert len(pages) > 1
    assert all(0 < len(page) <= 500 for page in pages)
    assert tuple(line for page in pages for line in page) == coverage.lines
    plan = Mock()
    plan.frozen.coverage = coverage
    ctx = Mock()
    ctx.manifest = {
        "chat_policy": FrozenRoute(code="PT-010", revision=9, route=default_route("PT-010"))
    }
    ctx.runtime.config = None
    plan.chapters = plan.leaf_chapters = tuple(
        {
            "title": "分章",
            "brief": "摘要",
            "brief_anchor_refs": [str(page[0].anchor_id)],
            "sections": [{"anchor_refs": [str(line.anchor_id) for line in page]}],
        }
        for page in pages
    )
    plan.overview = {
        "sections": [
            {
                "heading": "专题｜跨页",
                "text": "复盘",
                "anchor_refs": [str(page[0].anchor_id) for page in pages],
            }
        ]
    }
    nodes = SummaryStage(Mock(), ctx, plan).editions("detail")
    assert len(nodes) == len(pages)
    assert all(len(node.lines) <= 500 for node in nodes)
    assert tuple(line for node in nodes for line in node.lines) == coverage.lines


@pytest.mark.parametrize("body", ["finance-focus-v1", "finance-focus-v1 finance-context-v2"])
def test_long_summary_merges_only_when_needed_and_preserves_topic_sources(body: str) -> None:
    coverage = _coverage(520)
    route = default_route("PT-010").model_copy(update={"profiles": None, "max_tokens": 2500})
    ctx = Mock()
    ctx.manifest = {"chat_policy": FrozenRoute(code="PT-010", revision=8, route=route)}
    ctx.runtime.config = None
    plan = Mock()
    plan.frozen.coverage = coverage
    plan.frozen.summary.task.body = body
    stage = SummaryStage(Mock(), ctx, plan)
    requests: list[tuple[str, int]] = []

    async def synthesize(profile: str, nodes: list[SummaryNode]) -> tuple[dict[str, Any], ...]:
        requests.append((profile, len(nodes)))
        results = []
        for node in nodes:
            refs = [str(line.anchor_id) for line in node.lines]
            results.append(
                {
                    "title": "分章",
                    "brief": "长" * 15000 if profile == "chapter_page" else "摘要",
                    "brief_anchor_refs": refs[:1],
                    "sections": [{"anchor_refs": refs}],
                }
            )
        if profile == "chapter_page":
            plan.leaf_chapters = tuple(results)
        return tuple(results)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(stage, "layer", synthesize)
        plan.chapters = asyncio.run(stage.chapters())
    assert requests == [("chapter_page", 4), ("chapter_merge:1", 2)]
    plan.overview = {
        "sections": [
            {
                "heading": "专题｜观察",
                "text": "问题",
                "anchor_refs": [str(coverage.lines[0].anchor_id)],
            }
        ]
    }
    assert len(stage.editions("detail")) == 1
    plan.overview["sections"].append(
        {
            "heading": "专题｜风险",
            "text": "风险",
            "anchor_refs": [str(coverage.lines[-1].anchor_id)],
        }
    )
    pages = pack_pages(coverage, 2500)
    nodes = stage.editions("detail")
    assert len(nodes) == 1
    assert len(nodes[0].lines) <= 500
    assert {str(line.anchor_id) for line in nodes[0].lines} == {
        str(line.anchor_id) for line in (*pages[0], *pages[-1])
    }


def test_cross_page_topic_keeps_every_source_page_once() -> None:
    coverage = _coverage(1083)
    ctx = Mock()
    ctx.manifest = {
        "chat_policy": FrozenRoute(code="PT-010", revision=9, route=default_route("PT-010"))
    }
    ctx.runtime.config = None
    plan = Mock()
    plan.frozen.coverage = coverage
    pages = pack_pages(coverage, 16384)
    plan.chapters = plan.leaf_chapters = tuple(
        {
            "title": "分章",
            "brief": "摘要",
            "brief_anchor_refs": [str(page[0].anchor_id)],
            "sections": [{"anchor_refs": [str(line.anchor_id) for line in page]}],
        }
        for page in pages
    )
    plan.overview = {
        "sections": [
            {
                "heading": "专题｜跨页",
                "text": "复盘",
                "anchor_refs": [str(page[0].anchor_id) for page in pages],
            },
            {"heading": "要点｜补充", "text": "说明", "anchor_refs": [str(pages[0][1].anchor_id)]},
        ]
    }
    nodes = SummaryStage(Mock(), ctx, plan).editions("detail")
    assert len(nodes) > 1
    assert all(len(node.lines) <= 500 for node in nodes)
    assert tuple(line for node in nodes for line in node.lines) == coverage.lines
    assert [len(node.payload["outline"]) for node in nodes] == [2] + [1] * (len(nodes) - 1)


def _jobs(coverage: Coverage) -> list[TaskDraft]:
    pages = windows(coverage)
    return [
        TaskDraft(
            kind="live.summary",
            queue="batch_analysis",
            workflow_key="transcript_final_v1",
            workflow_version="1",
            scope_key=str(coverage.session_id),
            node_id="PT-010",
            semantic_inputs={
                "session_id": str(coverage.session_id),
                "code": "PT-010",
                "digest": "fixture",
                "page": page,
                "source_mode": "final-transcript-tasks-v1",
            },
            config_signature="live-analysis-tree-v4",
            content_id=coverage.content_id,
            external_side_effects=True,
        )
        for page in range(node_count(len(pages)))
    ]


def _chapter(coverage: Coverage, page: int) -> dict[str, object]:
    lines = windows(coverage)[page]
    refs = [str(line.anchor_id) for line in lines]
    return {
        "title": f"分章{page}",
        "brief": f"第{page}页主线",
        "brief_anchor_refs": refs[:1],
        "brief_evidence_refs": [],
        "sections": [
            {
                "heading": f"主题{page}",
                "text": lines[0].text,
                "kind": "creator_statement",
                "anchor_refs": refs,
                "evidence_refs": [],
            }
        ],
        "limitations": [],
    }


def _completed(draft: TaskDraft, output: dict[str, object], run_id: str) -> Task:
    return Task(
        id=uuid4(),
        kind=draft.kind,
        state="SUCCESS",
        idempotency_key=draft.idempotency_key(),
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        result_manifest={"run_id": run_id, "output": output},
    )


def test_completed_chapters_schedule_root_with_source_runs() -> None:
    coverage = _coverage()
    jobs = _jobs(coverage)
    pages = windows(coverage)
    assert len(pages) == 6
    assert len(jobs) == node_count(len(pages)) == 9
    tasks = {
        jobs[page].idempotency_key(): _completed(
            jobs[page], _chapter(coverage, page), f"run-{page}"
        )
        for page in range(len(pages))
    }
    for index, first_page in enumerate((0, 4), start=len(pages)):
        merge = {
            **_chapter(coverage, first_page),
            "title": f"归并{index}",
            "brief_anchor_refs": [str(pages[first_page][0].anchor_id)],
        }
        tasks[jobs[index].idempotency_key()] = _completed(jobs[index], merge, f"run-{index}")

    step = plan_transcript_tasks(coverage, jobs, tasks, set(), set())

    assert step is not None
    assert not step.pending
    assert step.node.root
    assert step.job.semantic_inputs["page"] == 8
    assert [chapter["title"] for chapter in step.chapters] == [
        f"分章{page}" for page in range(len(pages))
    ]
    assert step.source_runs == tuple(f"run-{index}" for index in range(8))


def test_pending_next_chapter_keeps_only_resolved_source_runs() -> None:
    coverage = _coverage()
    jobs = _jobs(coverage)
    tasks = {jobs[0].idempotency_key(): _completed(jobs[0], _chapter(coverage, 0), "run-0")}

    step = plan_transcript_tasks(coverage, jobs, tasks, set(), set())

    assert step is not None
    assert step.pending
    assert step.parallel_leaf
    assert step.job.semantic_inputs["page"] == 1
    assert step.source_runs == ("run-0",)


def test_empty_summary_plan_starts_with_parallel_leaf() -> None:
    coverage = _coverage()

    step = plan_transcript_tasks(coverage, _jobs(coverage), {}, set(), set())

    assert step is not None
    assert step.pending
    assert step.parallel_leaf
    assert step.job.semantic_inputs["page"] == 0
    assert step.source_runs == ()
    assert step.chapters == ()


def test_pre_send_source_runs_name_error_gets_one_clean_replacement() -> None:
    coverage = _coverage()
    jobs = _jobs(coverage)
    failed = Task(
        id=uuid4(),
        kind=jobs[0].kind,
        state="FAILED",
        control_reason="EXECUTION_EXCEPTION",
        idempotency_key=jobs[0].idempotency_key(),
        result_manifest={
            "failure": {
                "reason": "NameError: cannot access free variable 'source_runs'",
                "side_effect_state": "unknown",
            }
        },
    )
    db = AsyncMock()
    db.scalars.side_effect = [[], []]

    recovered = asyncio.run(recoverable_transcript_jobs(db, jobs, {failed.idempotency_key: failed}))

    assert recovered[0].rerun_generation == 1
    assert recovered[0].semantic_inputs["recovered_from_task_id"] == str(failed.id)
    assert recovered[0].idempotency_key() != failed.idempotency_key
    assert db.scalars.await_count == 2


def test_failure_with_model_run_or_reservation_is_never_auto_replaced() -> None:
    coverage = _coverage()
    jobs = _jobs(coverage)
    failed = Task(
        id=uuid4(),
        kind=jobs[0].kind,
        state="FAILED",
        control_reason="EXECUTION_EXCEPTION",
        idempotency_key=jobs[0].idempotency_key(),
        result_manifest={"failure": {"reason": "NameError: source_runs is unavailable"}},
    )

    for counts in ([[failed.id]], [[], [failed.id]]):
        db = AsyncMock()
        db.scalars.side_effect = counts
        recovered = asyncio.run(
            recoverable_transcript_jobs(db, jobs, {failed.idempotency_key: failed})
        )
        assert recovered == jobs


def test_pre_send_stale_cancel_gets_one_clean_replacement() -> None:
    coverage = _coverage()
    jobs = _jobs(coverage)
    cancelled = Task(
        id=uuid4(),
        kind=jobs[0].kind,
        state="CANCELLED",
        control_reason="input_superseded",
        idempotency_key=jobs[0].idempotency_key(),
        result_manifest={},
    )
    db = AsyncMock()
    db.scalars.side_effect = [[], []]

    recovered = asyncio.run(
        recoverable_transcript_jobs(db, jobs, {cancelled.idempotency_key: cancelled})
    )

    assert recovered[0].rerun_generation == 1
    assert recovered[0].semantic_inputs["recovered_from_task_id"] == str(cancelled.id)
    assert recovered[0].idempotency_key() != cancelled.idempotency_key
    assert db.scalars.await_count == 2


def test_truncated_transcript_page_keeps_real_text_in_local_excerpt() -> None:
    from finintel.timeline.summary_plan import resolve_node
    from finintel.timeline.transcript_final import transcript_page_payload

    coverage = _coverage()
    page = windows(coverage)[2]
    job = _jobs(coverage)[2]
    failed = Task(
        id=uuid4(),
        kind=job.kind,
        state="FAILED",
        control_reason="SUMMARY_TRUNCATED",
        idempotency_key=job.idempotency_key(),
        input_manifest={"semantic_inputs": job.semantic_inputs},
    )
    node = SummaryNode(page, transcript_page_payload(coverage, page), False)

    output = resolve_node(
        coverage,
        job,
        node,
        {failed.idempotency_key: failed},
        {failed.idempotency_key},
        [],
    )

    assert isinstance(output, dict)
    assert output["title"] == "逐字稿摘录"
    assert page[0].text in output["sections"][0]["text"]
    assert "依据本页冻结" not in output["brief"]
    assert output["sections"][0]["anchor_refs"] == [str(line.anchor_id) for line in page]


def test_stale_cancel_with_model_run_is_never_auto_replaced() -> None:
    coverage = _coverage()
    jobs = _jobs(coverage)
    cancelled = Task(
        id=uuid4(),
        kind=jobs[0].kind,
        state="CANCELLED",
        control_reason="input_superseded",
        idempotency_key=jobs[0].idempotency_key(),
    )
    db = AsyncMock()
    db.scalars.side_effect = [[cancelled.id]]

    recovered = asyncio.run(
        recoverable_transcript_jobs(db, jobs, {cancelled.idempotency_key: cancelled})
    )

    assert recovered == jobs
    assert db.scalars.await_count == 1
