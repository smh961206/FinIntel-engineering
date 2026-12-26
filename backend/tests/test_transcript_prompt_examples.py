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
from finintel.transcription.reading_layout import BoundarySelection, compile_selection
from finintel.transcription.real_correction import RealCorrection, build_envelope
from reading_quality import labels, reading_window, score
from test_ai_prompts import ROOT, resources, snapshot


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
    lines, options, envelope = reading_window(sample["context"])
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


@pytest.mark.parametrize("case_id", list(labels()))
def test_reading_reference_uses_only_host_boundaries(case_id: str) -> None:
    sample = case(case_id)
    _, options, envelope = reading_window(sample["context"])
    check_output(sample, envelope)
    compile_selection(options, BoundarySelection.model_validate(sample["output"]))


def test_reading_quality_can_detect_valid_but_misplaced_boundaries() -> None:
    samples = {key: case(key) for key in ("E39", "E40", "E41", "E42", "E43")}
    # 手写的结构合法反例，只验证评测器，不用参考答案冒充模型结果。
    outputs = {
        key: BoundarySelection.model_validate(sample["output"]) for key, sample in samples.items()
    }
    outputs["E39"] = BoundarySelection(
        sentence_end_refs=["s0:10", "s1:7", "s1:15", "s2:5"],
        paragraph_end_refs=["s0:10", "s2:5"],
    )
    outputs["E40"] = BoundarySelection(
        sentence_end_refs=["s1:6", "s2:12", "s3:13"],
        paragraph_end_refs=["s1:6", "s2:12", "s3:13"],
    )
    result = score(samples, outputs)
    assert result["总窗口"] == 5
    assert result["有语义选择的窗口"] == 4
    assert result["句末"] == {"命中": 8, "漏切": 1, "误切": 1, "F1": 16 / 18}
    assert result["段末"] == {"命中": 3, "漏切": 1, "误切": 2, "F1": 6 / 9}
    assert result["偏差"]["E39"]["段末"] == {"漏切": ["s1:15"], "误切": ["s0:10"]}
    assert result["偏差"]["E40"]["句末"] == {"漏切": ["s2:5"], "误切": []}


def test_reading_quality_never_rewards_forced_boundaries_or_ignores_gaps() -> None:
    forced = case("E43")
    result = score({"E43": forced}, {"E43": BoundarySelection.model_validate(forced["output"])})
    assert result["有语义选择的窗口"] == 0
    assert result["句末"]["F1"] is None
    assert result["段末"]["F1"] is None
    with pytest.raises(ValueError, match="样本 ID"):
        score({"E43": forced}, {})
    gap = BoundarySelection(
        sentence_end_refs=["s2:5", "s2:11", "s3:6"], paragraph_end_refs=["s2:11", "s3:6"]
    )
    with pytest.raises(ValueError, match="E41 输出断点无效"):
        score({"E41": case("E41")}, {"E41": gap})
