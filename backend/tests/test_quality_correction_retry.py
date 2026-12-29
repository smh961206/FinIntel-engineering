"""指定场次校对末态的已核账一次性接续。"""

import asyncio
from dataclasses import replace
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel import quality_correction_retry as once
from finintel.db.models import Task
from finintel.quality_batch import BATCH_ID, CONTENT_BY_SESSION, KINDS
from finintel.runtime.service import TaskDraft


def source_task(permit: once.Permit = once.FIRST) -> tuple[Task, TaskDraft]:
    key, raw, base = once.FROZEN[permit.source]
    batch = {"batch_id": BATCH_ID}
    draft = TaskDraft(
        kind=KINDS["PT-025"],
        queue="realtime_analysis",
        workflow_key="live_segment",
        workflow_version="0.5",
        scope_key=key,
        node_id="correct",
        config_signature="frozen",
        content_id=CONTENT_BY_SESSION[once.SESSION],
        input_manifest={"quality_batch": batch},
        semantic_inputs={
            "segment_id": key,
            "session_id": str(once.SESSION),
            "quality_batch": batch,
            "raw_version_id": raw,
            "base_version_id": base,
        },
        external_side_effects=True,
    )
    task = Task(
        id=permit.source,
        kind=draft.kind,
        content_id=draft.content_id,
        state="FAILED",
        input_manifest=draft.manifest(),
        idempotency_key=draft.idempotency_key(),
        result_manifest={
            "failure": {
                "code": "CORRECTION_FAILED",
                "reason": "CORRECTION_HTTP_UNKNOWN",
                "side_effect_state": "unknown",
            }
        },
    )
    return task, draft


@pytest.mark.parametrize("permit", [once.FIRST, once.SECOND])
def test_fixed_identity_and_initial_input_only(permit: once.Permit) -> None:
    source, draft = source_task(permit)
    retry = once.replacement(source, permit, draft)
    assert retry.task_id == permit.target
    assert retry.input_manifest[once.KEY] == permit.proof()
    assert permit.proof()["max_calls"] == 1
    assert retry.semantic_inputs == draft.semantic_inputs
    assert retry.idempotency_key() != source.idempotency_key
    assert once.replacement(source, permit, draft) == retry
    for bad in (
        retry,
        replace(draft, scope_key=str(uuid4())),
        replace(draft, config_signature="changed"),
        replace(draft, external_side_effects=False),
    ):
        with pytest.raises(ValueError, match="不一致"):
            once.replacement(source, permit, bad)
    source.id = uuid4()
    with pytest.raises(ValueError, match="不属于"):
        once.replacement(source, permit, draft)


def test_unknown_or_unreviewed_cannot_generate(monkeypatch: pytest.MonkeyPatch) -> None:
    source, draft = source_task()
    rows = MagicMock()
    db = MagicMock()
    db.execute = AsyncMock(return_value=rows)
    db.get = AsyncMock(side_effect=lambda _, key: source if key == once.FIRST.source else None)
    db.scalar = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(once, "check_quality_batch", AsyncMock())
    usage = {"manual_reconciliation": True, "real_supplier_spend": True, "simulated": False}
    proof = (
        "UNKNOWN_EXTERNAL",
        "PT-025",
        once.FIRST.reservation,
        "settled",
        once.FIRST.amount,
        once.FIRST.ledger,
        "reconciled",
        once.FIRST.amount,
        "CNY",
        usage,
    )
    for invalid in (
        [],
        [proof, proof],
        [(*proof[:3], "unknown", *proof[4:])],
        [(*proof[:5], uuid4(), *proof[6:])],
    ):
        rows.all.return_value = invalid
        with pytest.raises(ValueError, match="对账"):
            asyncio.run(once.checked_source(db, source.id))
    rows.all.return_value = [proof]
    db.scalar.return_value = None
    with pytest.raises(ValueError, match="核账审计"):
        asyncio.run(once.checked_source(db, source.id))
    db.scalar.return_value = uuid4()
    retry = once.replacement(source, once.FIRST, draft)
    asyncio.run(once.record_approval(db, retry))
    db.add.assert_called_once()
    audit = db.add.call_args.args[0]
    assert audit.operation == once.OPERATION
    assert audit.object_id == retry.task_id
    task = Task(
        id=retry.task_id,
        kind=retry.kind,
        content_id=retry.content_id,
        input_manifest=retry.manifest(),
    )
    asyncio.run(once.check_replacement(db, task, 1))
    with pytest.raises(ValueError, match="唯一"):
        asyncio.run(once.check_replacement(db, task, 2))
    task.input_manifest["chat_policy"] = {"revision": 41}
    with pytest.raises(ValueError, match="唯一"):
        asyncio.run(once.check_replacement(db, task, 1))
    db.get.side_effect = lambda _, key: source if key == once.FIRST.source else task
    with pytest.raises(ValueError, match="已使用"):
        asyncio.run(once.record_approval(db, retry))


