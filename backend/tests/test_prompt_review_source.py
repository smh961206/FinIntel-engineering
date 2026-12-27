"""用本地合成的历史样本核验评测输入，禁止触发模型请求。"""

import asyncio
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import UUID, uuid4

import pytest

from finintel.ai import prompt_review as review
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.errors import AgentLimitExceeded, PromptVariableError, ProviderNotFound
from finintel.ai.models import AgentRunOutcome, PromptEnvelope, RunMode
from finintel.ai.resources import canonical_sha256
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.runtime.worker import LeaseRevoked, WorkerExecutionError
from finintel.transcription.reading_layout_jobs import Window
from finintel.transcription.real_correction import RealCorrection
from test_prompt_review_delivery import GOOD, provider_result, receipts, setup_review


@pytest.mark.parametrize("code", ["PT-025", "PT-026"])
@pytest.mark.parametrize("change", ["none", "empty", "missing", "replace", "reorder", "hash"])
def test_reconstruct_exact_source(monkeypatch: pytest.MonkeyPatch, code: str, change: str) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    inputs = context.manifest["semantic_inputs"]
    inputs["request"]["task_code"] = code
    inputs["content_id"] = content = uuid4()
    spec = review.ReviewSpec.model_validate(inputs)
    first, second = uuid4(), uuid4()
    live = SimpleNamespace(
        id=uuid4(),
        content_id=content,
        creator_id=uuid4(),
        state="CLOSED",
        ended_at=datetime.now(UTC),
    )
    envelope = PromptEnvelope(
        task_code=code,
        mode=RunMode.PIPELINE,
        as_of=live.ended_at,
        knowledge_cutoff=None,
        payload={"text": "同文不同版本"},
    )
    manifest = {
        "as_of": live.ended_at.isoformat(),
        "envelope_hash": canonical_sha256(envelope.model_dump(mode="json")),
        "input_version_ids": [str(first), str(second)],
    }
    if change == "empty":
        manifest["input_version_ids"] = []
    elif change == "missing":
        del manifest["input_version_ids"]
    elif change == "replace":
        manifest["input_version_ids"] = [str(first), str(uuid4())]
    elif change == "reorder":
        manifest["input_version_ids"] = [str(second), str(first)]
    elif change == "hash":
        manifest["envelope_hash"] = "different"

    provider = MagicMock(spec=DeepSeekCorrectionProvider)
    pilot = CorrectionPilot if code == "PT-025" else ReadingLayoutPilot
    provider.pilot = pilot(session_id=live.id, limit_cny=Decimal("1"), max_calls=2)
    service.providers.registration_for_role.return_value.provider = provider
    if code == "PT-025":
        source = RealCorrection(
            session_id=live.id,
            content_id=content,
            segment_id=uuid4(),
            anchor_id=uuid4(),
            raw_version_id=first,
            neighbor_versions={"next": second},
            seed_hash=canonical_sha256([]),
        )
        line = SimpleNamespace(id=source.segment_id, content_id=content, raw_document_id=uuid4())
        raw = SimpleNamespace(
            id=first, document_id=line.raw_document_id, body="原稿", payload={"simulated": False}
        )
        anchor = SimpleNamespace(id=source.anchor_id, source_version_id=first, quote_text=raw.body)
        db.get = AsyncMock(side_effect=[live, line, raw, anchor])
        monkeypatch.setattr(review, "_session", AsyncMock(return_value=live))
        monkeypatch.setattr(review, "_asr_source", AsyncMock(return_value=uuid4()))
        monkeypatch.setattr(
            review, "_neighbors", AsyncMock(return_value={"next": (second, "后文")})
        )
        monkeypatch.setattr(review, "load_seed", lambda _: ())
        monkeypatch.setattr(review, "_dictionary", AsyncMock(return_value=((), ())))
        monkeypatch.setattr(review, "build_envelope", MagicMock(return_value=envelope))
        semantic = source.model_dump(mode="json")
    else:
        db.get = AsyncMock(return_value=live)
        lines = tuple(SimpleNamespace(version_id=v) for v in (first, first, second))
        monkeypatch.setattr(review, "_authorize", AsyncMock())
        monkeypatch.setattr(review, "read_window", AsyncMock(return_value=lines))
        monkeypatch.setattr(Window, "matches", AsyncMock(return_value=True))
        monkeypatch.setattr(review, "candidates", MagicMock(return_value=()))
        monkeypatch.setattr(review, "build_reading_envelope", MagicMock(return_value=envelope))
        semantic = Window(
            content_id=content,
            part_no=1,
            window=0,
            digest="sample",
            prompt_version_ids=spec.baseline_ids,
        ).model_dump(mode="json")
    run = SimpleNamespace(input_manifest=manifest)
    task = SimpleNamespace(content_id=content, input_manifest={"semantic_inputs": semantic})
    monkeypatch.setattr(review, "source_task", AsyncMock(return_value=(run, task)))
    request = review.PromptReviewHandler.provider_request(handler, spec)
    if change == "none":
        assert asyncio.run(request).input_version_ids == (first, second)
    else:
        with pytest.raises(ValueError, match="精确重建"):
            asyncio.run(request)
    service.run.assert_not_awaited()


