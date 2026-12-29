"""限定五场短引用、一次补生成和具名原文摘录。"""

import asyncio
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch
from uuid import UUID, uuid4

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from finintel.ai.models import AgentLimits, AgentRequest, RunMode
from finintel.db.models import Task
from finintel.quality_batch import CONTENT_BY_SESSION, bind_quality_batch
from finintel.timeline import quality_refs as qr
from finintel.timeline.quality_windows import checkpoints
from finintel.timeline.transcript_final import NO_TOOLS
from test_live_evidence import check, delta, envelope
from test_quality_recheck import _source
from test_quality_upstream import binding


def request(ids: tuple[UUID, ...]) -> AgentRequest:
    e = envelope("PT-003", ["提到沪深300。" for _ in ids])
    anchors = tuple(
        a.model_copy(update={"ref": str(k)}) for a, k in zip(e.anchors, ids, strict=True)
    )
    segments = [
        {**s, "anchor_refs": [str(k)]} for s, k in zip(e.payload["new_segments"], ids, strict=True)
    ]
    return AgentRequest(
        task_code="PT-003",
        model_role="live_analysis",
        mode=RunMode.PIPELINE,
        envelope=e.model_copy(
            update={"anchors": anchors, "payload": {**e.payload, "new_segments": segments}}
        ),
        approvals=NO_TOOLS,
        limits=AgentLimits(max_rounds=2),
    )


@pytest.mark.parametrize("style", [qr.SHORT, qr.ALTERNATE])
def test_window_refs_must_be_exactly_ordered(style: str) -> None:
    ids = tuple(uuid4() for _ in range(50))
    labels = qr.labels(style, 50)
    req = request(ids)
    current = qr.short_envelope(req.envelope, ids, style)
    assert [a.ref for a in current.anchors] == labels
    assert [x["anchor_refs"] for x in current.payload["new_segments"]] == [[k] for k in labels]
    answer = delta("提到沪深300。", refs=labels)
    check(current, answer)
    assert qr.restore_refs(answer, ids, style)["operations"][0]["entry"]["anchor_refs"] == list(
        map(str, ids)
    )
    assert req.envelope.anchors[0].ref == str(ids[0])
    with pytest.raises(ValueError, match="原始时间轴引用"):
        qr.short_envelope(req.envelope, ids[::-1], style)
    for bad in (labels[:42], labels[::-1], [*labels[:-1], "x1"], [labels[0]] * 50):
        with pytest.raises(ValueError, match="短引用"):
            qr.restore_refs(delta("提到沪深300。", refs=bad), ids, style)


def test_one_replacement_then_only_labeled_raw_source() -> None:
    draft, source = _source()
    scope = binding()
    base = bind_quality_batch(
        replace(draft, content_id=CONTENT_BY_SESSION[UUID(scope["session_id"])]), scope
    )
    ids = (uuid4(), uuid4())
    req = request(ids)
    db = AsyncMock(spec=AsyncSession)
    first = asyncio.run(qr.next_window(db, base, ids, None))
    assert qr.compact_request(req, ids, first).limits.max_rounds == 2
    source.content_id = base.content_id
    source.input_manifest = first.manifest()
    source.idempotency_key = first.idempotency_key()
    failed_run = uuid4()
    with patch.object(qr, "settled_failure", return_value=failed_run):
        second = asyncio.run(qr.next_window(db, base, ids, source))
        assert second.idempotency_key() != first.idempotency_key()
        assert qr.compact_request(req, ids, second).limits.max_rounds == 1
        assert second.external_side_effects
        with pytest.raises(ValueError, match="基线"):
            asyncio.run(qr.next_window(db, base, ids[::-1], source))
        failed = Task(
            id=uuid4(),
            content_id=base.content_id,
            kind=base.kind,
            input_manifest=second.manifest(),
            idempotency_key=second.idempotency_key(),
            state="FAILED",
            control_reason=source.control_reason,
            result_manifest=source.result_manifest,
        )
        assert checkpoints([source, failed]) == ([], failed)
        fallback = asyncio.run(qr.next_window(db, base, ids, failed))
    assert not fallback.external_side_effects
    assert qr.EXCERPT in fallback.semantic_inputs
    entry = qr.window_excerpt(req, ids)["operations"][0]["entry"]
    assert entry["heading"] == "逐字稿摘录"
    assert entry["summary"] == "\n".join(a.text for a in req.envelope.anchors)
    assert entry["anchor_refs"] == list(map(str, ids))
    checkpoint = Task(
        id=uuid4(),
        input_manifest=fallback.manifest(),
        state="SUCCESS",
        result_manifest={
            "run_id": str(failed_run),
            "timeline_warning": "QUALITY_WINDOW_EXCERPT",
            "entry": entry,
        },
    )
    assert checkpoints([source, failed, checkpoint]) == ([checkpoint], None)
    with pytest.raises(ValueError, match="原单"):
        checkpoints([source, checkpoint])
    with pytest.raises(ValueError, match="原单"):
        checkpoints([source, failed, failed])


