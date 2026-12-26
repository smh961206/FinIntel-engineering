"""使用正文示例与手写反例验证契约，不代替模型质量评测。"""

from typing import Any
from uuid import uuid4

import pytest
from jsonschema import Draft202012Validator

from finintel.ai.models import AgentDecision, PromptEnvelope
from finintel.ai.prompt_review import validate_domain
from finintel.ai.prompts import PromptCompiler
from finintel.ai.strict_json import parse_strict_json
from finintel.db.models import DocumentVersion, TranscriptSegment
from finintel.transcription.candidates import Term, apply_proposals
from finintel.transcription.reading_layout import BoundarySelection, candidates, compile_selection
from finintel.transcription.reading_layout_jobs import Window, build_reading_envelope
from finintel.transcription.real_correction import RealCorrection, build_envelope
from test_ai_prompts import ROOT, resources, snapshot
from test_reading_layout import line


def case(case_id: str) -> dict[str, Any]:
    rows = (ROOT / "evals/ai/cases.jsonl").read_text().splitlines()
    (match,) = [row for row in map(parse_strict_json, rows) if row["id"] == case_id]
    return dict(match)


def check_output(sample: dict[str, Any], envelope: PromptEnvelope) -> None:
    source = snapshot(sample["task"])
    compiled = PromptCompiler(resources()).compile(source, envelope)
    if sample["id"] in {"E31", "E33"}:
        (example,) = [
            text for text in source.task.body.split("`") if text.startswith('{"decision":')
        ]
        decision = AgentDecision.model_validate(parse_strict_json(example))
        assert decision.decision == "final"
        assert decision.output == sample["output"]
        assert example in compiled.messages[0].content
    Draft202012Validator(source.task.output_schema).validate(sample["output"])
    validate_domain(sample["task"], envelope, sample["output"])


@pytest.mark.parametrize("case_id", ["E31", "E32", "E36"])
def test_term_proposal_examples(case_id: str) -> None:
    sample = case(case_id)
    context = sample["context"]
    segment = TranscriptSegment(id=uuid4(), part_no=1, start_ms=0, end_ms=30000)
    raw = DocumentVersion(id=uuid4(), body=context["raw_text"])
    spec = RealCorrection(
        session_id=uuid4(),
        content_id=uuid4(),
        segment_id=segment.id,
        raw_version_id=raw.id,
        anchor_id=uuid4(),
        seed_hash="fixture",
    )
    terms = tuple(
        Term(term=word, approved_aliases=(alias,)) for alias, word in context["approved"].items()
    )
    nearby = {"previous": context["previous"]} if "previous" in context else {}
    envelope = build_envelope(segment, raw, spec, nearby, terms, ())
    check_output(sample, envelope)
    result = apply_proposals("s01", raw.body, sample["output"], context["approved"], nearby)
    assert result["corrected_text"] == sample["expected"]
    assert len(result["uncertain_terms"]) == (1 if case_id == "E32" else 0)


@pytest.mark.parametrize("case_id", ["E33", "E34", "E35", "E38"])
def test_reading_boundary_examples(case_id: str) -> None:
    sample = case(case_id)
    context = sample["context"]
    lines = tuple(
        line(i, text)
        for i, text in enumerate(context["segments"], start=context.get("first_sequence", 0))
    )
    options = candidates(lines, 0)
    window = Window(
        content_id=uuid4(),
        part_no=1,
        window=0,
        digest="fixture",
        prompt_version_ids=(uuid4(), uuid4(), uuid4()),
    )
    envelope = build_reading_envelope(lines, options, window)
    selection = BoundarySelection.model_validate(sample["output"])
    if sample["expected"] != "valid":
        # E38 句中逗号在模型输入中已被剔除，编译器仍会针对原始候选独立拒绝。
        if case_id == "E38":
            assert "s0:10" not in envelope.payload["boundary_refs"]
        with pytest.raises(
            ValueError, match="未知语义断点" if case_id == "E38" else sample["expected"]
        ):
            check_output(sample, envelope)
        with pytest.raises(ValueError, match=sample["expected"] if case_id == "E38" else "中断"):
            compile_selection(options, selection)
        return
    check_output(sample, envelope)
    layout = compile_selection(options, selection)
    assert layout[str(lines[0].id)] == {"sentence_ends": [], "paragraph_ends": []}
    if case_id == "E33":
        assert layout[str(lines[1].id)] == {"sentence_ends": [4, 9, 14], "paragraph_ends": [9, 14]}
    else:
        assert str(lines[1].id) not in layout