@pytest.mark.parametrize("candidate", [False, True])
@pytest.mark.parametrize(
    "change", ["expired", "missing_role", "runtime_revision", "credential_revision", "sample"]
)
def test_recheck_before_each_send(
    monkeypatch: pytest.MonkeyPatch, change: str, candidate: bool
) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    old = provider_result(output=GOOD)
    db.execute.return_value = receipts(old)
    lookup = service.providers.registration_for_role
    sent: list[UUID] = []

    async def run(
        *args: object, authority_check: Callable[[], Awaitable[None]], **kwargs: object
    ) -> AgentRunOutcome:
        if bool(sent) == candidate:
            if change == "missing_role":
                lookup.side_effect = ProviderNotFound("角色已撤销")
            elif change == "expired":
                monkeypatch.setattr(
                    handler, "provider_request", AsyncMock(side_effect=ValueError("授权失效"))
                )
            elif change == "sample":
                monkeypatch.setattr(
                    handler, "provider_request", AsyncMock(return_value=MagicMock())
                )
            else:
                setattr(lookup.return_value, change, 3)
        await authority_check()
        sent.append(old.trace.agent_run_id)
        return old

    service.run.side_effect = run
    with pytest.raises(WorkerExecutionError) as failure:
        asyncio.run(handler.execute(context))
    assert failure.value.code == "PROMPT_REVIEW_SOURCE_UNAVAILABLE"
    assert failure.value.side_effect_state == ("confirmed" if candidate else "not_sent")
    assert not failure.value.retryable
    assert len(sent) == int(candidate)


@pytest.mark.parametrize("failure_at", ["prior", "missing_role", "compile"])
def test_preflight_failures_do_not_mask_prior_usage(
    monkeypatch: pytest.MonkeyPatch, failure_at: str
) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    if failure_at == "prior":
        db.scalar.return_value = uuid4()
        monkeypatch.setattr(
            handler, "provider_request", AsyncMock(side_effect=ValueError("历史授权已撤销"))
        )
    elif failure_at == "missing_role":
        service.providers.registration_for_role.side_effect = ProviderNotFound("未配置")
    else:
        service.compiler.compile.side_effect = PromptVariableError("候选参数错误")
    with pytest.raises(WorkerExecutionError) as failure:
        asyncio.run(handler.execute(context))
    assert not failure.value.retryable
    assert failure.value.side_effect_state == ("unknown" if failure_at == "prior" else "not_sent")
    service.run.assert_not_awaited()


def test_after_send_failure_never_claims_not_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    db.scalar.side_effect = [None, Decimal("0.01")]
    context.runtime.record_side_effect_state = AsyncMock()

    async def run(
        *args: object, before_send: Callable[[], Awaitable[None]], **kwargs: object
    ) -> AgentRunOutcome:
        await before_send()
        raise AgentLimitExceeded("发送后异常")

    service.run.side_effect = run
    with pytest.raises(WorkerExecutionError) as failure:
        asyncio.run(handler.execute(context))
    assert failure.value.side_effect_state == "unknown"
    assert not failure.value.retryable
    service.run.assert_awaited_once()


def test_switch_during_reservation_stops_before_send(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, context, service, db = setup_review(monkeypatch, provider=True)
    db.scalar.side_effect = [None, Decimal("0.01")]
    context.runtime.record_side_effect_state = AsyncMock()

    async def run(
        *args: object,
        authority_check: Callable[[], Awaitable[None]],
        before_send: Callable[[], Awaitable[None]],
        **kwargs: object,
    ) -> AgentRunOutcome:
        await authority_check()
        service.providers.registration_for_role.return_value.runtime_revision = 7
        await before_send()
        pytest.fail("配置已变化，不应发送")

    service.run.side_effect = run
    with pytest.raises(WorkerExecutionError) as failure:
        asyncio.run(handler.execute(context))
    assert not failure.value.retryable
    assert failure.value.side_effect_state == "not_sent"
    service.run.assert_awaited_once()


def test_revoked_lease_is_not_an_input_error(monkeypatch: pytest.MonkeyPatch) -> None:
    handler, context, service, _ = setup_review(monkeypatch, provider=True)
    context.lease.check.side_effect = [None, LeaseRevoked("失租")]

    async def run(
        *args: object, authority_check: Callable[[], Awaitable[None]], **kwargs: object
    ) -> AgentRunOutcome:
        await authority_check()
        pytest.fail("失租后不应发送")

    service.run.side_effect = run
    with pytest.raises(LeaseRevoked):
        asyncio.run(handler.execute(context))
    service.run.assert_awaited_once()
