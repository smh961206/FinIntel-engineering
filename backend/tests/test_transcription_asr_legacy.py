"""旧 ASR 响应的只读重放兼容性。保留当时冻结的数据结构和账本摘要。"""

import asyncio
from copy import deepcopy
from datetime import UTC, datetime
from unittest.mock import MagicMock, Mock
from uuid import uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.resources import canonical_sha256
from finintel.db.models import AgentRun, Task, TaskAttempt, UsageLedger, UsageReservation
from finintel.transcription.checkpoint import DIGEST, KEY, receipt
from finintel.transcription.lost import recover_asr_effect
from finintel.transcription.persistence import _merge_empty_recovery
from test_live_empty_asr_diagnostics import _empty


def _legacy(
    *, gain: bool, fake: bool = False
) -> tuple[MagicMock, Task, TaskAttempt, AgentRun, UsageLedger]:
    provider = "fake" if fake else "deepseek"
    spec = {"signature": f"pcm16-v1:{provider}:legacy", "audio": {"sample_count": 16000}}
    task = Task(
        id=uuid4(),
        dispatch_generation=1,
        input_manifest={"semantic_inputs": spec, "runtime_handler": "live_asr"},
    )
    old = TaskAttempt(id=uuid4(), task_id=task.id, fence=1, dispatch_generation=1, state="RUNNING")
    run = AgentRun(
        id=uuid4(),
        task_attempt_id=old.id,
        agent_kind="asr",
        state="RUNNING",
        input_manifest=spec,
        model_snapshot={"signature": spec["signature"], "simulated": fake},
    )
    first = _empty(256)
    response = _merge_empty_recovery(first, _empty(256, gain=True)) if gain else first
    payload = response.model_dump(mode="json")
    payload["simulated"] = fake
    # 23165263 的单次识别没有音量、补调明细。c1e64662 之前没有两项聊天缓存计数。
    if not gain:
        payload.pop("audio_quality")
        payload.pop("attempts")
    for row in (payload, *payload.get("attempts", [])):
        row["usage"].pop("cache_hit_input_tokens")
        row["usage"].pop("cache_miss_input_tokens")
    data = {
        "response": payload,
        "run_id": str(run.id),
        "task_id": str(task.id),
        "attempt_id": str(old.id),
        "fence": old.fence,
        "generation": old.dispatch_generation,
        "input_hash": canonical_sha256(task.input_manifest),
    }
    task.result_manifest = {KEY: data}
    reservation = UsageReservation(id=uuid4(), agent_run_id=run.id, state="settled")
    ledger = UsageLedger(
        id=uuid4(),
        reservation_id=reservation.id,
        provider=provider,
        provider_request_id=response.provider_request_id,
        native_amount=response.actual_cost,
        native_currency=response.cost_currency,
        quality="reported",
        usage={
            **payload["usage"],
            DIGEST: canonical_sha256(data),
            "simulated": fake,
            "real_supplier_spend": not fake,
        },
    )
    db = MagicMock(spec=AsyncSession)
    db.execute.return_value = Mock()
    db.execute.return_value.all.return_value = [(old, run, reservation, ledger)]
    return db, task, old, run, ledger


@pytest.mark.parametrize(("gain", "fake"), [(False, True), (False, False), (True, False)])
def test_legacy_paid_result_survives_two_lost_leases_without_approval(
    gain: bool, fake: bool
) -> None:
    db, task, old, run, ledger = _legacy(gain=gain, fake=fake)
    frozen = deepcopy((task.result_manifest, ledger.usage))
    assert asyncio.run(recover_asr_effect(db, task, old)) == "confirmed"
    assert run.state == "VALIDATED"
    old.state = "LOST"
    task.dispatch_generation = 2
    second = TaskAttempt(
        id=uuid4(), task_id=task.id, dispatch_generation=2, fence=2, state="RUNNING"
    )
    assert asyncio.run(recover_asr_effect(db, task, second)) == "confirmed"
    second.state = "LOST"
    task.dispatch_generation = 3
    current = TaskAttempt(
        id=uuid4(), task_id=task.id, dispatch_generation=3, fence=3, state="RUNNING"
    )
    saved = asyncio.run(receipt(db, task, current))
    assert saved is not None
    assert saved[1:] == (run.id, ledger.id)
    assert saved[0].usage.requests == (2 if gain else 1)
    assert (task.result_manifest, ledger.usage) == frozen
    db.scalar.assert_not_awaited()


