"""离线核对评测交付与候选资格，不启动数据库或供应商。"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai import prompt_review as review
from finintel.ai.errors import PromptVariableError
from finintel.ai.models import (
    AgentOutcomeKind,
    AgentRunOutcome,
    AgentTrace,
    PromptEnvelope,
    ProviderUsage,
    RunMode,
)
from finintel.runtime.models import TaskReviewDetail
from finintel.runtime.states import TaskState
from finintel.runtime.worker import WorkerExecutionError

GOOD: dict[str, object] = {"segment_ref": "a", "proposals": []}
BAD: dict[str, object] = {"segment_ref": "b", "proposals": []}


def setup_review(
    monkeypatch: pytest.MonkeyPatch, *, provider: bool = False
) -> tuple[review.PromptReviewHandler, MagicMock, MagicMock, MagicMock]:
    service = MagicMock()
    service.run = AsyncMock()
    service.providers.registration_for_role.return_value.model_id = "fixture"
    db = service.database.session.return_value.__aenter__.return_value
    db.scalar = AsyncMock(return_value=None)
    db.execute = AsyncMock()
    snapshot = MagicMock()
    snapshot.template.code = "PT-025"
    monkeypatch.setattr(review, "frozen_snapshots", AsyncMock(return_value=(snapshot, snapshot)))
    handler = review.PromptReviewHandler(service, Path("unused"))
    envelope = PromptEnvelope(
        task_code="PT-025",
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        payload={"segments": [{"segment_ref": "a", "raw_text": "原稿"}]},
    )
    request = MagicMock(task_code="PT-025", envelope=envelope, input_version_ids=(uuid4(),))
    monkeypatch.setattr(handler, "provider_request", AsyncMock(return_value=request))
    versions = (uuid4(), uuid4(), uuid4())
    candidate = uuid4()
    inputs = {
        "template_id": uuid4(),
        "baseline_ids": versions,
        "candidate_ids": (*versions[:2], candidate),
        "baseline_hashes": ("g", "f", "base"),
        "candidate_hashes": ("g", "f", "draft"),
        "request": {
            "task_code": "PT-025",
            "baseline_version_id": versions[2],
            "candidate_version_id": candidate,
            **(
                {"mode": "provider", "source_run_id": uuid4(), "max_cost_cny": "0.1"}
                if provider
                else {
                    "mode": "replay",
                    "sample_version_ids": (uuid4(),),
                    "envelope": envelope,
                    "model_label": "fixture",
                    "baseline_output": GOOD,
                    "candidate_output": GOOD,
                }
            ),
        },
    }
    context = MagicMock(
        task_kind=review.REAL_KINDS["PT-025"] if provider else review.REVIEW_KIND,
        manifest={"semantic_inputs": inputs},
    )
    context.claim.task_id = uuid4()
    context.claim.attempt_id = uuid4()
    return handler, context, service, db


@pytest.mark.parametrize("failed", ["baseline", "candidate", "neither", "no_sample"])
def test_replay_delivery_is_separate_from_review_eligibility(
    monkeypatch: pytest.MonkeyPatch, failed: str
) -> None:
    handler, context, service, _ = setup_review(monkeypatch)
    body = context.manifest["semantic_inputs"]["request"]
    if failed == "no_sample":
        body["sample_version_ids"] = ()
    elif failed != "neither":
        body[f"{failed}_output"] = BAD
    outcome = asyncio.run(handler.execute(context))
    assert outcome.state == TaskState.SUCCESS
    report = TaskReviewDetail.model_validate(outcome.result_manifest["prompt_review"])
    assert report.safe_to_review == (failed == "neither")
    assert report.baseline.valid == (failed != "baseline")
    assert report.candidate.valid == (failed != "candidate")
    if failed in ("baseline", "candidate"):
        assert getattr(report, failed).reason == "候选校对返回了样本外分片"
    service.run.assert_not_awaited()


def test_replay_compile_failure_cannot_deliver_a_report(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, context, service, _ = setup_review(monkeypatch)
    service.compiler.compile.side_effect = PromptVariableError("样本参数缺失")
    with pytest.raises(WorkerExecutionError, match="样本参数缺失") as failure:
        asyncio.run(handler.execute(context))
    assert failure.value.code == "PROMPT_REVIEW_COMPILE_FAILED"
    assert not failure.value.retryable
    service.run.assert_not_awaited()


def test_missing_replay_output_is_not_delivery(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, context, _, _ = setup_review(monkeypatch)
    context.manifest["semantic_inputs"]["request"]["candidate_output"] = {}
    with pytest.raises(WorkerExecutionError, match="输出") as failure:
        asyncio.run(handler.execute(context))
    assert not failure.value.retryable
    assert failure.value.side_effect_state == "none"


def provider_result(
    kind: AgentOutcomeKind = AgentOutcomeKind.VALIDATED,
    *,
    output: dict[str, object] | None = None,
    reason: str | None = None,
    unknown: bool = False,
    simulated: bool = False,
    sent: bool = True,
) -> AgentRunOutcome:
    return AgentRunOutcome(
        kind=kind,
        output=output,
        reason=reason,
        limitations=(reason,) if reason and kind == AgentOutcomeKind.PARTIAL else (),
        trace=AgentTrace(
            agent_run_id=uuid4(),
            rounds=1,
            tool_calls=0,
            token_usage=ProviderUsage(),
            prompt_version_ids=(),
            reservation_ids=(uuid4(),) if sent else (),
            tool_call_ids=(),
            repair_attempts=0,
            simulated_cost=simulated,
            cost_unknown=unknown,
        ),
    )


def receipts(result: AgentRunOutcome) -> list[tuple[object, Decimal]]:
    return [(key, Decimal("0.0006")) for key in result.trace.reservation_ids]


@pytest.mark.parametrize("conclusion", ["pass", "invalid", "refuse"])
def test_confirmed_provider_conclusion(monkeypatch: pytest.MonkeyPatch, conclusion: str) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    old = provider_result(output=GOOD)
    new = (
        provider_result(AgentOutcomeKind.PARTIAL, reason="样本不足，拒绝回答")
        if conclusion == "refuse"
        else provider_result(output=GOOD if conclusion == "pass" else BAD)
    )
    service.run.side_effect = [old, new]
    db.execute.side_effect = [receipts(old), receipts(new)]
    outcome = asyncio.run(handler.execute(context))
    assert outcome.state == TaskState.SUCCESS
    report = TaskReviewDetail.model_validate(outcome.result_manifest["prompt_review"])
    assert report.safe_to_review == (conclusion == "pass")
    assert report.baseline.valid
    assert report.candidate.valid == (conclusion == "pass")
    assert report.candidate.agent_run_id == new.trace.agent_run_id
    assert report.candidate.cost_cny == "0.0006"
    if conclusion == "refuse":
        assert report.candidate.reason == "样本不足，拒绝回答"
        assert report.candidate.output is None
    elif conclusion == "invalid":
        assert report.candidate.reason == "候选校对返回了样本外分片"


@pytest.mark.parametrize(
    ("result", "candidate", "effect"),
    [
        (
            provider_result(AgentOutcomeKind.FAILURE, reason="费用超过上限", sent=False),
            False,
            "not_sent",
        ),
        (provider_result(AgentOutcomeKind.RETRYABLE_FAILURE, sent=False), True, "confirmed"),
        (provider_result(AgentOutcomeKind.FAILURE, output=BAD), True, "confirmed"),
        (provider_result(AgentOutcomeKind.UNKNOWN_EXTERNAL), True, "unknown"),
        (provider_result(output=GOOD, unknown=True), False, "unknown"),
        (provider_result(output=GOOD, simulated=True), True, "confirmed"),
        (provider_result(AgentOutcomeKind.PARTIAL, reason="拒绝回答"), False, "confirmed"),
        (provider_result(AgentOutcomeKind.PARTIAL, reason=" "), True, "confirmed"),
        (provider_result(), True, "confirmed"),
    ],
)
def test_incomplete_calls_never_retry(
    monkeypatch: pytest.MonkeyPatch, result: AgentRunOutcome, candidate: bool, effect: str
) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    old = provider_result(output=GOOD)
    service.run.side_effect = [old, result] if candidate else [result]
    db.execute.side_effect = [receipts(old), receipts(result)] if candidate else [receipts(result)]
    with pytest.raises(WorkerExecutionError) as failure:
        asyncio.run(handler.execute(context))
    assert failure.value.side_effect_state == effect
    assert not failure.value.retryable
    assert service.run.await_count == (2 if candidate else 1)


@pytest.mark.parametrize("proof", ["missing", "foreign", "duplicate", "prior"])
def test_missing_or_prior_usage_blocks_new_calls(
    monkeypatch: pytest.MonkeyPatch, proof: str
) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    old = provider_result(output=GOOD)
    service.run.return_value = old
    if proof == "prior":
        db.scalar.return_value = uuid4()
    db.execute.return_value = {
        "missing": [],
        "foreign": [(uuid4(), Decimal("0.0006"))],
        "duplicate": receipts(old) * 2,
    }.get(proof)
    with pytest.raises(WorkerExecutionError, match="对账") as failure:
        asyncio.run(handler.execute(context))
    assert not failure.value.retryable
    assert failure.value.side_effect_state == "unknown"
    assert service.run.await_count == (0 if proof == "prior" else 1)


def test_same_provider_run_cannot_prove_both_sides(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    repeated = provider_result(output=GOOD)
    service.run.return_value = repeated
    db.execute.return_value = receipts(repeated)
    with pytest.raises(WorkerExecutionError, match="同一运行") as failure:
        asyncio.run(handler.execute(context))
    assert not failure.value.retryable
    assert service.run.await_count == 2


@pytest.mark.parametrize("proof", ["unsettled", "extra_pending", "duplicate_trace"])
def test_incomplete_receipts_stop_before_candidate(
    monkeypatch: pytest.MonkeyPatch, proof: str
) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    old = provider_result(output=GOOD)
    key = old.trace.reservation_ids[0]
    if proof == "duplicate_trace":
        old = old.model_copy(
            update={"trace": old.trace.model_copy(update={"reservation_ids": (key, key)})}
        )
    service.run.return_value = old
    db.execute.return_value = {
        "unsettled": [(key, None)],
        "extra_pending": [*receipts(old), (uuid4(), None)],
        "duplicate_trace": receipts(old),
    }[proof]
    with pytest.raises(WorkerExecutionError, match="对账") as failure:
        asyncio.run(handler.execute(context))
    assert failure.value.side_effect_state == "unknown"
    assert not failure.value.retryable
    service.run.assert_awaited_once()
