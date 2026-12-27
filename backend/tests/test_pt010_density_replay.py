"""合成报告经提示词回放和阅读投影双重核对，不把样例当成模型实测。"""

from typing import Any
from unittest.mock import Mock

import pytest

from finintel.ai.prompt_review import PromptReviewHandler
from finintel.ai.prompts import PromptCompiler, _template_variables
from finintel.ai.runtime import AgentRuntime
from finintel.ai.tools import ToolRegistry
from finintel.ai.validation import OutputValidator
from finintel.timeline.coverage import Coverage
from finintel.timeline.edition import combined, compact_envelope, restore
from finintel.timeline.summary_tasks import chapter_page, navigation
from finintel.timeline.summary_view import summary_view
from finintel.timeline.transcript_final import ReplayReport, analysis_envelope
from test_ai_prompts import resources, snapshot
from test_final_transcript_input import _coverage, _line

type Report = dict[str, Any]


def section(heading: str, text: str, *refs: str) -> Report:
    return {
        "heading": heading,
        "text": text,
        "anchor_refs": list(refs),
        "kind": "creator_statement",
        "evidence_refs": [],
    }


def report(brief: str, *parts: Report, title: str = "两厂的交付预期") -> Report:
    return {
        "title": title,
        "brief": brief,
        "brief_anchor_refs": list(dict.fromkeys(r for p in parts for r in p["anchor_refs"])),
        "brief_evidence_refs": [],
        "sections": list(parts),
        "limitations": [],
    }


def sample(*lines: str) -> Coverage:
    duration = 1000 * len(lines)
    return _coverage(tuple(_line(s, s, 1000 * i) for i, s in enumerate(lines))).model_copy(
        update={
            "duration_ms": duration,
            "audio_ms": duration,
            "transcribed_ms": duration,
            "corrected_ms": 0,
            "corrected_bps": 0,
        }
    )


@pytest.fixture
def reviewer() -> PromptReviewHandler:
    source = resources()
    runtime = Mock(spec=AgentRuntime)
    runtime.compiler = PromptCompiler(source)
    runtime.validator = OutputValidator(source, ToolRegistry(source))
    return PromptReviewHandler(runtime, source.repo_root)


def test_one_daily_topic_can_cover_every_utterance(reviewer: PromptReviewHandler) -> None:
    coverage = sample("我试一下麦克风。", "现在能听清吗？", "这会儿声音怎么样？")
    frozen = snapshot("PT-010")
    frozen.task.variables = _template_variables(resources(), frozen.template)
    node = chapter_page(coverage, coverage.lines)
    env = compact_envelope(analysis_envelope(frozen, coverage, node.lines, node.payload))
    chapter = report(
        "博主测试收音。",
        section("音量确认", "博主试麦并询问声音是否清楚。", "s1", "s2", "s3"),
        title="收音测试",
    )
    side = reviewer.replay_side(frozen, env, chapter, "合成")
    assert side.valid, side.reason
    assert side.agent_run_id is None
    assert len(restore(chapter, env)["sections"]) == 1

    # 摘要仍保留 s3，不能代替分页正文中的引用。
    chapter["sections"][0]["anchor_refs"].pop()
    missing = reviewer.replay_side(frozen, env, chapter, "合成")
    assert not missing.valid
    assert "s3" in (missing.reason or "")


def test_unmarked_overview_still_requires_both_categories(reviewer: PromptReviewHandler) -> None:
    coverage = sample("大家好！")
    frozen = snapshot("PT-010")
    frozen.task.variables = _template_variables(resources(), frozen.template)
    node = chapter_page(coverage, coverage.lines)
    payload = {**node.payload, "content_meta": {}, "edition": "概览"}
    env = compact_envelope(analysis_envelope(frozen, coverage, node.lines, payload))
    topic = report("博主打招呼。", section("专题｜问候", "博主向大家问好。", "s1"), title="问候")
    side = reviewer.replay_side(frozen, env, topic, "合成")
    assert not side.valid
    assert "核心结论或专题" in (side.reason or "")


