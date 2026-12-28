import pytest

from finintel.timeline.summary_view import numbers


def test_index_names_do_not_require_numeric_evidence() -> None:
    assert numbers("沪深300ETF放量，中证1000下跌2%") == {"2%"}
    assert numbers("成交金额300元") == {"300元"}


def test_short_refs_check_each_field_against_adopted_lines_before_publication() -> None:
    from finintel.ai.errors import SemanticValidationError
    from finintel.ai.validation import ChapterOmission, SemanticContext
    from finintel.timeline.edition import compact_envelope, restore
    from finintel.timeline.summary_tasks import chapter_page
    from finintel.timeline.transcript_final import NO_TOOLS, analysis_envelope
    from test_ai_strict_validation import validator
    from test_summary_stage_recovery import _chapter, _fixture

    frozen = _fixture(2)
    coverage = frozen.coverage
    lines = tuple(
        line.model_copy(update={"text": text, "raw_text": "原始识别2027年"})
        for line, text in zip(coverage.lines, ["展望2026，涨15％", "提及2027年"], strict=True)
    )
    page = chapter_page(coverage, lines)
    original = analysis_envelope(frozen.summary, coverage, lines, page.payload)
    env = compact_envelope(original)
    check = validator()

    def validate() -> None:
        check.semantic("PT-010", output, SemanticContext(env, None, NO_TOOLS), schema_path="report")

    output = _chapter(["s1"])
    output["sections"] += _chapter(["s2"])["sections"]
    output["sections"][0]["text"] = "沪深300涨15%"
    output["brief"] = "提及2026"
    validate()
    output["brief"] = "展望2026年"
    output["title"] = "预计5%"
    output["sections"][0].update(heading="展望2027年", text="涨5%")
    with pytest.raises(SemanticValidationError) as exc:
        validate()
    for field in ("brief", "title", "sections.0.heading", "sections.0.text"):
        assert f"summary_number@{field}:" in str(exc.value)
    assert "2027年" not in str(exc.value)
    # 旧检查点已还原为原始引用，不能按新规则判成首次模型响应、触发重新调用。

    check.semantic(
        "PT-010",
        restore(output, env),
        SemanticContext(original, None, NO_TOOLS, restored_summary=True),
        schema_path="report",
    )
    output["sections"].pop()
    with pytest.raises(SemanticValidationError, match="uncited_chapter_anchors") as both:
        validate()
    assert not isinstance(both.value, ChapterOmission)
    assert "summary_number" in str(both.value)


@pytest.mark.parametrize("edition", ["概览", "综述", "补充", "详述"])
def test_edition_never_borrows_year_from_another_reference(edition: str) -> None:
    from finintel.ai.errors import SemanticValidationError
    from finintel.ai.validation import SemanticContext
    from finintel.timeline.edition import compact_envelope
    from finintel.timeline.transcript_final import (
        NO_TOOLS,
        analysis_envelope,
        transcript_page_payload,
    )
    from test_ai_strict_validation import validator
    from test_summary_stage_recovery import _chapter, _fixture

    frozen = _fixture(2)
    coverage = frozen.coverage
    lines = tuple(
        line.model_copy(update={"text": text})
        for line, text in zip(coverage.lines, ["提到2026", "展望2026年"], strict=True)
    )
    payload = {**transcript_page_payload(coverage, lines), "edition": edition}
    env = compact_envelope(analysis_envelope(frozen.summary, coverage, lines, payload))
    ctx = SemanticContext(env, None, NO_TOOLS)
    check = validator()
    output = _chapter(["s1"])
    headings = {"详述": ["详述｜展望｜时间"], "补充": ["要点｜展望"]}
    output["sections"] = [
        {**output["sections"][0], "heading": name, "text": text}
        for name, text in zip(
            headings.get(edition, ["结论｜展望", "专题｜市场"]),
            ["计划在2026年公布。", "关注后市。"],
            strict=False,
        )
    ]
    with pytest.raises(SemanticValidationError, match=r"summary_number@sections\.0\.text"):
        check.semantic("PT-010", output, ctx, schema_path="report")
    output["sections"][0]["anchor_refs"] = ["s2"]
    check.semantic("PT-010", output, ctx, schema_path="report")


@pytest.mark.parametrize("defect", ["missing", "duplicate", "foreign", "wrong_type"])
def test_short_ref_source_map_must_match_frozen_anchors(defect: str) -> None:
    from finintel.ai.errors import SemanticValidationError
    from finintel.ai.validation import SemanticContext
    from finintel.timeline.edition import compact_envelope
    from finintel.timeline.summary_tasks import chapter_page
    from finintel.timeline.transcript_final import NO_TOOLS, analysis_envelope
    from test_ai_strict_validation import validator
    from test_summary_stage_recovery import _chapter, _fixture

    frozen = _fixture(2)
    page = chapter_page(frozen.coverage, frozen.coverage.lines)
    env = compact_envelope(
        analysis_envelope(frozen.summary, frozen.coverage, page.lines, page.payload)
    )
    rows = env.payload["final_transcript"]
    if defect == "missing":
        rows.pop()
    elif defect == "duplicate":
        rows.append(rows[0])
    elif defect == "foreign":
        rows[0]["ref"] = "s3"
    else:
        rows[0]["text"] = 2026
    with pytest.raises(SemanticValidationError, match="summary_sources"):
        validator().semantic(
            "PT-010",
            _chapter(["s1", "s2"]),
            SemanticContext(env, None, NO_TOOLS),
            schema_path="report",
        )
