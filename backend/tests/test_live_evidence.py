"""用合成的近义正反例复现跨阶段失真，不调用平台或模型。"""

from datetime import UTC, datetime
from typing import Any

import pytest

from finintel.ai.errors import SemanticValidationError
from finintel.ai.models import PromptAnchor, PromptEnvelope, RunMode
from finintel.ai.prompt_review import NO_TOOLS
from finintel.ai.validation import ChapterOmission, SemanticContext
from finintel.transcription.candidates import apply_proposals
from reading_quality import reading_window
from test_ai_prompts import snapshot
from test_ai_strict_validation import validator
from test_live_window_summary import append, output
from test_summary_stage_recovery import _chapter


def check(env: PromptEnvelope, value: dict[str, Any], *, old: bool = False) -> None:
    version = snapshot(env.task_code)
    validator().semantic(
        env.task_code,
        value,
        SemanticContext(
            env, None, NO_TOOLS, template_body="历史模板" if old else version.task.body
        ),
        schema_path=version.template.output_schema,
    )


def envelope(code: str, lines: list[str]) -> PromptEnvelope:
    anchors = tuple(
        PromptAnchor(ref=f"s{i}", text="我刚买了。", location={}) for i in range(1, len(lines) + 1)
    )
    payload: dict[str, Any]
    if code == "PT-003":
        payload = {
            "new_segments": [
                {"anchor_refs": [a.ref], "text": text}
                for a, text in zip(anchors, lines, strict=True)
            ],
            "allowed_operations": ["APPEND"],
            "current_entries": [{"summary": "可以买。"}],
        }
    else:
        payload = {
            "content_meta": {"anchor_coverage": "all-v1"},
            "timeline": [],
            "final_transcript": [
                {"ref": a.ref, "text": text} for a, text in zip(anchors, lines, strict=True)
            ],
        }
    return PromptEnvelope(
        task_code=code,
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        anchors=anchors,
        payload=payload,
    )


def delta(text: str, heading: str = "市场观察", refs: list[str] | None = None) -> dict[str, Any]:
    item: dict[str, Any] = append(refs or ["s1"])
    item["entry"].update(heading=heading, summary=text)
    return output(item)


@pytest.mark.parametrize(
    ("raw", "wrong", "reason"),
    [
        ("乙是可以的，有反应。买乙的人很少。", "博主认为乙可以买。", "live_trade"),
        ("我都不唱空，但我我也买就。", "不再唱空，也不买入。", "live_trade"),
        (
            "到时候，你又会说，老师我刚买了呀。",
            "面对有人问为何喊顶，博主答自己刚买了。",
            "live_trade",
        ),
        ("评论区有人说我刚买了。", "博主表示自己已经买入。", "live_trade"),
        ("不能加杠杆。", "博主建议加杠杆。", "live_trade"),
        ("如果回调可以买。", "博主认为可以买。", "live_trade"),
        ("不建议买入。", "可以买。", "live_trade"),
        ("可以买书。", "可以买入。", "live_trade"),
        ("净流入三百亿.28亿元。", "净流入三百亿点二八亿元。", "live_number"),
        ("净流出30亿元。", "净流入30亿元。", "live_direction"),
        ("下跌2％。", "上涨2%。", "live_direction"),
        ("我买了吗？", "博主已买入。", "live_trade"),
        ("跌了0.38。", "跌了0.38%。", "live_number"),
        ("较前下降2个百分点。", "较前下降2%。", "live_number"),
        ("沪深300的日线。", "沪深300日线跌了3%。", "live_number"),
    ],
)
def test_unsafe_timeline(raw: str, wrong: str, reason: str) -> None:
    env = envelope("PT-003", [raw])
    check(env, delta(wrong), old=True)
    with pytest.raises(SemanticValidationError, match=reason):
        check(env, delta(wrong))


@pytest.mark.parametrize(
    "text",
    [
        "我刚买了。",
        "博主称自己已经买入。",
        "博主提到网友问能否买入。",
        "如果回调可以买。",
        "博主说不建议加杠杆。",
        "博主称自己买了一本书。",
        "金额约为2亿元。",
    ],
)
def test_supported_or_qualified_statement(text: str) -> None:
    check(
        envelope(
            "PT-003",
            [
                "我刚买了。金额约为2亿元。如果回调可以买。不建议加杠杆。网友问能否买入。我买了一本书。"
            ],
        ),
        delta(text),
    )


def test_heading_and_order_checked_before_truncation() -> None:
    env = envelope("PT-003", ["早。", "晚。"])
    with pytest.raises(SemanticValidationError, match="timeline_order"):
        check(env, delta("问候。", refs=["s2", "s1"]))
    with pytest.raises(SemanticValidationError, match="timeline_heading"):
        check(env, delta("问候。", "这是一个超过十五个字符的没有标点的很长的标题", ["s1", "s2"]))
    with pytest.raises(SemanticValidationError, match="live_trade"):
        check(env, delta("问候。", "博主刚买入", ["s1", "s2"]))


