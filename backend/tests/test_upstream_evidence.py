"""新版本的输出示例、修复建议和词对召回，旧版不追溯。"""

from typing import Any

import pytest

from finintel.ai.errors import SemanticValidationError
from finintel.ai.live_evidence import broken_sentences
from finintel.ai.models import AgentDecision
from finintel.ai.prompts import PromptCompiler
from finintel.ai.strict_json import parse_strict_json
from finintel.ai.upstream_evidence import unverified_terms
from finintel.transcription.candidates import Term, relevant_terms
from test_ai_prompts import resources, snapshot
from test_live_evidence import check, delta, envelope


def test_model_example_compiles_and_closes_outer_decision() -> None:
    version = snapshot("PT-003")
    sample = envelope("PT-003", ["资金与情绪相反。"])
    sample.payload.update(base_version_ref=None, watermark=1)
    result = PromptCompiler(resources()).compile(version, sample)
    (example,) = [s for s in version.task.body.split("`") if s.startswith('{"decision":')]
    assert example in result.messages[0].content
    assert "明确的投资前提不能被后来的问答挤掉" in result.messages[0].content
    assert "属于被读的提议" in result.messages[0].content
    output = AgentDecision.model_validate(parse_strict_json(example)).output
    assert output
    output["operations"][0]["entry"]["anchor_refs"] = ["s1"]
    check(sample, output)


@pytest.mark.parametrize(
    ("raw", "claim", "error"),
    [
        ("金额达到二。万零一亿.25亿元。", "合计二万零一亿余元。", "live_amount"),
        ("借款成本2.1，收益5.2。", "收益5.2%。", "补百分号"),
        ("假如明天他会问，我刚买了呀。", "博主承认刚买股票。", "live_speaker"),
    ],
)
def test_require_repair_of_unsupported_details(raw: str, claim: str, error: str) -> None:
    sample = envelope("PT-003", [raw])
    with pytest.raises(SemanticValidationError, match=error):
        check(sample, delta(claim))
    check(sample, delta("讨论持有风险。"))
    check(sample, delta(claim), old=True)


@pytest.mark.parametrize(
    ("raw", "claim"),
    [
        ("总额达到二万亿元。", "总额二万亿元。"),
        ("我刚买了基金。", "博主承认刚买基金。"),
        ("他说我刚买了书。", "博主刚买了书。"),
        ("明天你会说，我刚买了。", "博主设想听众刚买了。"),
    ],
)
def test_keep_supported_or_non_trade_claims(raw: str, claim: str) -> None:
    check(envelope("PT-003", [raw]), delta(claim))


@pytest.mark.parametrize(
    ("before", "after"), [("合计二。", "万零二亿元。"), ("你又会。", "老师怎么办？")]
)
def test_spoken_break_respects_old_version_and_required_boundaries(before: str, after: str) -> None:
    point = {"boundary_ref": "s0:4", "before": before, "after": "", "required": False}
    payload = {"segments": [{"sequence_no": 1, "text": after}], "candidates": [point]}
    assert not broken_sentences(payload, ["s0:4"])
    assert broken_sentences(payload, ["s0:4"], spoken=True) == ["s0:4"]
    point["required"] = True
    assert not broken_sentences(payload, ["s0:4"], spoken=True)


def test_alias_in_target_wins_over_context_and_ambiguity_blocks() -> None:
    crowded = tuple(Term(term=f"名称{i}", cues=("市场", "行情", "走势")) for i in range(8))
    target = Term(term="融资融券", approved_aliases=("融资容券",))
    selected, _, pairs = relevant_terms("市场行情走势，融资容券。", {}, (*crowded, target), ())
    assert target in selected
    assert len(selected) == 6
    assert pairs == {"融资容券": "融资融券"}
    _, _, pairs = relevant_terms(
        "融资容券", {}, (target,), (Term(term="其他", approved_aliases=("融资容券",)),)
    )
    assert not pairs


def test_unverified_term_never_counted_as_certain() -> None:
    env = envelope("PT-025", ["测试"]).model_copy(
        update={
            "payload": {
                "segment_refs": ["s01"],
                "segments": [{"raw_text": "融资容券", "segment_ref": "s01"}],
            }
        }
    )
    item: dict[str, Any] = {
        "original": "融资容券",
        "replacement": "融资融券",
        "uncertain": False,
        "reason": "同音",
    }
    out = {"segment_ref": "s01", "proposals": [item]}
    assert unverified_terms(env, out) == [0]
    with pytest.raises(SemanticValidationError, match="term_pair"):
        check(env, out)
    check(env, out, old=True)
    approved = env.model_copy(update={"creator_context": {"aliases": {"融资融券": ["融资容券"]}}})
    check(approved, out)
    item["uncertain"] = True
    check(env, out)


def test_prompt_example_omits_incomplete_words_and_keeps_required_end() -> None:
    version = snapshot("PT-026")
    (example,) = [s for s in version.task.body.split("`") if s.startswith('["s5:')]
    actual = parse_strict_json(example)
    segments = ["市场的这种。", "变化还是。", "有意义的。再看黄金。"]
    refs = [
        f"s{i}:{j}"
        for i, text in enumerate(segments, 3)
        for j, char in enumerate(text, 1)
        if char == "。"
    ]
    assert all(ref in version.task.body for ref in refs)
    assert actual == refs[2:]


def test_timeline_does_not_invent_currency_or_a_percentage() -> None:
    sample = envelope("PT-003", ["该ETF流入300亿以上。占比97.58。"])
    check(sample, delta("该ETF流入300亿以上。"))
    for claim in ["该ETF流入300亿元以上。", "占比97.58%。"]:
        with pytest.raises(SemanticValidationError, match="live_number"):
            check(sample, delta(claim))
