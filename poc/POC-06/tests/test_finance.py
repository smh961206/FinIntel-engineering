from __future__ import annotations

import pytest
from finintel_poc06.finance import FinanceTokenizer, build_tsquery, rrf_fuse
from finintel_poc06.models import RankedHit


def hit(
    chunk_id: str,
    logical_id: str,
    *,
    creator: str = "林衡",
    platform: str = "bilibili",
    source_id: str | None = None,
    score: float = 1.0,
) -> RankedHit:
    return RankedHit(
        chunk_id=chunk_id,
        logical_content_id=logical_id,
        source_content_id=source_id or f"source-{chunk_id}",
        creator=creator,
        platform=platform,
        body=chunk_id,
        score=score,
        channel="test",
    )


def test_finance_tokenizer_preserves_codes_numbers_and_lexicon() -> None:
    tokenizer = FinanceTokenizer()
    segmented = tokenizer.segment("科创50ETF 588000分红率75%，关注具身智能")
    assert "科创50" in segmented
    assert "588000" in segmented
    assert "具身智能" in segmented

    exact = tokenizer.exact_tokens(
        "贵州茅台600519现金分红率75.0%，每股28.60元，000001，日期2026年10月8日"
    )
    assert "600519" in exact
    assert "000001" in exact
    assert "75%" in exact
    assert "28.6元" in exact
    assert "2026-10-08" in exact
    assert "科创50" in tokenizer.exact_tokens("当前科创50估值偏贵")


def test_tsquery_accepts_only_normalized_tokens() -> None:
    query = build_tsquery(["600519' OR 1=1 --", "科创50", "科创50", "ETF"])
    assert query == "'科创50' | 'etf'"


def test_rrf_uses_formula_and_does_not_inflate_duplicate_sources() -> None:
    channels = {
        "vector": [
            hit("a-bili", "logic-a", score=0.9),
            hit("a-douyin", "logic-a", platform="douyin", score=0.8),
            hit("b", "logic-b", creator="周砚", score=0.7),
        ],
        "lexical": [hit("b-lex", "logic-b", creator="周砚", score=5.0)],
    }
    fused = rrf_fuse(channels, rank_constant=60, top_n=2)
    by_id = {item.logical_content_id: item for item in fused}
    assert by_id["logic-a"].score == pytest.approx(1 / 61)
    assert by_id["logic-b"].score == pytest.approx(1 / 62 + 1 / 61)
    assert {platform for platform, _ in by_id["logic-a"].sources} == {
        "bilibili",
        "douyin",
    }


def test_rrf_channel_limit_is_applied_after_distinct_logical_rank() -> None:
    raw = [
        hit(f"dup-{index}", "logic-a", platform=("bilibili", "douyin")[index % 2])
        for index in range(60)
    ]
    raw.extend(hit(f"other-{index}", f"logic-{index}") for index in range(1, 55))
    fused = rrf_fuse({"vector": raw}, channel_limit=50, top_n=50)
    assert len(fused) == 50
    assert "logic-54" not in {item.logical_content_id for item in fused}


def test_rrf_diversity_moves_crowded_creator_down_without_dropping_results() -> None:
    raw = [
        hit("a1", "logic-a1", creator="甲"),
        hit("a2", "logic-a2", creator="甲"),
        hit("a3", "logic-a3", creator="甲"),
        hit("a4", "logic-a4", creator="甲"),
        hit("b1", "logic-b1", creator="乙"),
    ]
    fused = rrf_fuse({"vector": raw}, top_n=5, max_per_creator=2)
    assert [item.logical_content_id for item in fused] == [
        "logic-a1",
        "logic-a2",
        "logic-b1",
        "logic-a3",
        "logic-a4",
    ]


def test_rrf_rejects_cross_creator_logical_collision() -> None:
    with pytest.raises(ValueError, match="crossed creators"):
        rrf_fuse(
            {
                "vector": [
                    hit("a", "logic-a", creator="甲"),
                    hit("b", "logic-a", creator="乙"),
                ]
            }
        )