def test_summary_cannot_borrow_another_sections_evidence_or_recover_only_citations() -> None:
    env = envelope("PT-010", ["这一项可以。", "我刚买了。"])
    value = _chapter(["s1"])
    value["sections"][0]["text"] = "博主本人刚买入。"
    with pytest.raises(SemanticValidationError, match="live_trade") as exc:
        check(env, value)
    assert not isinstance(exc.value, ChapterOmission)
    value["sections"] += _chapter(["s2"])["sections"]
    with pytest.raises(SemanticValidationError, match="live_trade"):
        check(env, value)
    value["sections"][0]["text"] = "谈及市场表现。"
    value["brief"] = "博主答自己刚买了。"
    with pytest.raises(SemanticValidationError, match="live_trade@brief"):
        check(env, value)
    value["brief_anchor_refs"] = ["s2"]
    check(env, value)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        ("流入三。", "亿元。"),
        ("如果缩量。", "就先等等。"),
        ("我说的不是。", "下跌，而是涨幅放缓。"),
    ],
)
def test_boundaries_respect_meaning_and_mandatory_gaps(left: str, right: str) -> None:
    for i in [1, 2]:
        _, _, env = reading_window({"segments": [left, right], "sequence_nos": [0, i]})
        refs = env.payload["boundary_refs"]
        bad = {"sentence_end_refs": refs, "paragraph_end_refs": refs}
        check(env, bad, old=True)
        if i == 1:
            with pytest.raises(SemanticValidationError, match="reading_continuity"):
                check(env, bad)
            check(env, {"sentence_end_refs": refs[1:], "paragraph_end_refs": refs[1:]})
        else:
            check(env, bad)


@pytest.mark.parametrize(
    ("raw", "replacement"),
    [
        ("卖入", "买入"),
        ("若回调", "回调"),
        ("可能", "肯定"),
        ("网友说", "博主说"),
        ("加仓", "清仓"),
    ],
)
def test_even_approved_alias_cannot_invent_actions(raw: str, replacement: str) -> None:
    proposal = {
        "original": raw,
        "replacement": replacement,
        "reason": "相近读音",
        "uncertain": False,
    }
    result = apply_proposals(
        "s01", raw, {"segment_ref": "s01", "proposals": [proposal]}, {raw: replacement}, {}
    )
    assert result["corrected_text"] == raw
    assert result["uncertain_terms"]
    assert not result["edits"]


def test_partial_term_cannot_change_action_in_context() -> None:
    from finintel.ai.prompt_review import validate_domain

    proposed = {"original": "加", "replacement": "清", "reason": "音近", "uncertain": False}
    value = {"segment_ref": "s01", "proposals": [proposed]}
    raw = "准备加仓。"
    result = apply_proposals("s01", raw, value, {"加": "清"}, {})
    assert result["corrected_text"] == raw
    assert result["uncertain_terms"]
    env = envelope("PT-025", [raw]).model_copy(
        update={"payload": {"segments": [{"raw_text": raw, "segment_ref": "s01"}]}}
    )
    with pytest.raises(ValueError, match="原意"):
        validate_domain("PT-025", env, value)
    proposed["uncertain"] = True
    validate_domain("PT-025", env, value)


@pytest.mark.parametrize(
    ("raw", "summary"),
    [
        ("成交额在12月2号达到3亿元。", "12月2日成交额为3亿元。"),
        ("沪深300。它的日线接近前低，沪深300的月线。", "沪深300日线接近前低，并回顾沪深300月线。"),
        ("2026年股指下跌。", "博主回顾2026年股指。"),
        ("各位网友不要加杠杆。", "不要加杠杆。"),
        ("他一点杠杆都不加。", "坚持不加杠杆。"),
        ("这本书可以买第三版。", "博主建议买第三版。"),
        ("甲涨3%，乙跌3%。", "乙跌3%。"),
    ],
)
def test_non_trading_language_and_equal_date(raw: str, summary: str) -> None:
    check(envelope("PT-003", [raw]), delta(summary))


def test_template_markers_survive_all_summary_stages() -> None:
    from finintel.ai.live_evidence import CONTINUITY_POLICY, EVIDENCE_POLICY
    from finintel.ai.summary_stages import stage_body

    assert CONTINUITY_POLICY in snapshot("PT-026").task.body
    assert EVIDENCE_POLICY in snapshot("PT-003").task.body
    for stage in (None, "概览", "详述", "补充", "综述"):
        assert EVIDENCE_POLICY in stage_body(snapshot("PT-010").task.body, stage)
