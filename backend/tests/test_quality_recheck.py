"""ADR-331 已结账的单窗原答。无模型、无真实数据。"""

from decimal import Decimal
from hashlib import sha256
from typing import Any
from uuid import uuid4

import pytest

from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, Task, UsageLedger, UsageReservation
from finintel.runtime.service import TaskDraft
from finintel.timeline.quality_recheck import SOURCE, original_answer, recheck_draft
from finintel.timeline.quality_windows import checkpoints


def _source() -> tuple[TaskDraft, Task]:
    d = TaskDraft(
        kind="live.topics",
        handler="live.analysis",
        queue="realtime_analysis",
        workflow_key="live_timeline",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-003",
        content_id=uuid4(),
        semantic_inputs={"page": 0, "coverage_hash": "first"},
        config_signature="sig",
        external_side_effects=True,
    )
    return d, Task(
        id=uuid4(),
        kind=d.kind,
        content_id=d.content_id,
        state="FAILED",
        control_reason="ANALYSIS_FAILED",
        idempotency_key=d.idempotency_key(),
        input_manifest=d.manifest(),
        result_manifest={"failure": {"reason": "MODEL_SEMANTIC", "side_effect_state": "confirmed"}},
    )


def test_one_local_receipt_per_rejected_page() -> None:
    draft, failed = _source()
    assert checkpoints([failed]) == ([], failed)
    d = recheck_draft(draft, failed)
    assert not d.external_side_effects
    assert d.semantic_inputs[SOURCE] == str(failed.id)
    assert d.idempotency_key() != draft.idempotency_key()
    run = str(uuid4())
    ok = Task(
        id=uuid4(),
        state="SUCCESS",
        input_manifest=d.manifest(),
        result_manifest={
            "run_id": run,
            "revalidation": {"response_sha256": "a" * 64, "source": str(failed.id), "run": run},
        },
    )
    assert checkpoints([failed, ok]) == ([ok], None)
    assert failed.state == "FAILED"
    for records in ([ok], [failed, failed], [failed, ok, ok]):
        with pytest.raises(ValueError, match=r"未完成|复核|顺序"):
            checkpoints(records)
    ok.result_manifest["revalidation"]["source"] = str(uuid4())
    with pytest.raises(ValueError, match="原单"):
        checkpoints([failed, ok])
    failed.input_manifest["semantic_inputs"] = {"page": 0, "coverage_hash": "changed"}
    with pytest.raises(ValueError, match="原任务"):
        recheck_draft(draft, failed)


@pytest.mark.parametrize("reason", ["MODEL_LIMIT", "MODEL_SCHEMA", "UNKNOWN_EXTERNAL", "not_sent"])
def test_unsupported_failures_stay_blocked(reason: str) -> None:
    draft, failed = _source()
    failed.result_manifest["failure"]["reason"] = reason
    with pytest.raises(ValueError, match="未完成"):
        checkpoints([failed])
    with pytest.raises(ValueError, match="原任务"):
        recheck_draft(draft, failed)


def test_recovery_needs_original_hash_matching_repair_and_both_reported_bills() -> None:
    run = AgentRun(id=uuid4())
    raw = "沪深300月线"
    digest = sha256(raw.encode()).hexdigest()
    messages = [dict(role=role, content="本次任务") for role in ("system", "system", "user")]

    def pair(i: int) -> tuple[UsageReservation, UsageLedger]:
        current = (
            messages
            if i == 1
            else [
                *messages,
                dict(role="assistant", content=raw),
                dict(role="system", content="校验错误"),
            ]
        )
        record: dict[str, Any] = {"messages": current, "messages_hash": canonical_sha256(current)}
        r = UsageReservation(
            id=uuid4(),
            agent_run_id=run.id,
            request_key=f"{run.id}:chat:{i}",
            state="settled",
            prompt_snapshot=record,
        )
        ldg = UsageLedger(
            reservation_id=r.id,
            quality="reported",
            budget_currency="CNY",
            budget_amount=Decimal(".02"),
            usage={
                "real_supplier_spend": True,
                "simulated": False,
                "model_version": "deepseek-flash",
                "finish_reason": "stop",
                "response_bytes": len(raw.encode()),
                "response_sha256": digest,
            },
        )
        return r, ldg

    one, two = pair(1), pair(2)
    assert original_answer(run, [one, two]) == (raw, digest)
    with pytest.raises(ValueError, match="唯一"):
        original_answer(run, [one])
    with pytest.raises(ValueError, match="费用未确认"):
        original_answer(run, [one, (two[0], None)])
    two[0].state = "unknown"
    with pytest.raises(ValueError, match="费用未确认"):
        original_answer(run, [one, two])
    two[0].state = "settled"
    one[1].quality = "reconciled"
    with pytest.raises(ValueError, match="费用未确认"):
        original_answer(run, [one, two])
    one[1].quality = "reported"
    one[1].usage["response_sha256"] = "e" * 64
    with pytest.raises(ValueError, match="原答截断"):
        original_answer(run, [one, two])
