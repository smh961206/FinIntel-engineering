from __future__ import annotations

import pytest
from finintel_poc06.metrics import (
    latency_summary,
    mrr_at_k,
    ndcg_at_k,
    percentile,
    recall_at_k,
)


def test_retrieval_metrics() -> None:
    ranked = ["a", "b", "c", "d"]
    assert recall_at_k(ranked, ["b", "d", "z"], 3) == pytest.approx(1 / 3)
    assert mrr_at_k(ranked, ["b", "d"], 10) == pytest.approx(1 / 2)
    assert ndcg_at_k(ranked, ["b", "d"], 4) == pytest.approx(
        (1 / 1.584962500721156 + 1 / 2.321928094887362) / (1 + 1 / 1.584962500721156),
        abs=1e-6,
    )


@pytest.mark.parametrize("quantile", [-0.1, 1.1])
def test_percentile_rejects_invalid_quantile(quantile: float) -> None:
    with pytest.raises(ValueError, match="between 0 and 1"):
        percentile([1.0], quantile)


def test_latency_summary_uses_interpolated_p95() -> None:
    summary = latency_summary([1, 2, 3, 4, 100])
    assert summary["p50_ms"] == 3
    assert summary["p95_ms"] == 80.8