def test_cross_page_condensation_preserves_evidence_and_revisions(
    reviewer: PromptReviewHandler,
) -> None:
    coverage = sample(
        "甲厂原预计交付增长15%。",
        "乙厂今年的交付预期还是增长5%。",
        "我再说一遍，乙厂今年预计交付增长5%。",
        "更正一下，甲厂把预计交付增幅下调到12%，审批延期还可能影响交付。",
    )
    frozen = snapshot("PT-010")
    frozen.task.variables = _template_variables(resources(), frozen.template)
    pages = []
    for lines, output in (
        (
            coverage.lines[:2],
            report(
                "两厂分别预估交付增幅。",
                section("甲厂预估", "甲厂最初预计交付增长15%。", "s1"),
                section("乙厂预估", "乙厂预计今年交付增长5%。", "s2"),
            ),
        ),
        (
            coverage.lines[2:],
            report(
                "甲厂调整预期，乙厂维持预期。",
                section("乙厂重申", "乙厂仍预期今年交付增加5%。", "s1"),
                section("甲厂修订", "甲厂下调至12%，审批延迟可能影响交付。", "s2"),
            ),
        ),
    ):
        node = chapter_page(coverage, lines)
        env = compact_envelope(analysis_envelope(frozen, coverage, lines, node.payload))
        side = reviewer.replay_side(frozen, env, output, "合成")
        assert side.valid, side.reason
        pages.append(restore(output, env))

    # 中间归并直接使用原编号。两次相同预计只展开一次，仍能分别查到两页。
    merged = navigation(coverage, tuple(pages))
    source = analysis_envelope(frozen, coverage, merged.lines, merged.payload)
    a, b, c, d = (str(line.anchor_id) for line in coverage.lines)
    digest = report(
        "甲厂下调预期，乙厂重申原预测。",
        section("甲厂调整", "甲厂预估由15%下调至12%，仍有审批延期风险。", a, d),
        section("乙厂重申", "乙厂预计今年交付增长5%。", b, c),
    )
    merged_side = reviewer.replay_side(frozen, source, digest, "合成")
    assert merged_side.valid, merged_side.reason
    missing = report("两厂最初的预计增幅。", section("原预测", "两厂各自预计交付增长。", a, b))
    skipped_page = reviewer.replay_side(frozen, source, missing, "合成")
    assert not skipped_page.valid
    assert "uncited_timeline" in (skipped_page.reason or "")

    node = navigation(coverage, (digest,), full=True)
    overview = report(
        "甲厂调低交付预期，乙厂维持原判断。",
        section("结论｜交付预期", "甲厂下调了预期，乙厂维持原预测。", "s1", "s2", "s4"),
        section("专题｜审批风险", "审批延期可能影响甲厂交付。", "s4"),
    )
    detail = report(
        "两厂的交付预期出现分化。",
        section(
            "详述｜交付｜甲厂调整",
            "甲厂将预计交付增幅从15%调低至12%，仍有审批延期风险。",
            "s1",
            "s4",
        ),
        section("详述｜交付｜乙厂维持", "乙厂对今年交付的增长预期仍为5%。", "s2"),
    )
    parts = []
    for edition, output in (("概览", overview), ("详述", detail)):
        payload = {
            **node.payload,
            "edition": edition,
            "chapters": [digest["brief"]],
            "outline": [{"heading": p["heading"], "text": p["text"]} for p in overview["sections"]]
            if edition == "详述"
            else [],
        }
        env = compact_envelope(analysis_envelope(frozen, coverage, node.lines, payload))
        side = reviewer.replay_side(frozen, env, output, "合成")
        assert side.valid, side.reason
        parts.append(restore(output, env))

    transcript = ReplayReport(
        input_hash="合成",
        prompt_versions={"PT-010": tuple(v.id for v in frozen.versions)},
        coverage=coverage,
        timeline=(),
        chapters=tuple(pages),
        coverage_notes=(),
        report=combined(parts[0], parts[1]),
        limitations=(),
    )
    ids = {"session_id": coverage.session_id, "content_id": coverage.content_id}
    view = summary_view(transcript, **ids)
    assert [line.anchor_id for line in view.citations] == [
        line.anchor_id for line in coverage.lines
    ]
    assert [block.text for block in view.sections[2:]] == [p["text"] for p in detail["sections"]]
    assert view.sections[2].anchor_ids == (coverage.lines[0].anchor_id, coverage.lines[3].anchor_id)
    assert view.sections[3].anchor_ids == (coverage.lines[1].anchor_id,)
    assert not view.limitations

    # 5% 属于另一主体。即使该数字在全场出现，也不能借给只引甲厂的标题或正文。
    changed = {**parts[1]["sections"][0], "text": "甲厂预计交付增幅为5%。"}
    bad = {**parts[1], "sections": [changed]}
    with pytest.raises(ValueError, match="数字或标题缺少依据"):
        summary_view(transcript.model_copy(update={"report": combined(parts[0], bad)}), **ids)
    with pytest.raises(ValueError, match="章节重复"):
        combined(transcript.report, parts[1])
