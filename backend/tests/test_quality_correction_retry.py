"""单个校对末态的已核账一次性接续。"""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel import quality_correction_retry as once
from finintel.db.models import Task
from finintel.quality_batch import BATCH_ID, CONTENT_BY_SESSION, KINDS
from finintel.runtime.service import TaskDraft


def source_task() -> tuple[Task, TaskDraft]:
    batch = {"batch_id": BATCH_ID}
    draft = TaskDraft(
        kind=KINDS["PT-025"],
        queue="realtime_analysis",
        workflow_key="live_segment",
        workflow_version="0.5",
        scope_key=once.SEGMENT,
        node_id="correct",
        config_signature="frozen",
        content_id=CONTENT_BY_SESSION[once.SESSION],
        input_manifest={"quality_batch": batch},
        semantic_inputs={
            "segment_id": once.SEGMENT,
            "session_id": str(once.SESSION),
            "quality_batch": batch,
            "raw_version_id": "7f1dbf22-56c3-4875-b115-9834500b5914",
            "base_version_id": "58b898aa-e2c4-427f-ab66-d021b6b6026b",
        },
        external_side_effects=True,
    )
    task = Task(
        id=once.SOURCE,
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


def test_fixed_identity_and_initial_input_only() -> None:
    source, draft = source_task()
    retry = once.replacement(source, draft)
    assert retry.task_id == once.TARGET
    assert retry.input_manifest[once.KEY] == once.PROOF
    assert once.PROOF["max_calls"] == 1
    assert retry.semantic_inputs == draft.semantic_inputs
    assert retry.idempotency_key() != source.idempotency_key
    assert once.replacement(source, draft) == retry
    for bad in (
        retry,
        replace(draft, scope_key=str(uuid4())),
        replace(draft, config_signature="changed"),
        replace(draft, external_side_effects=False),
    ):
        with pytest.raises(ValueError, match="不一致"):
            once.replacement(source, bad)
    source.id = uuid4()
    with pytest.raises(ValueError, match="不属于"):
        once.replacement(source, draft)


def test_unknown_or_unreviewed_cannot_generate(monkeypatch: pytest.MonkeyPatch) -> None:
    source, draft = source_task()
    rows = MagicMock()
    db = MagicMock()
    db.execute = AsyncMock(return_value=rows)
    db.get = AsyncMock(side_effect=lambda _, key: source if key == once.SOURCE else None)
    db.scalar = AsyncMock(return_value=uuid4())
    monkeypatch.setattr(once, "check_quality_batch", AsyncMock())
    usage = {"manual_reconciliation": True, "real_supplier_spend": True, "simulated": False}
    proof = (
        "UNKNOWN_EXTERNAL",
        "PT-025",
        once.RESERVATION,
        "settled",
        once.AMOUNT,
        once.LEDGER,
        "reconciled",
        once.AMOUNT,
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
            asyncio.run(once.checked_source(db))
    rows.all.return_value = [proof]
    db.scalar.return_value = None
    with pytest.raises(ValueError, match="核账审计"):
        asyncio.run(once.checked_source(db))
    db.scalar.return_value = uuid4()
    retry = once.replacement(source, draft)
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
    db.get.side_effect = lambda _, key: source if key == once.SOURCE else task
    with pytest.raises(ValueError, match="已使用"):
        asyncio.run(once.record_approval(db, retry))
