"""ADR-311 第 4 项。合成整页输入，区分模型正文缺引和冻结原文覆盖。"""

import asyncio
import json
from dataclasses import replace
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest

from finintel.ai.errors import PromptVariableError, SchemaValidationError, SemanticValidationError
from finintel.ai.models import AgentOutcomeKind, ProviderUsage
from finintel.ai.prompt_governance import PROMPT_OWNED_RULES
from finintel.ai.prompts import PromptCompiler
from finintel.ai.runtime import AgentRuntime, IncompleteChapter
from finintel.ai.scene_routing import default_route
from finintel.ai.summary_stages import compact_summary_refs, summary_profile
from finintel.ai.validation import SemanticContext
from finintel.timeline.analysis import Plan
from finintel.timeline.coverage import Missing
from finintel.timeline.edition import compact_envelope, restore
from finintel.timeline.summary_tasks import (
    PAGE_BYTES,
    chapter_excerpt,
    chapter_page,
    fits,
    navigation,
    next_stage,
    pack_pages,
)
from finintel.timeline.summary_view import LOCAL_CHAPTER_NOTE, summary_view
from finintel.timeline.transcript_final import (
    NO_TOOLS,
    FrozenInput,
    ReplayReport,
    analysis_envelope,
    assemble_report,
)
from test_ai_prompts import resources
from test_ai_strict_validation import validator
from test_analysis_round_policy import draft, pilot
from test_summary_stage_recovery import _chapter, _execution, _fixture, _task


def _session() -> FrozenInput:
    frozen = _fixture(1448)
    frozen.summary.task.variables = {"business_rules_source": PROMPT_OWNED_RULES}
    # 每行原稿 36 字节、采用稿 39 字节，加分页估算开销后每页恰能放 382 条。
    lines = tuple(
        line.model_copy(update={"raw_text": "原" * 10 + f"{i:06}", "text": "稿" * 11 + f"{i:06}"})
        for i, line in enumerate(frozen.coverage.lines)
    )
    return replace(frozen, coverage=frozen.coverage.model_copy(update={"lines": lines}))


def _page_output(refs: list[str]) -> dict[str, Any]:
    output = _chapter(refs[:1])
    output["sections"] = [
        _chapter(refs[i : i + 50])["sections"][0] for i in range(0, len(refs), 50)
    ]
    return output


def test_exact_byte_and_output_limits_keep_boundary_lines_and_respect_gaps() -> None:
    coverage = _session().coverage
    lines = list(coverage.lines[:383])
    # 首 382 行正好占满一页。长一字节时最后一行完整移入下一页。
    extra = PAGE_BYTES - 382 * 395
    lines[0] = lines[0].model_copy(update={"text": lines[0].text + "a" * extra})
    full = coverage.model_copy(update={"lines": tuple(lines)})
    budget = 300 + PAGE_BYTES // 32 + 382 * 4
    assert pack_pages(full, budget) == [full.lines[:382], full.lines[382:]]
    assert pack_pages(full, budget - 1) == [full.lines[:381], full.lines[381:]]
    lines[0] = lines[0].model_copy(update={"text": lines[0].text + "a"})
    over = full.model_copy(update={"lines": tuple(lines)})
    assert pack_pages(over, 16384) == [over.lines[:381], over.lines[381:]]
    gap = Missing(
        start_ms=lines[49].end_ms,
        end_ms=lines[50].start_ms,
        reason="ASR_MISSING",
        precision="SEGMENT",
    )
    split = full.model_copy(update={"gaps": (gap,)})
    assert pack_pages(split, 16384) == [full.lines[:50], full.lines[50:]]


def test_request_and_section_limits_are_independent_of_full_coverage() -> None:
    frozen = _fixture(501)
    coverage = frozen.coverage
    compiler = PromptCompiler(resources())
    check = validator()
    for size in (500, 501):
        page = chapter_page(coverage, coverage.lines[:size])
        env = compact_envelope(
            analysis_envelope(frozen.summary, coverage, page.lines, page.payload)
        )
        if size == 501:
            with pytest.raises(PromptVariableError):
                compiler.compile(frozen.summary, env)
            continue
        schema = compiler.compile(frozen.summary, env).output_schema
        refs = [a.ref for a in env.anchors]
        output = _page_output(refs)
        ctx = SemanticContext(env, None, NO_TOOLS)
        check.validate_output(output, schema=schema)
        check.semantic("PT-010", output, ctx, schema_path="report")
        # 总引用数相同，重复首条不能替代末条。
        output["sections"][-1]["anchor_refs"][-1] = "s1"
        with pytest.raises(SemanticValidationError, match="缺少 1 条原文引用：s500。"):
            check.semantic("PT-010", output, ctx, schema_path="report")
        output["sections"][-1]["anchor_refs"].append("s500")
        with pytest.raises(SchemaValidationError, match=r"sections\.9\.anchor_refs"):
            check.validate_output(output, schema=schema)