def test_later_corrections_covered_once_and_within_cap() -> None:
    task, _ = source_task(once.SECOND)
    task.id = uuid4()
    additional = once.Permit(task.id, uuid4(), uuid4(), Decimal("0.025"))
    once.check_source(task, additional)
    with pytest.raises(ValueError, match="对账"):
        once.check_source(task, replace(additional, amount=Decimal("0.02500001")))
    task.input_manifest[once.KEY] = once.SECOND.proof()
    with pytest.raises(ValueError, match="不属于"):
        once.check_source(task, additional)
    db = MagicMock()
    db.scalars = AsyncMock(return_value=(uuid4(), uuid4()))
    with pytest.raises(ValueError, match="两笔"):
        asyncio.run(once.checked_source(db, task.id))
    assert once.LATER_LIMIT == 2
    db.get.assert_not_called()


@pytest.mark.parametrize(
    ("permit", "window"),
    [(once.LAYOUT, 53), (once.LAYOUT_101, 107), (once.LAYOUT_203, 209), (once.LAYOUT_237, 243)],
)
def test_layout_permit_is_separate_and_bound_to_verified_window(
    permit: once.Permit, window: int
) -> None:
    key, digest, base = once.LAYOUT_FROZEN[permit.source]
    batch = {"batch_id": BATCH_ID, "session_id": str(once.SESSION), "base_version_id": base}
    task, draft = source_task()
    draft = replace(
        draft,
        kind=KINDS["PT-026"],
        workflow_key="transcript_reading",
        workflow_version="1.0",
        scope_key=key,
        node_id="semantic_boundaries",
        input_manifest={"quality_batch": batch},
        semantic_inputs={
            "digest": digest,
            "part_no": 1,
            "window": window,
            "quality_batch": batch,
            "content_id": str(task.content_id),
        },
    )
    task.id, task.kind = permit.source, draft.kind
    task.input_manifest = draft.manifest()
    task.idempotency_key = draft.idempotency_key()
    task.result_manifest = {
        "failure": {
            "code": "READING_LAYOUT_FAILED",
            "reason": "CHAT_PROTOCOL_ERROR",
            "side_effect_state": "unknown",
        }
    }
    retry = once.replacement(task, permit, draft)
    assert retry.task_id == permit.target
    assert permit.proof()["max_calls"] == 1
    assert retry.input_manifest[once.KEYS["PT-026"]] == permit.proof()
    assert once.KEY not in retry.input_manifest
    assert retry.idempotency_key() != task.idempotency_key
    with pytest.raises(ValueError, match="不一致"):
        once.replacement(task, permit, retry)
    for invalid in (replace(permit, code="PT-025"), replace(permit, ledger=uuid4())):
        with pytest.raises(ValueError, match="不属于"):
            once.check_source(task, invalid)
    spec = task.input_manifest["semantic_inputs"]
    assert isinstance(spec, dict)
    spec["window"] = window + 1
    with pytest.raises(ValueError, match="不属于"):
        once.check_source(task, permit)
    task.id = uuid4()
    later = once.Permit(task.id, uuid4(), uuid4(), Decimal("0.04"), "PT-026")
    once.check_source(task, later)
    with pytest.raises(ValueError, match="对账"):
        once.check_source(task, replace(later, amount=Decimal("0.04000001")))
    task.input_manifest[once.KEYS["PT-026"]] = permit.proof()
    with pytest.raises(ValueError, match="不属于"):
        once.check_source(task, later)
    db = MagicMock()
    db.scalars = AsyncMock(return_value=(uuid4(), uuid4()))
    with pytest.raises(ValueError, match="两笔"):
        asyncio.run(once.checked_source(db, task.id, "PT-026"))
    db.get.assert_not_called()
