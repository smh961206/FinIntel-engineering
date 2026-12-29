import pytest

from finintel.timeline.summary_view import numbers


def test_index_names_do_not_require_numeric_evidence() -> None:
    assert numbers("沪深300ETF放量，中证1000下跌2%") == {"2%"}
    assert numbers("成交金额300元") == {"300元"}


def test_index_chart_period_is_not_a_date_or_price() -> None:
    assert numbers("沪深300日线逼近前低，沪深300月线曾提示风险") == set()
    assert numbers("中证 1000 年线，科创50月线下跌3%") == {"3%"}
    assert numbers("300日线，沪深300日均线，沪深300点") == {"300日", "300点"}
    assert numbers("沪深3000日线、上证50.5月线、沪深300的20日线") == {
        "3000日",
        "50.5月",
        "20日",
    }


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


# 同组正反例复用于模型检查和正式阅读。第二条故意包含目标值，不能替第一条作证。
@pytest.mark.parametrize(
    ("source", "statement", "supported"),
    [
        ("上证收盘", "上证3500点", False),
        ("上证3500点", "上证3600点", False),
        ("上证收盘", "上证3500", False),
        ("上证收盘", "上证50点", False),
        ("中证收盘", "中证500.25点", False),
        ("沪深成交", "沪深300亿元", False),
        ("中证收盘为5", "中证10005", False),
        ("降幅5%", "降幅−5％", False),
        ("收益5", "收益5 %", False),
        ("增幅5", "增幅5个百分点", False),
        ("调整5个基点", "调整5个百分点", False),
        ("金额5万", "金额5万亿元", False),
        ("数量5亿股", "金额5亿美元", False),
        ("金额5美元", "金额5港元", False),
        ("计划在12日", "计划在12月", False),
        ("计划在12", "计划在12月", False),
        ("年份2026", "年份2026 年", False),
        ("涨幅15%", "涨幅5%", False),
        ("预计2026年", "预计2027年", False),
        ("沪深市场", "沪深300ETF", True),
        ("市场表现", "上证50与中证1000", True),
        ("收盘3500点", "上证3500点", True),
        ("预计2026 年", "预计2026年", True),
        ("成交5 亿元", "成交5亿元", True),
        ("下调−5.2 ％", "下调-5.2%", True),
        ("预计12 月 28 日", "预计12月28日", True),
        ("变化5 个百分点", "变化5个百分点", True),
        ("沪深300涨15％", "涨15%", True),
    ],
)
def test_cited_number_replay(source: str, statement: str, supported: bool) -> None:
    from finintel.ai.errors import SemanticValidationError
    from finintel.ai.validation import SemanticContext
    from finintel.timeline.edition import compact_envelope, restore
    from finintel.timeline.summary_tasks import chapter_page, supplement_chapter
    from finintel.timeline.summary_view import summary_view
    from finintel.timeline.transcript_final import NO_TOOLS, ReplayReport, analysis_envelope
    from test_ai_strict_validation import validator
    from test_summary_stage_recovery import _chapter, _fixture

    frozen = _fixture(2)
    lines = tuple(
        line.model_copy(update={"text": text, "raw_text": statement})
        for line, text in zip(frozen.coverage.lines, [source, statement], strict=True)
    )
    coverage = frozen.coverage.model_copy(update={"lines": lines})
    page = chapter_page(coverage, lines)
    env = compact_envelope(analysis_envelope(frozen.summary, coverage, lines, page.payload))
    output = _chapter(["s1"])
    output["sections"][0]["text"] = statement
    model = restore(output, env)
    output["sections"] += _chapter(["s2"])["sections"]

    def validate() -> None:
        validator().semantic(
            "PT-010", output, SemanticContext(env, None, NO_TOOLS), schema_path="report"
        )

    if supported:
        validate()
        supplemented, refs = supplement_chapter(lines, model)
        assert refs == [str(lines[1].anchor_id)]
        assert supplemented["sections"][0] == model["sections"][0]
    else:
        with pytest.raises(SemanticValidationError, match=r"summary_number@sections\.0\.text"):
            validate()
        with pytest.raises(ValueError, match="分章数字"):
            supplement_chapter(lines, model)

    # 完整检查点不触发重新调用。阅读时按句过滤，原引用及仍有依据的句子保留。
    model["sections"][0]["text"] = "关注收盘。" + statement + "。"
    replay = ReplayReport(
        input_hash=frozen.digest,
        prompt_versions={},
        coverage=coverage,
        timeline=(),
        chapters=(),
        coverage_notes=(),
        report=model,
        limitations=(),
    )
    view = summary_view(replay, session_id=coverage.session_id, content_id=coverage.content_id)
    assert view.sections[0].text == ("关注收盘。" + statement + "。" if supported else "关注收盘。")
    assert view.sections[0].anchor_ids == (lines[0].anchor_id,)
    assert bool(view.limitations) is not supported


def test_numbers_never_join_neighbors_or_swallow_a_following_amount() -> None:
    assert numbers("12月15%，12月3500点") == {"12月", "15%", "3500点"}
    assert numbers("5\n亿元") == {"5"}
    assert numbers("1沪深300ETF涨2%") == {"1", "2%"}
    assert numbers("１．５％") == {"1.5%"}
    assert numbers("5 亿 美元") == {"5亿美元"}


def test_older_frozen_view_is_read_without_reprojecting_or_changing_its_version() -> None:
    from finintel.ai.resources import canonical_sha256
    from finintel.timeline.summary_view import published_summary, summary_view
    from finintel.timeline.transcript_final import ReplayReport
    from test_summary_stage_recovery import _chapter, _fixture

    frozen = _fixture(1)
    coverage = frozen.coverage
    output = _chapter([str(coverage.lines[0].anchor_id)])
    output["sections"][0]["text"] = "关注收盘。上证3500点。"
    replay = ReplayReport(
        input_hash=frozen.digest,
        prompt_versions={},
        coverage=coverage,
        timeline=(),
        chapters=(),
        coverage_notes=(),
        report=output,
        limitations=(),
    )
    current = summary_view(replay, session_id=coverage.session_id, content_id=coverage.content_id)
    assert current.sections[0].text == "关注收盘。"
    payload = replay.model_dump(mode="json")
    old_version = canonical_sha256({"projection": "topic-brief-v3", "result": payload})
    assert current.version != old_version
    old = current.model_dump(mode="json")
    old.update(simulated=False, version=old_version, limitations=[])
    old["sections"][0]["text"] = output["sections"][0]["text"]
    payload.update(projection="topic-brief-v3", simulated=False, view=old)
    assert published_summary(payload).model_dump(mode="json") == old