@pytest.mark.parametrize(
    ("over_limit", "repaired"),
    [(False, True), (False, False), (True, False)],
    ids=["long-repaired", "long-new-omissions", "section-overflow"],
)
def test_382_anchors_one_repair_rechecks_the_whole_page(over_limit: bool, repaired: bool) -> None:
    frozen = _session()
    coverage = frozen.coverage
    pages = pack_pages(coverage, default_route("PT-010").resolve("chapter_page").max_tokens)
    assert [len(page) for page in pages] == [382, 382, 382, 302]
    assert tuple(line for page in pages for line in page) == coverage.lines
    page = pages[1]
    job = replace(draft("PT-010"), handler="live.analysis")
    plan = Plan(
        job, frozen.summary, coverage.content_id, frozen=frozen, node=chapter_page(coverage, page)
    )
    request = asyncio.run(plan.request(MagicMock(), MagicMock(), pilot(coverage.session_id)))
    request = request.model_copy(update={"extra_metadata": {"request_profile": "chapter_page"}})
    refs = [f"s{i}" for i in range(1, 383)]
    assert [row["anchor_refs"] for row in request.envelope.payload["timeline"]] == [
        [r] for r in refs
    ]
    assert [a.location["original_ref"] for a in request.envelope.anchors] == [
        str(line.anchor_id) for line in page
    ]
    missing = ["s1", "s49", "s50", "s51", "s100", "s382"]
    first = _page_output([r for r in refs if r not in missing])
    first["brief_anchor_refs"] = missing  # 摘要里的引用不能抵正文。
    if over_limit:
        # 漏项与超限并存。引用总数不变，首节挪入下一节的一条后有 51 条。
        sections = first["sections"]
        sections[0]["anchor_refs"].append(sections[1]["anchor_refs"].pop(0))
    else:
        first["sections"][0]["text"] = "合成正文。" * 2500
    # 修复补齐原缺项后，又漏掉另六条。不能取两轮并集。
    final = _page_output(refs if repaired else refs[:1] + refs[7:])

    def reply(output: dict[str, Any]) -> SimpleNamespace:
        return SimpleNamespace(
            reservation_id=uuid4(),
            cost_unknown=False,
            simulated_cost=False,
            response=SimpleNamespace(
                usage=ProviderUsage(),
                finish_reason="stop",
                content=json.dumps({"decision": "final", "output": output}, ensure_ascii=False),
            ),
        )

    agent = MagicMock(spec=AgentRuntime)
    agent.compiler = PromptCompiler(resources())
    agent.validator = validator()
    agent.providers = MagicMock()
    agent.providers.registration_for_role.return_value.provider_name = "deepseek"
    agent._create_run.return_value = uuid4()
    agent._chat_with_budget.side_effect = [reply(first), reply(final)]
    claim = MagicMock(input_manifest=_task(plan, "RUNNING").input_manifest)
    result = asyncio.run(AgentRuntime.run(agent, request, claim, frozen_snapshot=frozen.summary))
    assert result.trace.repair_attempts == 1
    assert agent._chat_with_budget.await_count == 2
    repair = agent._chat_with_budget.await_args_list[1].kwargs["messages"][-1].content
    if over_limit:
        assert "sections.0.anchor_refs" in repair
    else:
        assert f"分章缺少 6 条原文引用：{', '.join(missing)}。" in repair
        assert "全部 382 条" in repair
    if repaired:
        assert result.kind == AgentOutcomeKind.VALIDATED
        assert result.output
        assert restore(result.output, request.envelope) == _page_output(
            [str(line.anchor_id) for line in page]
        )
    else:
        assert result.kind == AgentOutcomeKind.FAILURE
        assert result.output is None
        assert isinstance(result, IncompleteChapter)
        assert result.candidate == final
        assert "candidate" not in result.model_dump()
        # 具体缺项只在进程内校验和修复时使用，对外仅保留稳定原因码。
        assert result.reason == "SUMMARY_CITATIONS_MISSING"
        with pytest.raises(
            SemanticValidationError, match="分章缺少 6 条原文引用：s2, s3, s4, s5, s6, s7。"
        ):
            agent.validator.semantic(
                "PT-010",
                result.candidate,
                SemanticContext(request.envelope, None, NO_TOOLS),
                schema_path="report",
            )


