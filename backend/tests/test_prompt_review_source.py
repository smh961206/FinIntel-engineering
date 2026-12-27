"""用本地合成的历史样本核验评测输入，禁止触发模型请求。"""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai import prompt_review as review
from finintel.ai.deepseek_correction import DeepSeekCorrectionProvider
from finintel.ai.models import PromptEnvelope, RunMode
from finintel.ai.resources import canonical_sha256
from finintel.config.models import CorrectionPilot, ReadingLayoutPilot
from finintel.transcription.reading_layout_jobs import Window
from finintel.transcription.real_correction import RealCorrection
from test_prompt_review_delivery import setup_review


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
