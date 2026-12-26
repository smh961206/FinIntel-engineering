import json
from uuid import uuid4

import pytest

from finintel.ai.deepseek_correction import _normalize_candidate
from finintel.transcription.reading_layout import (
    BoundarySelection,
    SourceLine,
    candidates,
    compile_selection,
    complete_sentence_offsets,
    fixture_selection,
    input_digest,
    needs_semantic_selection,
    system_selection,
)
from finintel.transcription.reading_layout_jobs import Window, build_reading_envelope
from test_ai_prompts import resources


def line(seq: int, text: str) -> SourceLine:
    return SourceLine(
        id=uuid4(),
        part_no=1,
        sequence_no=seq,
        start_ms=seq * 30000,
        end_ms=(seq + 1) * 30000,
        precision="SEGMENT",
        raw_version_id=uuid4(),
        corrected_version_id=None,
        anchor_id=uuid4(),
        text=text,
    )


def test_semantic_boundaries_cross_asr_fragment_and_preserve_source_offsets() -> None:
    first = line(0, "这个观点还没有")
    second = line(1, "说完。另一个观点是黄金。")
    options = candidates((first, second), 0)
    result = compile_selection(
        options,
        BoundarySelection(
            sentence_end_refs=["s1:3", f"s1:{len(second.text)}"],
            paragraph_end_refs=[f"s1:{len(second.text)}"],
        ),
    )
    assert result[str(first.id)] == {"sentence_ends": [], "paragraph_ends": []}
    assert result[str(second.id)]["sentence_ends"] == [3, len(second.text)]
    assert first.text + second.text[:3] == "这个观点还没有说完。"
    assert (first.start_ms, second.end_ms, first.precision) == (0, 60000, "SEGMENT")


@pytest.mark.parametrize(
    ("sentence", "paragraph"),
    [
        (["s0:99"], []),
        (["s0:4", "s0:4"], ["s0:4"]),
        (["s0:4"], []),
        ([], ["s0:4"]),
        ([], []),
    ],
)
def test_invalid_or_discontinuous_layout_is_rejected(
    sentence: list[str], paragraph: list[str]
) -> None:
    options = candidates((line(0, "买黄金。"),), 0)
    with pytest.raises(ValueError, match=r"断点|段落|边界"):
        compile_selection(
            options, BoundarySelection(sentence_end_refs=sentence, paragraph_end_refs=paragraph)
        )


def test_unicode_and_numeric_boundaries_and_snapshot_change() -> None:
    original = line(0, "😀涨3.5%。下一个话题。")
    options = candidates((original,), 0)
    assert all(option.offset != original.text.index(".") + 1 for option in options)
    annotations = compile_selection(options, fixture_selection(options))[str(original.id)]
    assert original.text[: annotations["sentence_ends"][0]] == "😀涨3.5%。"
    changed = original.model_copy(
        update={"text": "😀涨3.6%。下一个话题。", "corrected_version_id": uuid4()}
    )
    assert input_digest((original,)) != input_digest((changed,))


def test_clause_and_fragment_cannot_end_a_complete_sentence() -> None:
    original = line(0, "但是对于我个人而言，我比较注重宽基。")
    options = candidates((original,), 0)
    clause = next(option for option in options if option.kind == "clause")
    terminal = next(option for option in options if option.kind == "terminal")

    assert complete_sentence_offsets(options) == {original.id: {terminal.offset}}
    with pytest.raises(ValueError, match="句末标点或不可跨越"):
        compile_selection(
            options,
            BoundarySelection(sentence_end_refs=[clause.boundary_ref], paragraph_end_refs=[]),
        )
    assert compile_selection(
        options,
        BoundarySelection(
            sentence_end_refs=[terminal.boundary_ref],
            paragraph_end_refs=[terminal.boundary_ref],
        ),
    )[str(original.id)]["paragraph_ends"] == [terminal.offset]


def test_only_selectable_candidates_are_sent_with_complete_window_context() -> None:
    lines = (
        line(5, "上一窗口。"),
        line(6, "如果，"),
        line(7, "明天"),
        line(8, "放量。关注，"),
        line(10, "另一段"),
    )
    options = candidates(lines, 1)
    spec = Window(
        content_id=uuid4(),
        part_no=1,
        window=1,
        digest=input_digest(lines),
        prompt_version_ids=(uuid4(), uuid4(), uuid4()),
    )
    payload = build_reading_envelope(lines, options, spec).payload
    assert [segment["text"] for segment in payload["segments"]] == [s.text for s in lines]
    assert not payload["segments"][0]["target"]
    assert payload["boundary_refs"] == ["s8:3", "s8:6", "s10:3"]
    assert [candidate["boundary_ref"] for candidate in payload["candidates"]] == payload[
        "boundary_refs"
    ]
    assert needs_semantic_selection(options)
    selection = system_selection(options)
    assert selection.sentence_end_refs == payload["boundary_refs"]
    assert selection.paragraph_end_refs == ["s8:6", "s10:3"]
    assert compile_selection(options, selection)[str(lines[1].id)]["sentence_ends"] == []


def test_no_optional_boundary_needs_no_model_and_does_not_split_across_windows() -> None:
    first, second = line(5, "如果明天，"), line(6, "上涨。")
    for window, target, expected in ((0, first, []), (1, second, [3])):
        options = candidates((first, second), window)
        assert not needs_semantic_selection(options)
        assert compile_selection(options, system_selection(options)) == {
            str(target.id): {"sentence_ends": expected, "paragraph_ends": expected}
        }


def test_reading_normalization_only_wraps_exact_schema_and_still_checks_boundaries() -> None:
    schema = resources().schema("schemas/ai/transcript-reading-boundaries.schema.json")
    raw = '{"sentence_end_refs":["s0:2"],"paragraph_end_refs":["s0:2"]}'
    normalized, shape = _normalize_candidate(raw, schema)
    assert shape == "wrapped_candidate"
    assert json.loads(normalized) == {"decision": "final", "output": json.loads(raw)}
    assert _normalize_candidate(normalized, schema) == (normalized, "decision")
    assert _normalize_candidate(raw, {"$id": "other"}) == (raw, "unchanged")
    selection = BoundarySelection.model_validate(json.loads(normalized)["output"])
    with pytest.raises(ValueError, match="句末标点"):
        compile_selection(candidates((line(0, "我，继续。"),), 0), selection)
    for invalid in (
        '{"sentence_end_refs":[]}',
        '{"sentence_end_refs":[],"paragraph_end_refs":[],"text":"extra"}',
        '{"sentence_end_refs":["s0:1","s0:1"],"paragraph_end_refs":[]}',
        '{"sentence_end_refs":["invalid"],"paragraph_end_refs":[]}',
    ):
        assert _normalize_candidate(invalid, schema) == (invalid, "invalid_shape")
    duplicate = '{"sentence_end_refs":[],"paragraph_end_refs":[],"paragraph_end_refs":[]}'
    assert _normalize_candidate(duplicate, schema) == (duplicate, "invalid_json")