def test_local_chapter_keeps_source_note_even_with_all_1448_sources(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _session()
    coverage = frozen.coverage
    base = draft("PT-010")
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    failed = _task(initial, "FAILED")
    recovery = next_stage(base, frozen, None, [failed], settled={failed.idempotency_key})
    assert recovery
    assert not recovery.draft.external_side_effects
    stage, run, _ = _execution(recovery, _task(recovery, "RUNNING"), failed, monkeypatch)
    pages = pack_pages(coverage, stage.route.resolve("chapter_page").max_tokens)
    saved = {
        "output": _page_output([str(line.anchor_id) for line in pages[0]]),
        "digest": frozen.digest,
        "run_id": str(uuid4()),
    }
    stage.saved["chapter_page:0"] = saved
    chapters = asyncio.run(stage.chapters())
    run.assert_not_awaited()
    assert chapters[0] == saved["output"]
    for i in range(1, len(pages)):
        local = stage.saved[f"chapter_page:{i}"]
        assert local["local"]
        assert "run_id" not in local
    assert [r for section in chapters[1]["sections"] for r in section["anchor_refs"]] == [
        str(line.anchor_id) for line in pages[1]
    ]
    assert "\n".join(s["text"] for s in chapters[1]["sections"]) == "\n".join(
        line.text for line in pages[1]
    )
    report = _chapter([str(pages[0][0].anchor_id)])
    section = report["sections"][0]
    section["heading"] = "结论｜主线"
    report["sections"].append({**section, "heading": "详述｜主线｜条件", "text": "观察条件"})
    assembled = asyncio.run(assemble_report(stage.handler.stack, frozen, (), report, chapters))
    view = summary_view(assembled, session_id=coverage.session_id, content_id=coverage.content_id)
    assert LOCAL_CHAPTER_NOTE in view.limitations
    assert not coverage.partial
    assert view.citations == coverage.lines
    assert view.brief.anchor_ids == (pages[0][0].anchor_id,)


@pytest.mark.parametrize("size", [19_999, 20_000, 20_001, 40_001])
def test_local_excerpt_preserves_one_long_adopted_line_and_its_original_ref(
    size: int, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = _fixture(1)
    line = frozen.coverage.lines[0].model_copy(update={"text": "起" + "文" * (size - 2) + "终"})
    coverage = frozen.coverage.model_copy(update={"lines": (line,)})
    frozen = replace(frozen, coverage=coverage)
    assert pack_pages(coverage, 16384) == [(line,)]
    plan = Plan(draft("PT-010"), frozen.summary, coverage.content_id, frozen=frozen)
    stage, run, _ = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    output = chapter_excerpt((line,))
    sections = output["sections"]
    assert len(sections) == (size + 19_999) // 20_000
    assert "".join(section["text"] for section in sections) == line.text
    assert all(section["anchor_refs"] == [str(line.anchor_id)] for section in sections)
    assert output["brief_anchor_refs"] == [str(line.anchor_id)]
    assert output["limitations"] == [LOCAL_CHAPTER_NOTE]
    stage.validate(chapter_page(coverage, (line,)), output)
    run.assert_not_called()


def test_excerpt_counts_joined_newline_and_rejects_an_empty_source() -> None:
    first, second, third = _fixture(3).coverage.lines
    first = first.model_copy(update={"text": "甲" * 19_998})
    second = second.model_copy(update={"text": "乙"})
    sections = chapter_excerpt((first, second, third))["sections"]
    assert [s["text"] for s in sections] == [first.text + "\n乙", third.text]
    assert [s["anchor_refs"] for s in sections] == [
        [str(first.anchor_id), str(second.anchor_id)],
        [str(third.anchor_id)],
    ]
    with pytest.raises(ValueError, match="缺少采用稿正文"):
        chapter_excerpt((first, second.model_copy(update={"text": " \n"})))
    with pytest.raises(ValueError, match="缺少采用稿正文"):
        chapter_excerpt(())


def test_split_excerpt_keeps_page_navigation_and_detail_sources_distinct(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    frozen = _fixture(4)
    left, a, right, b = frozen.coverage.lines
    lines = (
        left,
        a.model_copy(update={"text": "甲" * 30_001}),
        right,
        b.model_copy(update={"text": "乙" * 30_001}),
    )
    coverage = frozen.coverage.model_copy(update={"lines": lines})
    frozen = replace(frozen, coverage=coverage)
    pages = pack_pages(coverage, 16384)
    assert pages == [lines[:3], lines[3:]]
    leaves = tuple(chapter_excerpt(page) for page in pages)
    # 同一原文可跨多个摘录小节，概览只带各页摘要来源，详述应还原整页且不重复。
    refs = [str(page[0].anchor_id) for page in pages]
    plan = Plan(
        draft("PT-010"),
        frozen.summary,
        coverage.content_id,
        frozen=frozen,
        chapters=leaves,
        leaf_chapters=leaves,
        overview=_chapter(refs),
    )
    stage, run, _ = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    for page, output in zip(pages, leaves, strict=True):
        stage.validate(chapter_page(coverage, page), output)
    (overview,) = stage.editions("overview")
    assert overview.lines == (lines[0], lines[3])
    assert [entry["anchor_refs"] for entry in overview.payload["timeline"]] == [[r] for r in refs]
    detail = stage.editions("detail")
    assert [node.lines for node in detail] == pages
    for node in (overview, *detail):
        source = analysis_envelope(frozen.summary, coverage, node.lines, node.payload)
        request = compact_envelope(source)
        assert compact_envelope(source, replay=True) == request
        assert summary_profile(request.payload, None) == (
            "overview" if node is overview else "detail"
        )
        assert [a.location["original_ref"] for a in request.anchors] == [
            str(line.anchor_id) for line in node.lines
        ]
    run.assert_not_called()


@pytest.mark.parametrize(
    ("value", "offset"),
    [
        ("123.45亿元", 2),
        ("15％", 2),
        ("12月27日", 4),
        ("沪深300", 3),
        ("3500 点", 5),
        ("−5.2 ％", 5),
        ("12 月 28 日", 5),
        ("5万亿元", 2),
        ("5个百分点", 2),
    ],
)
@pytest.mark.parametrize("limit", [75, 20_000])
def test_local_excerpt_does_not_split_numeric_sources_at_reading_boundaries(
    value: str,
    offset: int,
    limit: int,
) -> None:
    frozen = _fixture(1)
    prefix = "文" * (limit - offset)
    text = prefix + value + "。随后说明条件。"
    line = frozen.coverage.lines[0].model_copy(update={"text": text})
    coverage = frozen.coverage.model_copy(update={"lines": (line,)})
    excerpt = chapter_excerpt(coverage.lines)
    report = ReplayReport(
        input_hash=frozen.digest,
        prompt_versions={},
        coverage=coverage,
        timeline=(),
        chapters=(),
        coverage_notes=(),
        report=excerpt,
        limitations=(LOCAL_CHAPTER_NOTE,),
    )
    view = summary_view(report, session_id=coverage.session_id, content_id=coverage.content_id)
    assert view.limitations == (LOCAL_CHAPTER_NOTE,)
    assert "".join(part.text for part in view.sections) == text
    assert all(len(part.text) <= 20_000 for part in view.sections)
    assert all(part.anchor_ids == (line.anchor_id,) for part in view.sections)
    if limit == 75:
        assert view.brief.text == "原文摘录：" + prefix
    else:
        assert view.sections[-1].text.startswith(value)


def test_unsplittable_number_keeps_the_source_without_waiving_the_reading_check() -> None:
    frozen = _fixture(1)
    line = frozen.coverage.lines[0].model_copy(update={"text": "1" * 20_001})
    excerpt = chapter_excerpt((line,))
    assert [len(s["text"]) for s in excerpt["sections"]] == [20_000, 1]
    assert "".join(s["text"] for s in excerpt["sections"]) == line.text
    coverage = frozen.coverage.model_copy(update={"lines": (line,)})
    report = ReplayReport(
        input_hash=frozen.digest,
        prompt_versions={},
        coverage=coverage,
        timeline=(),
        chapters=(),
        coverage_notes=(),
        report=excerpt,
        limitations=(LOCAL_CHAPTER_NOTE,),
    )
    view = summary_view(report, session_id=coverage.session_id, content_id=coverage.content_id)
    assert view.citations == (line,)
    assert all("未匹配的数字" in part.text for part in view.sections)


@pytest.mark.parametrize("case", ["exact", "one-byte-over", "merge"])
def test_local_navigation_budget_preserves_pages_and_refuses_impossible_merge(
    case: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 两条 75,000 字节原稿加采用稿，另有每条 320 字节开销和 355 字节摘录导航。
    # 第二条补 650 字节，每对相邻行恰好达到 152,000 字节归并上限，已超过分页上限。
    frozen = _fixture(3 if case == "merge" else 2)
    padding = 651 if case == "one-byte-over" else 650
    lines = tuple(
        line.model_copy(
            update={
                "raw_text": "原" * 12_500 + ("a" * padding if i == 1 else ""),
                "text": "稿" * 12_500,
            }
        )
        for i, line in enumerate(frozen.coverage.lines)
    )
    coverage = frozen.coverage.model_copy(update={"lines": lines})
    frozen = replace(frozen, coverage=coverage)
    pages = pack_pages(coverage, 16384)
    assert pages == [(line,) for line in lines]
    leaves = tuple(chapter_excerpt(page) for page in pages)
    pair = navigation(coverage, leaves[:2])
    assert fits(pair) == (case != "one-byte-over")
    assert summary_profile(pair.payload, None) == "chapter_merge"
    assert not compact_summary_refs(pair.payload)
    base = draft("PT-010")
    initial = next_stage(base, frozen, None, [], settled=set())
    assert initial
    failed = _task(initial, "FAILED")
    recovery = next_stage(base, frozen, None, [failed], settled={failed.idempotency_key})
    assert recovery
    stage, run, _ = _execution(recovery, _task(recovery, "RUNNING"), failed, monkeypatch)
    if case == "one-byte-over":
        with pytest.raises(ValueError, match="归并预算不足"):
            asyncio.run(stage.chapters())
    else:
        chapters = asyncio.run(stage.chapters())
        assert fits(navigation(coverage, chapters))
        assert len(chapters) == 2
        assert [ref for ch in chapters for s in ch["sections"] for ref in s["anchor_refs"]] == [
            str(line.anchor_id) for line in lines
        ]
    assert tuple(stage.saved[f"chapter_page:{i}"]["output"] for i in range(len(lines))) == leaves
    assert sum(key.startswith("chapter_merge:") for key in stage.saved) == (
        2 if case == "merge" else 0
    )
    run.assert_not_called()


@pytest.mark.parametrize("legacy", [False, True])
def test_numeric_boundary_resume_keeps_exact_supplement_and_rejects_edits(
    legacy: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    frozen = _fixture(2)
    a, b = frozen.coverage.lines
    prefix = "文" * 19_998
    b = b.model_copy(update={"text": prefix + "5万亿元。"})
    coverage = frozen.coverage.model_copy(update={"lines": (a, b)})
    frozen = replace(frozen, coverage=coverage)
    page = chapter_page(coverage, coverage.lines)
    plan = Plan(draft("PT-010"), frozen.summary, coverage.content_id, frozen=frozen, node=page)
    stage, run, _ = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    output = _chapter([str(a.anchor_id)])
    output["limitations"] = [LOCAL_CHAPTER_NOTE]
    # 旧版在“5万”处截断，新版完整保留“5万亿元”。两者都须逐段精确匹配原文。
    parts = (prefix + "5万", "亿元。") if legacy else (prefix, "5万亿元。")
    for text in parts:
        part = _chapter([str(b.anchor_id)])["sections"][0]
        output["sections"].append({**part, "heading": "逐字稿原文", "text": text})
    key = "chapter_page:0"
    stage.saved[key] = {
        "digest": frozen.digest,
        "run_id": str(uuid4()),
        "output": output,
        "model_failure": "uncited_chapter_anchors",
        "local": True,
        "local_anchor_refs": [str(b.anchor_id)],
    }
    assert asyncio.run(stage.call(key, page)) == output
    output["sections"][-1]["text"] = "美元。"
    with pytest.raises(ValueError, match="摘录与冻结原文不一致"):
        asyncio.run(stage.call(key, page))
    run.assert_not_called()
