"""校对输入约束与离线重放。"""

from pathlib import Path
from uuid import uuid4

import pytest

from finintel.ai.errors import SemanticValidationError
from finintel.ai.resources import AIResources
from finintel.ai.tools import ToolRegistry
from finintel.ai.validation import OutputValidator, SemanticContext
from finintel.db.models import DocumentVersion, TranscriptSegment
from finintel.transcription.correction import Correction, _request, correction_draft


def test_correction_identity_and_numeric_protection() -> None:
    content = uuid4()
    raw = DocumentVersion(id=uuid4(), body="涨幅3%")
    line = TranscriptSegment(id=uuid4(), part_no=1, start_ms=0, end_ms=1200)
    spec = Correction(
        segment_id=line.id,
        raw_version_id=raw.id,
        anchor_id=uuid4(),
        task_code="PT-001",
        output={
            "segments": [
                {
                    "segment_ref": str(line.id),
                    "corrected_text": "涨幅8%",
                    "uncertain_terms": [],
                    "edits": [
                        {
                            "start": 2,
                            "end": 3,
                            "original": "3",
                            "replacement": "8",
                            "reason": "测试",
                            "kind": "asr",
                        }
                    ],
                }
            ]
        },
    )
    request = _request(spec, line, raw, None)
    resources = AIResources(Path(__file__).resolve().parents[2])
    validator = OutputValidator(resources, ToolRegistry(resources))
    with pytest.raises(SemanticValidationError, match="unsupported_numeric_correction"):
        validator.semantic(
            spec.task_code,
            spec.output,
            SemanticContext(request.envelope, None, request.approvals),
            schema_path=resources.manifest.template(spec.task_code).output_schema,
        )
    first = correction_draft(content, spec)
    assert first.idempotency_key() == correction_draft(content, spec).idempotency_key()
    for changes in ({"base_version_id": uuid4()}, {"task_code": "PT-002"}, {"anchor_id": uuid4()}):
        assert (
            first.idempotency_key()
            != correction_draft(content, spec.model_copy(update=changes)).idempotency_key()
        )


def test_financial_correction_includes_raw_and_baseline() -> None:
    raw = DocumentVersion(id=uuid4(), body="原稿")
    base = DocumentVersion(id=uuid4(), body="上版")
    line = TranscriptSegment(id=uuid4(), part_no=1, start_ms=40, end_ms=1230)
    spec = Correction(
        segment_id=line.id,
        raw_version_id=raw.id,
        anchor_id=uuid4(),
        task_code="PT-002",
        base_version_id=base.id,
        output={},
    )
    request = _request(spec, line, raw, base)
    segment = request.envelope.payload["segments"][0]
    assert request.envelope.payload["segment_refs"] == [str(line.id)]
    assert segment["raw_text"] == "原稿"
    assert segment["previous_correction"] == "上版"
    assert request.envelope.anchors[0].text == "原稿"
    assert request.input_version_ids == (raw.id, base.id)
    assert not request.approvals.user_authorized_tools
