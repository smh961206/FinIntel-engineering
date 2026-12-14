from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from finintel_poc03.douyin_ab_sign import a_bogus_sign


def test_a_bogus_matches_pinned_upstream_golden_vector() -> None:
    fixture = cast(
        dict[str, Any],
        json.loads(Path("fixtures/douyin-a-bogus-golden.json").read_text(encoding="utf-8")),
    )
    input_data = cast(dict[str, Any], fixture["input"])

    assert (
        a_bogus_sign(
            cast(str, input_data["query"]),
            cast(str, input_data["user_agent"]),
            timestamp_ms=cast(int, input_data["timestamp_ms"]),
        )
        == fixture["expected"]
    )


@pytest.mark.parametrize(("query", "user_agent"), [("", "ua"), ("query", "")])
def test_a_bogus_rejects_empty_inputs(query: str, user_agent: str) -> None:
    with pytest.raises(ValueError):
        a_bogus_sign(query, user_agent)
