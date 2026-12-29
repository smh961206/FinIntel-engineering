"""真实评测单收紧双侧上限，测试只使用内存中的策略。"""

import asyncio
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest
from pydantic import ValidationError

from finintel.ai.prompt_review import REAL_KINDS, ReviewWrite
from finintel.ai.scene_routing import FrozenRoute, default_route
from finintel.ai.service_policy import PolicyVersion, ServicePolicy, freeze_task_route
from finintel.summary_phases import PROFILE_PHASES


def request(code: str) -> dict[str, Any]:
    return dict(
        candidate_version_id=uuid4(),
        baseline_version_id=uuid4(),
        task_code=code,
        mode="provider",
        source_run_id=uuid4(),
        review_model="flash",
        max_cost_cny=Decimal("0.5"),
    )


@pytest.mark.parametrize("code", list(REAL_KINDS))
def test_single_bill_can_only_lower_both_sides(code: str) -> None:
    db = AsyncMock()
    route = default_route(code)
    snapshot = PolicyVersion(
        revision=3, published_at=None, policy=ServicePolicy(routes={code: route})
    )
    db.scalar.return_value = snapshot.model_dump(mode="json")
    payload = request(code)
    original = ReviewWrite.model_validate(payload).model_dump(mode="json")
    assert "max_output_tokens" not in original
    for cap in (None, 2048, 10000, 393216):
        body = ReviewWrite.model_validate({**payload, "max_output_tokens": cap})
        row: dict[str, Any] = {
            "runtime_handler": "prompt.review",
            "external_side_effects": True,
            "semantic_inputs": {"request": body.model_dump(mode="json")},
        }
        asyncio.run(freeze_task_route(db, row))
        if cap is None:
            assert "review_only_limit" not in row
            if code == "PT-027":
                assert "chat_policy" not in row
                continue
        else:
            assert row["review_only_limit"] == {
                "published_route": FrozenRoute(code=code, revision=3, route=route).model_dump(
                    mode="json"
                ),
                "authorized_max_output_tokens": cap,
            }
        frozen = FrozenRoute.model_validate(row["chat_policy"])
        assert frozen.revision == 3
        for profile in (None, *PROFILE_PHASES):
            before = route.resolve(profile).model_dump(exclude={"profiles"})
            assert frozen.route.resolve(profile).model_dump(exclude={"profiles"}) == {
                **before,
                "max_tokens": min(cap or before["max_tokens"], before["max_tokens"]),
            }
        assert db.scalar.return_value == snapshot.model_dump(mode="json")


@pytest.mark.parametrize("bad", [0, -1, 393217, True, 1.2, "1024"])
def test_invalid_cap(bad: object) -> None:
    with pytest.raises(ValidationError):
        ReviewWrite.model_validate({**request("PT-010"), "max_output_tokens": bad})


def test_no_budget_or_replay_cannot_opt_in() -> None:
    payload = {**request("PT-010"), "max_output_tokens": 1000}
    with pytest.raises(ValidationError):
        ReviewWrite.model_validate({**payload, "max_cost_cny": None})
    manifest: dict[str, object] = {
        "runtime_handler": "prompt.review",
        "semantic_inputs": {"request": payload},
    }
    with pytest.raises(ValueError, match="真实评测"):
        asyncio.run(freeze_task_route(AsyncMock(), manifest))
    manifest["external_side_effects"] = True
    payload["mode"] = "replay"
    with pytest.raises(ValueError, match="真实评测"):
        asyncio.run(freeze_task_route(AsyncMock(), manifest))
