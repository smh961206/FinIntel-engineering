"""合成示例和人工设计的错误断点只验证离线候选和评测链路，不推断模型质量。"""

from typing import Any

import pytest

from finintel.ai.errors import SemanticValidationError
from finintel.ai.models import AgentDecision, PromptEnvelope
from finintel.ai.prompt_review import NO_TOOLS, validate_domain
from finintel.ai.prompts import PromptCompiler
from finintel.ai.strict_json import parse_strict_json
from finintel.ai.tools import ToolRegistry
from finintel.ai.validation import OutputValidator, SemanticContext
from finintel.transcription.reading_layout import BoundarySelection, compile_selection
from reading_quality import reading_window, score
from test_ai_prompts import ROOT, resources, snapshot
from test_transcript_prompt_examples import case

BODY = (ROOT / "evals/ai/pt-026-candidate.md").read_text(encoding="utf-8")


def validate(context: dict[str, Any], selection: BoundarySelection) -> PromptEnvelope:
    _, options, envelope = reading_window(context)
    source = snapshot("PT-026")
    source.task.body = BODY
    loaded = resources()
    compiled = PromptCompiler(loaded).compile(source, envelope)
    assert BODY.strip() in compiled.messages[0].content
    output = selection.model_dump()
    validator = OutputValidator(loaded, ToolRegistry(loaded))
    validator.validate_output(output, schema=compiled.output_schema)
    validator.semantic(
        "PT-026",
        output,
        SemanticContext(envelope, None, NO_TOOLS),
        schema_path=source.template.output_schema,
    )
    validate_domain("PT-026", envelope, output)
    compile_selection(options, selection)
    return envelope


@pytest.mark.parametrize(
    ("index", "sentences", "paragraphs"),
    [
        pytest.param(0, ["s1:4", "s1:9", "s1:14"], ["s1:9", "s1:14"], id="condition"),
        pytest.param(1, [], [], id="word-continues-in-next-window"),
        pytest.param(2, ["s5:8"], [], id="explanation-in-next-window"),
        pytest.param(3, ["s5:8"], ["s5:8"], id="topic-changes-in-next-window"),
    ],
)
def test_reading_candidate_matches_compiled_window_and_output(
    index: int, sentences: list[str], paragraphs: list[str]
) -> None:
    examples = [parse_strict_json(s) for s in BODY.split("`") if s.startswith("{")]
    assert len(examples) == 8
    excerpt, response = examples[index * 2 : index * 2 + 2]
    segments = excerpt["segments"]
    context = {
        "segments": [s["text"] for s in segments],
        "sequence_nos": [s["sequence_no"] for s in segments],
    }
    decision = AgentDecision.model_validate(response)
    assert decision.decision == "final"
    expected = BoundarySelection(sentence_end_refs=sentences, paragraph_end_refs=paragraphs)
    assert decision.output == expected.model_dump()
    payload = validate(context, expected).payload
    assert excerpt == {k: payload[k] for k in ("segments", "boundary_refs")}
    required = [c["boundary_ref"] for c in payload["candidates"] if c["required"]]
    if index == 0:
        assert decision.output == case("E33")["output"]
        assert "s0:7" not in payload["boundary_refs"]
        assert required == ["s1:14"]
    else:
        assert not required
        assert payload["segments"][-1]["target"] is False
        assert payload["candidates"][0]["after"] == ""


@pytest.mark.parametrize(
    ("case_id", "wrong_start", "wrong_topic"),
    [
        ("E39", "s0:10", "s1:15"),  # 条件尚未说完，随后另起话题
        ("E42", "s6:6", "s8:8"),  # 否定词跨片等待对象，之后切换问题
    ],
)
def test_legal_but_wrong_split_and_missed_topic_are_detected(
    case_id: str, wrong_start: str, wrong_topic: str
) -> None:
    sample = case(case_id)
    reference = BoundarySelection.model_validate(sample["output"])
    wrong = BoundarySelection(
        sentence_end_refs=[wrong_start, *reference.sentence_end_refs],
        paragraph_end_refs=[p for p in reference.paragraph_end_refs if p != wrong_topic],
    )
    for selection in (reference, wrong):
        validate(sample["context"], selection)
    assert score({case_id: sample}, {case_id: reference})["偏差"] == {}
    assert score({case_id: sample}, {case_id: wrong})["偏差"][case_id] == {
        "句末": {"误切": [wrong_start], "漏切": []},
        "段末": {"误切": [], "漏切": [wrong_topic]},
    }


def test_word_continuation_does_not_hide_the_next_complete_sentence() -> None:
    context = {"segments": ["关注现。", "金流的变化。", "销售回款在加快。"]}
    reference = BoundarySelection(sentence_end_refs=["s1:6", "s2:8"], paragraph_end_refs=["s2:8"])
    merged = BoundarySelection(sentence_end_refs=["s2:8"], paragraph_end_refs=["s2:8"])
    for selection in (reference, merged):
        validate(context, selection)
    sample = {"context": context, "output": reference.model_dump()}
    result = score({"cash": sample}, {"cash": merged})
    assert result["偏差"]["cash"] == {"句末": {"漏切": ["s1:6"], "误切": []}}


def test_context_cannot_be_selected_and_required_gap_cannot_be_merged() -> None:
    context = {"first_sequence": 5, "segments": ["关注现。", "金流的变化。"]}
    with pytest.raises(SemanticValidationError, match="invalid_boundary"):
        validate(context, BoundarySelection(sentence_end_refs=["s6:6"], paragraph_end_refs=[]))
    gap = case("E41")
    validate(gap["context"], BoundarySelection.model_validate(gap["output"]))
    with pytest.raises(SemanticValidationError, match="missing_required_boundary"):
        validate(gap["context"], BoundarySelection(sentence_end_refs=[], paragraph_end_refs=[]))
