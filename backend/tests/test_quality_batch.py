"""五场限定任务与常规直播相互隔离。"""

import asyncio
from decimal import Decimal
from typing import Any
from unittest.mock import AsyncMock
from uuid import uuid4

import pytest

from finintel.ai.scene_routing import FrozenRoute, default_route
from finintel.ai.service_policy import PolicyVersion, ServicePolicy, freeze_task_route
from finintel.quality_batch import (
    BATCH_ID,
    KINDS,
    OUTPUT_CAP,
    SESSION_IDS,
    bind_quality_batch,
    check_spend,
    validate_batch,
)
from finintel.runtime.service import TaskDraft


def batch() -> dict[str, Any]:
    return {
        "batch_id": BATCH_ID,
        "session_id": str(next(iter(SESSION_IDS))),
        "prompt_ids": [str(uuid4()) for _ in range(3)],
        "base_version_id": str(uuid4()),
    }


def test_no_asr_no_retired_session_no_other_batch() -> None:
    b = batch()
    assert len(SESSION_IDS) == 5
    assert validate_batch(b) in SESSION_IDS
    for wrong in (
        {"batch_id": str(uuid4())},
        {"session_id": "9ac1668a-ab01-4918-b673-b24869b03eb3"},
        {"prompt_ids": [str(uuid4())] * 3},
        {"base_version_id": ""},
        {"limit": 6},
    ):
        with pytest.raises(ValueError, match=r"重算|场次|提示词|UUID"):
            validate_batch({**b, **wrong})
    raw = TaskDraft(
        kind="live_segment.asr",
        queue="batch",
        workflow_key="live",
        workflow_version="1",
        scope_key=b["session_id"],
        node_id="asr",
        semantic_inputs={},
        config_signature="fixture",
        content_id=uuid4(),
    )
    with pytest.raises(ValueError, match="非本批授权阶段"):
        bind_quality_batch(raw, b)


@pytest.mark.parametrize("code", list(KINDS))
def test_scoped_identity_and_limits_preserve_normal_route(code: str) -> None:
    b = batch()
    handler = {"PT-025": "live_correct_real", "PT-026": "transcript.reading_layout"}.get(
        code, "live.analysis"
    )
    ordinary = TaskDraft(
        kind=KINDS[code],
        queue="batch",
        workflow_key="live",
        workflow_version="1",
        scope_key=b["session_id"],
        node_id="fixture",
        semantic_inputs={"code": code},
        config_signature="fixture",
        content_id=uuid4(),
        handler=handler,
        external_side_effects=True,
    )
    scoped = bind_quality_batch(ordinary, b)
    assert ordinary.idempotency_key() != scoped.idempotency_key()
    assert bind_quality_batch(scoped, b).idempotency_key() == scoped.idempotency_key()
    with pytest.raises(ValueError, match="重算基线冲突"):
        bind_quality_batch(scoped, batch())
    db = AsyncMock()
    route = default_route(code)
    db.scalar.return_value = PolicyVersion(
        revision=3, published_at=None, policy=ServicePolicy(routes={code: route})
    ).model_dump(mode="json")
    normal = ordinary.manifest()
    asyncio.run(freeze_task_route(db, normal))
    row = scoped.manifest()
    asyncio.run(freeze_task_route(db, row))
    assert "quality_limit" not in normal
    limit = row["quality_limit"]
    assert isinstance(limit, dict)
    assert limit["published_route"] == normal["chat_policy"]
    frozen = FrozenRoute.model_validate(row["chat_policy"])
    assert frozen.route.max_tokens == min(OUTPUT_CAP[code], route.max_tokens)
    if code == "PT-010":
        assert 20_695 <= OUTPUT_CAP[code] == 24_576
        for profile in ("overview", "detail", "chapter_page", "chapter_merge"):
            assert frozen.route.resolve(profile).max_tokens == min(
                24_576, route.resolve(profile).max_tokens
            )
    assert row["semantic_inputs"] == {"code": code, "quality_batch": b}


def test_hard_limit_includes_repair_and_fails_closed() -> None:
    settled = [("settled", Decimal("4.9"), "CNY"), ("settled", Decimal("0.09"), "CNY")]
    assert check_spend(settled, Decimal(".01")) == Decimal("4.99")
    with pytest.raises(ValueError, match="剩余额度不足"):
        check_spend(settled, Decimal(".01000001"))
    for state in ("reserved", "submitted", "unknown", "settled"):
        with pytest.raises(ValueError, match="在途或未核实费用"):
            check_spend([(state, None, None)], Decimal(".01"))
    for paid, currency in [(Decimal("NaN"), "CNY"), (Decimal(-1), "CNY"), (Decimal(0), "USD")]:
        with pytest.raises(ValueError, match="在途或未核实费用"):
            check_spend([("settled", paid, currency)], Decimal(".01"))


def test_only_scoped_content_blocks_ordinary_dispatch() -> None:
    from dataclasses import replace

    from finintel.quality_batch import CONTENT_BY_SESSION, guard_dispatch

    db = AsyncMock()
    basic = TaskDraft(
        kind=KINDS["PT-026"],
        queue="batch",
        workflow_key="live",
        workflow_version="1",
        scope_key="p",
        node_id="reading",
        semantic_inputs={},
        config_signature="fixture",
        content_id=next(iter(CONTENT_BY_SESSION.values())),
    )
    asyncio.run(guard_dispatch(db, replace(basic, kind="live_segment.asr")))
    asyncio.run(guard_dispatch(db, replace(basic, content_id=uuid4())))
    db.scalar.assert_not_called()
    db.scalar.return_value = True
    with pytest.raises(ValueError, match="正在定向"):
        asyncio.run(guard_dispatch(db, basic))
    db.scalar.return_value = False
    asyncio.run(guard_dispatch(db, basic))
    with pytest.raises(ValueError, match="身份不符"):
        asyncio.run(guard_dispatch(db, replace(basic, input_manifest={"quality_batch": batch()})))


def test_last_call_reserve_caps_never_raise_policy() -> None:
    from finintel.quality_batch import FINAL_LIMIT, LAST_SESSION

    assert FINAL_LIMIT - Decimal("4.63922576") == Decimal("0.360774")
    db = AsyncMock()
    db.scalar.return_value = None
    b = {**batch(), "session_id": str(LAST_SESSION)}

    def make(code: str) -> dict[str, Any]:
        return {
            "runtime_handler": "live.analysis",
            "quality_batch": b,
            "semantic_inputs": {"code": code, "page": 18, "quality_batch": b},
        }

    m = make("PT-003")
    asyncio.run(freeze_task_route(db, m))
    assert m["chat_policy"]["route"]["max_tokens"] <= 1280
    m = make("PT-010")
    m["quality_output_cap"] = 12000
    asyncio.run(freeze_task_route(db, m))
    assert (
        FrozenRoute.model_validate(m["chat_policy"]).route.resolve("overview").max_tokens <= 12000
    )
    for bad in (True, 0, 24577):
        with pytest.raises(ValueError, match="收紧"):
            asyncio.run(freeze_task_route(db, {**make("PT-010"), "quality_output_cap": bad}))
    with pytest.raises(ValueError, match="收紧"):
        asyncio.run(freeze_task_route(db, {**make("PT-003"), "quality_output_cap": 900}))
