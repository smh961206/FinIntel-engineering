import json
from typing import Any

import pytest
from finintel_poc04.correction import FIXTURES, preview, schema_v2, sha
from finintel_poc04.replay_correction import project
from jsonschema import Draft202012Validator
from pydantic import ValidationError


def proposal(a: str, b: str, *, uncertain: bool = False) -> dict[str, Any]:
    return dict(original=a, replacement=b, reason="测试词对", uncertain=uncertain)


def run(text: str, *items: dict[str, Any]) -> dict[str, Any]:
    # 合成压力测试，故意让所有词对进入允许集合，验证其余约束仍独立生效。
    return preview(
        "s",
        text,
        sha(text),
        dict(segment_ref="s", proposals=list(items)),
        trusted_pairs=frozenset((x["original"], x["replacement"]) for x in items),
    )


def test_pinned_manifest() -> None:
    manifest = json.loads((FIXTURES / "manifest.json").read_text())
    for path, checksum in manifest["sha256"].items():
        assert sha((FIXTURES / path).read_text()) == checksum
    schema = json.loads((FIXTURES / manifest["output_schema"]).read_text())
    assert schema == schema_v2()
    Draft202012Validator.check_schema(schema)
    assert not manifest["allowed_tools"]


def test_host_offsets_unicode_length_changes_and_replay() -> None:
    raw = "📈费办，凯霞涨了2%。"
    result = run(raw, proposal("凯霞", "铠侠"), proposal("费办", "费城半导体指数"))
    seg = result["preview"]["segments"][0]
    assert not result["review"]
    assert seg["corrected_text"] == "📈费城半导体指数，铠侠涨了2%。"
    assert [e["start"] for e in seg["edits"]] == [1, 4]
    replay = raw
    for e in reversed(seg["edits"]):
        assert raw[e["start"] : e["end"]] == e["original"]
        replay = replay[: e["start"]] + e["replacement"] + replay[e["end"] :]
    assert replay == seg["corrected_text"]


@pytest.mark.parametrize(
    ("before", "after"),
    [
        ("20.0", "2.0"),
        ("２０", "２"),
        ("000001", "00001"),
        ("ETF", "ETN"),
        ("三月", "四月"),
        ("万元", "亿元"),
        ("买", "卖"),
        ("不看好", "看好"),
        ("亏损", "亏损5%"),
        ("股股", "股份"),
        ("－", "＋"),
    ],
)
def test_protected_even_when_listed(before: str, after: str) -> None:
    r = run(before, proposal(before, after))
    assert r["preview"]["segments"][0]["corrected_text"] == before
    assert "protected" in r["review"][0]["reasons"]


def test_no_implicit_approval_or_forced_disambiguation() -> None:
    p = proposal("甲", "乙")
    result = preview("s", "甲", sha("甲"), dict(segment_ref="s", proposals=[p]))
    assert result["review"][0]["reasons"] == ["unapproved"]
    r = run("甲甲甲", proposal("甲甲", "乙"), proposal("丙", "丁"))
    assert [x["reasons"] for x in r["review"]] == [["ambiguous"], ["not_found"]]
    assert not r["preview"]["segments"][0]["edits"]


def test_conflicts_and_uncertainty_block_only_affected_terms() -> None:
    r = run(
        "甲乙丙丁戊",
        proposal("甲乙", "甲"),
        proposal("乙丙", "丙"),
        proposal("丁", "甲", uncertain=True),
        proposal("戊", "己"),
    )
    assert r["preview"]["segments"][0]["corrected_text"] == "甲乙丙丁己"
    assert [x["reasons"] for x in r["review"]] == [["overlap"], ["overlap"], ["uncertain"]]


def test_block_overlapping_repeated_uncertain_term() -> None:
    r = run("甲乙甲", proposal("乙甲", "丙"), proposal("甲", "丁", uncertain=True))
    assert not r["preview"]["segments"][0]["edits"]


def test_integrity_and_model_authority() -> None:
    base = dict(segment_ref="s", proposals=[])
    with pytest.raises(ValueError, match="版本"):
        preview("s", "乙", sha("甲"), base)
    with pytest.raises(ValueError, match="引用"):
        preview("t", "甲", sha("甲"), base)
    invalid: list[dict[str, Any]] = [
        dict(base, corrected_text="甲"),
        dict(base, proposals=[dict(proposal("甲", "乙"), start=0)]),
        dict(base, proposals=[proposal("甲", "")]),
    ]
    for bad in invalid:
        with pytest.raises(ValidationError):
            preview("s", "甲", sha("甲"), bad)
    assert preview("s", "甲", sha("甲"), base)["preview"]["segments"][0]["corrected_text"] == "甲"


def test_legacy_projection_does_not_trust_positions_or_text() -> None:
    seg = dict(
        segment_ref="s",
        corrected_text="无关全文",
        edits=[dict(start=99, end=100, original="甲乙", replacement="丙", reason="同音")],
        uncertain_terms=[dict(text="乙")],
    )
    result = run("甲乙", *project(seg)["proposals"])
    assert result["review"][0]["reasons"] == ["uncertain"]
    assert result["preview"]["segments"][0]["corrected_text"] == "甲乙"