@pytest.mark.parametrize(
    "damage", ["foreign_task", "foreign_ledger", "missing_spend", "missing_count"]
)
def test_legacy_replay_cannot_ignore_missing_ownership_or_fee_fields(damage: str) -> None:
    db, task, old, run, ledger = _legacy(gain=False)
    if damage == "foreign_task":
        old.task_id = uuid4()
    elif damage == "foreign_ledger":
        ledger.reservation_id = uuid4()
    elif damage == "missing_spend":
        ledger.usage.pop("real_supplier_spend")
    else:
        ledger.usage.pop("requests")
    assert asyncio.run(recover_asr_effect(db, task, old)) == "unknown"
    assert run.state == "RUNNING"
    assert run.finished_at is None


@pytest.mark.parametrize("later", ["submitted", "unknown", "reported"])
def test_previous_approval_is_no_substitute_for_a_later_receipt(later: str) -> None:
    db, task, old, run, ledger = _legacy(gain=False)
    earlier = TaskAttempt(id=uuid4(), task_id=task.id, state="LOST", fence=1, dispatch_generation=1)
    earlier_run = AgentRun(
        id=uuid4(),
        task_attempt_id=earlier.id,
        agent_kind="asr",
        input_manifest=run.input_manifest,
        model_snapshot=run.model_snapshot,
        state="UNKNOWN_EXTERNAL",
    )
    reserved = UsageReservation(id=uuid4(), agent_run_id=earlier_run.id, state="settled")
    reconciled = UsageLedger(
        id=uuid4(),
        reservation_id=reserved.id,
        quality="reconciled",
        provider="deepseek",
        usage={"real_supplier_spend": True, "simulated": False},
    )
    old.fence = old.dispatch_generation = task.dispatch_generation = 2
    _, _, pending, _ = db.execute.return_value.all.return_value[0]
    data = task.result_manifest[KEY]
    data.update(fence=2, generation=2)
    ledger.usage[DIGEST] = canonical_sha256(data)
    if later != "reported":
        pending.state = later
        task.result_manifest = {}
    db.execute.return_value.all.return_value = [
        (earlier, earlier_run, reserved, reconciled),
        (old, run, pending, ledger if later == "reported" else None),
    ]
    db.scalar.return_value = True
    if later == "reported":
        assert asyncio.run(recover_asr_effect(db, task, old)) == "confirmed"
    old.state = "LOST"
    task.dispatch_generation = 3
    retry = TaskAttempt(
        id=uuid4(), task_id=task.id, dispatch_generation=3, fence=3, state="RUNNING"
    )
    if later == "reported":
        saved = asyncio.run(receipt(db, task, retry))
        assert saved is not None
        assert saved[1:] == (run.id, ledger.id)
    else:
        with pytest.raises(ValueError, match="未决预留"):
            asyncio.run(receipt(db, task, retry))
    db.scalar.assert_not_awaited()


@pytest.mark.parametrize("state", ["FAILED", "UNKNOWN_EXTERNAL"])
@pytest.mark.parametrize(
    "case",
    [
        "settled",
        "historical",
        "cancelled",
        "lost",
        "unknown",
        "other_key",
        "other_call",
        "unconfirmed",
        "tampered",
    ],
)
def test_settlement_committed_before_cancellation_is_recoverable_only_for_current_attempt(
    state: str, case: str
) -> None:
    db, task, old, run, ledger = _legacy(gain=True)
    task.state = "FAILED" if case == "historical" else "RUNNING"
    task.control = "cancel_requested" if case == "cancelled" else "none"
    task.result_manifest["side_effect_state"] = "unknown" if case == "unconfirmed" else "submitted"
    if case == "lost":
        old.state = "LOST"
    run.state = state
    finished = run.finished_at = datetime.now(UTC)
    _, _, reservation, _ = db.execute.return_value.all.return_value[0]
    reservation.request_key = f"asr:{uuid4() if case == 'other_call' else old.id}:frozen"
    ledger.entry_key = reservation.request_key + (
        ":reconcile" if case == "other_key" else ":settle"
    )
    if case == "unknown":
        reservation.state = "unknown"
    if case == "tampered":
        task.result_manifest[KEY]["response"]["text"] = "与结算摘要不符"
    immutable = deepcopy((task.result_manifest, ledger.usage, ledger.native_amount))
    effect = asyncio.run(recover_asr_effect(db, task, old))
    if case == "settled":
        assert effect == "confirmed"
        assert run.state == "VALIDATED"
        old.state = "LOST"
        task.dispatch_generation = 2
        current = TaskAttempt(
            id=uuid4(), task_id=task.id, dispatch_generation=2, fence=2, state="RUNNING"
        )
        saved = asyncio.run(receipt(db, task, current))
        assert saved is not None
        assert saved[1:] == (run.id, ledger.id)
    else:
        assert effect == "unknown"
        assert run.state == state
    assert run.finished_at == finished
    assert (task.result_manifest, ledger.usage, ledger.native_amount) == immutable
    db.scalar.assert_not_awaited()
