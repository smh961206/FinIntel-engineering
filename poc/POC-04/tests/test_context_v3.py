from typing import Any

import pytest
from finintel_poc04.context_v3 import STEP, ReviewedPair, Segment, assess, enrich, resources
from finintel_poc04.correction import sha


def test_temporal_and_creator_isolation() -> None:
    s = Segment("a", "1", STEP, "市场")
    others = [
        Segment("b", "1", 0, "跨博主"),
        Segment("a", "2", 0, "跨分集"),
        Segment("a", "1", 3 * STEP, "不连续"),
        Segment("a", "1", 0, "昨" * 400),
        Segment("a", "1", 2 * STEP, "今" * 400),
    ]
    e = enrich(s, others, {"利率": ["央行"]}, {"a": ["甲"], "b": ["乙"]})
    assert e == dict(
        context=dict(previous="昨" * 300, next="今" * 300),
        glossary=[],
        creator_context=dict(terms=["甲"]),
    )
    with pytest.raises(ValueError, match="多个"):
        enrich(s, [*others, others[-1]], {}, {})


def test_versioned_relevance_and_context_only_recall() -> None:
    m, g = resources()
    assert m["version"] == "3.0.0"
    assert not m["allowed_tools"]
    s = Segment("c", "a", 0, "周期调节")
    e = enrich(s, [Segment("c", "a", STEP, "海力士")], g, {})
    assert e["glossary"][0]["term"] == "逆周期调节"
    assert "铠侠" in {x["term"] for x in e["glossary"]}
    assert len(e["glossary"]) <= 6
    assert not e["creator_context"]["terms"]


def check(
    raw: str, word: str, new: str, *, approved: bool = False, uncertain: bool = False
) -> dict[str, Any]:
    extra = dict(
        context={"next": "还有铠侠"}, glossary=[], creator_context={"terms": ["恒科", "20"]}
    )
    body = dict(
        segment_ref="s",
        proposals=[dict(original=word, replacement=new, reason="同音", uncertain=uncertain)],
    )
    pairs = (
        (
            ReviewedPair(
                review_ref="r1",
                segment_ref="s",
                source_sha256=sha(raw),
                original=word,
                replacement=new,
            ),
        )
        if approved
        else ()
    )
    return assess("s", raw, sha(raw), body, extra, pairs)


def test_hints_never_grant_permission() -> None:
    assert check("凯霞", "凯霞", "铠侠")["review"][0]["tier"] == "supported_review"
    assert check("航科", "航科", "恒科", approved=True, uncertain=True)["review"]
    assert check("航科", "航科", "其他", approved=True)["review"][0]["tier"] == "review"
    result = check("凯霞", "凯霞", "铠侠", approved=True)
    assert result["preview"]["segments"][0]["corrected_text"] == "铠侠"


def test_protected_repeated_and_neighbor_only_terms() -> None:
    assert check("2", "2", "20", approved=True)["review"][0]["tier"] == "hold"
    assert check("凯霞凯霞", "凯霞", "铠侠", approved=True)["review"][0]["tier"] == "hold"
    assert check("市场", "铠侠", "其他")["review"][0]["tier"] == "invalid"


def test_reviews_are_scoped_and_revocable() -> None:
    raw = "航科"
    pair = ReviewedPair(
        review_ref="r1", segment_ref="s", source_sha256=sha(raw), original=raw, replacement="恒科"
    )
    extra = dict(context={}, glossary=[{"term": "恒科"}], creator_context={"terms": []})
    body = dict(
        segment_ref="s",
        proposals=[dict(original=raw, replacement="恒科", reason="同音", uncertain=False)],
    )

    def run(*reviews: ReviewedPair) -> dict[str, Any]:
        return assess("s", raw, sha(raw), body, extra, reviews)

    assert run(pair)["applied_reviews"] == ["r1"]
    for items in [
        (pair.model_copy(update={"segment_ref": "other"}),),
        (pair.model_copy(update={"source_sha256": sha("旧稿")}),),
        (pair.model_copy(update={"revoked": True}), pair),
        (pair, pair.model_copy(update={"replacement": "恒指", "review_ref": "r2"})),
    ]:
        assert not run(*items)["applied_reviews"]
        assert run(*items)["preview"]["segments"][0]["corrected_text"] == raw


@pytest.mark.parametrize(
    ("side", "raw", "word", "new", "neighbor"),
    [
        ("next", "看凯霞。", "凯霞", "铠侠", " 铠侠的业绩"),
        ("previous", "凯霞回升", "凯霞", "铠侠", "关注铠侠！"),
        ("next", "中证两。", "中证两", "中证2000", "２０００啊"),
    ],
)
def test_new_boundary_overlap(side: str, raw: str, word: str, new: str, neighbor: str) -> None:
    pair = ReviewedPair(
        review_ref="r", segment_ref="s", source_sha256=sha(raw), original=word, replacement=new
    )
    result = assess(
        "s",
        raw,
        sha(raw),
        dict(
            segment_ref="s",
            proposals=[dict(original=word, replacement=new, reason="同音", uncertain=False)],
        ),
        dict(context={side: neighbor}, glossary=[{"term": new}], creator_context={"terms": []}),
        (pair,),
    )
    assert result["review"][0]["tier"] == "hold"
    assert side + "_duplicate" in result["review"][0]["reasons"]
    assert not result["applied_reviews"]


def test_combined_boundary_edits_preserve_original_repetition() -> None:
    raw = "市场凯霞"
    pairs = [("凯", "铠"), ("霞", "侠")]
    result = assess(
        "s",
        raw,
        sha(raw),
        dict(
            segment_ref="s",
            proposals=[
                dict(original=a, replacement=b, reason="同音", uncertain=False) for a, b in pairs
            ],
        ),
        dict(
            context={"previous": "市场", "next": "铠侠"}, glossary=[], creator_context={"terms": []}
        ),
        tuple(
            ReviewedPair(
                review_ref=a, segment_ref="s", source_sha256=sha(raw), original=a, replacement=b
            )
            for a, b in pairs
        ),
    )
    assert result["review"][0]["reasons"] == ["next_duplicate"]
    assert result["preview"]["segments"][0]["corrected_text"] == raw
    assert len(result["review"]) == 2