def test_unsettled_source_cannot_be_replaced() -> None:
    db = AsyncMock(spec=AsyncSession)
    _, source = _source()
    result = Mock()
    r = Mock(
        id=uuid4(),
        state="FAILED",
        agent_kind="PT-003",
        model_snapshot={"provider": "deepseek", "model_id": "deepseek-flash"},
        input_manifest={"prompt_version_ids": []},
    )
    source.input_manifest["quality_batch"] = {"prompt_ids": []}
    result.all.return_value = [(r, Mock(state="unknown"), None)]
    db.execute.return_value = result
    with pytest.raises(ValueError, match="已结账"):
        asyncio.run(qr.settled_failure(db, source))


def test_last_unanswered_only_after_manual_accounting_goes_straight_to_excerpt() -> None:
    from decimal import Decimal

    from finintel.quality_batch import BATCH_ID, LAST_SESSION

    d, failed = _source()
    sid = str(LAST_SESSION)
    scope = {**binding(), "session_id": sid, "batch_id": BATCH_ID}
    base = bind_quality_batch(
        replace(
            d,
            content_id=CONTENT_BY_SESSION[LAST_SESSION],
            semantic_inputs={"session_id": sid, "page": 17, "pages": 38, "code": "PT-003"},
        ),
        scope,
    )
    ids = (uuid4(), uuid4())
    db = AsyncMock(spec=AsyncSession)
    first = asyncio.run(qr.next_window(db, base, ids, None))
    failed.id = UUID("5ae29b3b-8aec-4ac0-a18c-e243715fbf5e")
    failed.input_manifest = first.manifest()
    failed.content_id = base.content_id
    failed.idempotency_key = first.idempotency_key()
    failed.result_manifest = {
        "failure": {"side_effect_state": "unknown", "reason": "CORRECTION_HTTP_UNKNOWN"}
    }
    assert qr.rejected(failed)
    r = Mock(
        id=uuid4(),
        state="UNKNOWN_EXTERNAL",
        agent_kind="PT-003",
        model_snapshot={"provider": "deepseek", "model_id": "deepseek-flash"},
        input_manifest={"prompt_version_ids": scope["prompt_ids"]},
    )
    usage = {"real_supplier_spend": True, "simulated": False}
    cost = Decimal("0.10745200")
    res = Mock(id=uuid4(), state="settled", request_key=f"{r.id}:chat:2", estimated_amount=cost)
    bill = Mock(
        id=uuid4(),
        quality="reconciled",
        usage={**usage, "manual_reconciliation": True},
        budget_currency="CNY",
        budget_amount=cost,
    )
    db.execute.return_value = Mock()
    db.execute.return_value.all.return_value = [
        (
            r,
            Mock(state="settled", request_key=f"{r.id}:chat:1"),
            Mock(
                quality="reported",
                budget_currency="CNY",
                budget_amount=Decimal("0.00833992"),
                usage=usage,
            ),
        ),
        (r, res, bill),
    ]
    db.scalar.return_value = None
    with pytest.raises(ValueError, match="核账审计"):
        asyncio.run(qr.next_window(db, base, ids, failed))
    db.scalar.return_value = uuid4()
    local = asyncio.run(qr.next_window(db, base, ids, failed))
    assert not local.external_side_effects
    assert local.semantic_inputs[qr.EXCERPT] == str(failed.id)
    assert qr.REPLACEMENT not in local.semantic_inputs
    assert qr.paired(
        failed,
        Task(
            input_manifest=local.manifest(),
            result_manifest={"run_id": str(r.id), "timeline_warning": "QUALITY_WINDOW_EXCERPT"},
        ),
    )
    bill.budget_amount = Decimal("0.01")
    with pytest.raises(ValueError, match="核账审计"):
        asyncio.run(qr.next_window(db, base, ids, failed))
    failed.id = uuid4()
    assert not qr.rejected(failed)
