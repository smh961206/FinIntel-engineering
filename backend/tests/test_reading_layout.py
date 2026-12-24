from uuid import uuid4

import pytest

from finintel.transcription.reading_layout import (
    BoundarySelection,
    SourceLine,
    candidates,
    compile_selection,
    complete_sentence_offsets,
    fixture_selection,
    input_digest,
)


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
