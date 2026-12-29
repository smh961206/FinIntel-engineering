"""对照 12 月 27、29 日长场及 B 站短场的合成回归。"""

from dataclasses import replace
from typing import Any

import pytest

from finintel.ai.runtime import _validation_reason
from finintel.ai.validation import ChapterOmission, SummaryValidationError
from finintel.summary_focus import CONTEXT_POLICY
from finintel.timeline.summary_tasks import (
    chapter_excerpt,
    chapter_page,
    fits,
    navigation,
    overview_node,
    pack_pages,
    summary_diagnostic,
)
from test_live_evidence import check, envelope
from test_pt010_finance_focus import _plan
from test_summary_stage_recovery import _chapter, _execution, _task


@pytest.mark.parametrize(
    ("count", "at", "episode"),
    [
        (
            1448,
            990,
            [
                "哪些人参与？",
                "需要相应能力。",
                "机构投资人。",
                "他要进场。",
                "通过宽基进场。",
                "不等于人人都要买。",
            ],
        ),
        (1448, 414, ["便宜有条件。", "警惕价值陷阱。", "先看是否有持续盈利能力。"]),
        (
            970,
            44,
            ["海外市场配置。", "预计明年。", "环境会发生变化。", "和今年不一样。", "说的是境外。"],
        ),
    ],
)
def test_context_keeps_answer_and_scope_without_expanding_budget(
    count: int, at: int, episode: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = _plan(count)
    assert plan.frozen
    assert CONTEXT_POLICY in plan.snapshot.task.body
    original = plan.frozen.coverage
    lines = list(original.lines)
    for i, value in enumerate(episode, at):
        lines[i] = lines[i].model_copy(update={"text": value})
    coverage = original.model_copy(update={"lines": tuple(lines)})
    leaves = tuple(chapter_excerpt(page) for page in pack_pages(coverage, 8192))
    plan = replace(
        plan, frozen=replace(plan.frozen, coverage=coverage), chapters=leaves, leaf_chapters=leaves
    )
    stage, _, _ = _execution(plan, _task(plan, "RUNNING"), None, monkeypatch)
    (node,) = stage.editions("overview")
    assert fits(node)
    assert set(lines[at : at + len(episode)]) <= set(node.lines)
    assert len(node.lines) <= len(leaves) + 180
    assert set(coverage.lines[count // 2 - 1 : count // 2 + 3]) <= set(node.lines)
    plan.snapshot.task.body = plan.snapshot.task.body.replace(CONTEXT_POLICY, "")
    (legacy,) = stage.editions("overview")
    assert (
        legacy.lines == overview_node(navigation(coverage, leaves, full=True), focused=True).lines
    )
    assert not set(lines[at : at + len(episode)]) <= set(legacy.lines)


def test_short_keeps_all_and_chapter_checkpoints_are_not_citations() -> None:
    plan = _plan(166)
    assert plan.frozen
    cov = plan.frozen.coverage
    full = navigation(cov, plan.chapters, full=True)
    assert overview_node(full, focused=True, contextual=True).lines == cov.lines
    old = chapter_page(cov, cov.lines)
    new = chapter_page(cov, cov.lines, contextual=True)
    assert old.lines == new.lines
    assert old.payload["timeline"] == new.payload["timeline"]
    assert "check_through" not in old.payload["content_meta"]
    meta = new.payload["content_meta"]
    assert meta["check_through"] == ["s30", "s60", "s90", "s120", "s150", "s166"]
    assert meta["min_section_count"] == 4
    with pytest.raises(ChapterOmission):
        check(envelope("PT-010", ["早上好。", "下午好。"]), _chapter(["s1"]))


def test_mixed_error_cannot_be_recovered_as_missing_refs_only() -> None:
    env = envelope("PT-010", ["这项可以。", "我刚买了。"])
    value = _chapter(["s1"])
    value["sections"][0]["text"] = "博主本人刚买入。"
    with pytest.raises(SummaryValidationError) as caught:
        check(env, value)
    diagnostic = summary_diagnostic(_validation_reason(caught.value))
    assert "live_trade@sections.0.text" in diagnostic
    assert "uncited_chapter_anchors@sections" in diagnostic
    assert "买入" not in diagnostic


@pytest.mark.parametrize("key", ["s88", "s999 不能流出原文"])
def test_unknown_ref_value_is_not_persisted(key: str) -> None:
    value: dict[str, Any] = _chapter([key])
    with pytest.raises(SummaryValidationError) as caught:
        check(envelope("PT-010", ["欢迎。"]), value)
    reason = summary_diagnostic(_validation_reason(caught.value))
    assert key not in reason
    assert "unknown_ref@" in reason
    assert summary_diagnostic(reason + " 未获许可") == "MODEL_SEMANTIC"
    assert summary_diagnostic("MODEL_SEMANTIC: arbitrary@title") == "MODEL_SEMANTIC"
