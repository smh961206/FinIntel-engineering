from datetime import UTC, datetime, timedelta
from uuid import uuid4

from finintel.db.models import Task, TaskAttempt, TranscriptSegment
from finintel.runtime.api import _attempt_dto
from finintel.runtime.task_context import (
    format_summary_text,
    partial_summary_scope,
    playback_start_ms,
    result_summary,
    summary_from_output,
    summary_from_view,
    summary_scope,
    task_display_reason,
    task_review_detail,
    task_scope,
    task_sequence,
)
from finintel.summary_phases import LOCAL_ASSEMBLY_NOTE, LOCAL_CHAPTER_NOTE


def test_failure_projection_is_scoped_and_does_not_copy_exception_text() -> None:
    for kind, code, reason, expected in (
        (
            "transcript.reading_layout",
            "EXECUTION_EXCEPTION",
            "ValueError: 语义分段源版本或音频缺口已变化",
            "READING_LAYOUT_INPUT_CHANGED",
        ),
        (
            "live.summary",
            "ANALYSIS_FAILED",
            "uncited_chapter_anchors@sections: private",
            "SUMMARY_CITATIONS_MISSING",
        ),
    ):
        task = Task(
            kind=kind,
            state="FAILED",
            control_reason=code,
            result_manifest={"failure": {"code": code, "reason": reason}},
        )
        assert task_display_reason(task) == expected
        assert task.control_reason == code
        task.kind = "live.topics"
        assert task_display_reason(task) == code
        task.kind = kind
        task.result_manifest["failure"]["reason"] = "unknown error: private"
        assert task_display_reason(task) == code


def test_asr_scope_uses_registered_audio_bounds() -> None:
    task = Task(
        kind="live_segment.asr",
        input_manifest={
            "semantic_inputs": {
                "sequence_no": 12,
                "audio": {"start_ms": 1440000, "sample_count": 16000},
                "private_value": "never exposed",
            }
        },
    )
    assert task_scope(task) == "分片 #12 · 00:24:00–00:24:01"
    assert playback_start_ms(task, None) == 1440000
    assert task_sequence(task) == 12
    task.input_manifest = {"semantic_inputs": {"sequence_no": -1}}
    assert task_scope(task) is None
    assert playback_start_ms(task, None) is None


def test_correction_scope_checks_content_and_reports_actual_edits() -> None:
    content = uuid4()
    task = Task(
        kind="live_segment.correct",
        content_id=content,
        input_manifest={},
        result_manifest={"accepted_edits": 0},
    )
    segment = TranscriptSegment(
        content_id=content, part_no=2, sequence_no=18, start_ms=1000, end_ms=2500
    )
    assert task_scope(task, segment) == "第 2 段 · 分片 #18 · 00:00:01–00:00:02.500"
    assert playback_start_ms(task, segment) == 1000
    segment.content_id = uuid4()
    assert playback_start_ms(task, segment) is None
    assert task_scope(task, segment) is None
    assert result_summary(task) == "采纳 0 处校对修改"
    task.result_manifest = {"accepted_edits": "0"}
    assert result_summary(task) is None


def test_reading_scope_uses_the_registered_batch() -> None:
    task = Task(
        kind="transcript.reading_layout",
        input_manifest={"semantic_inputs": {"part_no": 2, "window": 0}},
    )
    assert task_scope(task) == "第 2 段 · 逐字稿分段批次 #0"


def test_summary_scope_uses_registered_step_fields() -> None:
    rebuild = Task(
        kind="live.summary",
        input_manifest={"semantic_inputs": {"code": "PT-004", "page": 4, "digest": "hidden"}},
    )
    chapter = Task(
        kind="live.summary",
        input_manifest={"semantic_inputs": {"code": "PT-010", "page": 2}},
    )
    branch = Task(
        kind="live.summary",
        input_manifest={"semantic_inputs": {"code": "PT-010", "page": 2, "branch": "abc"}},
    )
    edition = Task(
        kind="live.summary",
        input_manifest={
            "semantic_inputs": {
                "code": "PT-010",
                "page": 17,
                "edition": "补充",
                "compact": False,
            }
        },
    )
    compact = Task(
        kind="live.summary",
        input_manifest={
            "semantic_inputs": {
                "code": "PT-010",
                "page": 17,
                "edition": "详述",
                "compact": True,
            }
        },
    )
    assembled = Task(
        kind="live.summary",
        input_manifest={
            "semantic_inputs": {"code": "PT-010", "page": 17, "assemble_from": "parent"}
        },
    )
    final_timeline = Task(
        kind="live.summary",
        input_manifest={
            "semantic_inputs": {
                "code": "PT-004",
                "page": 0,
                "assemble_timeline": "final-v1",
            }
        },
    )
    assert task_scope(rebuild) == "时间轴重建批次 #4"
    assert task_scope(final_timeline) == "整场 · 最终大主题时间轴"
    assert task_scope(chapter) == "第 2 页 · 分章"
    assert task_scope(branch) == "第 2 页 · 分章片段"
    assert task_scope(edition) == "整场 · 补充"
    assert task_scope(compact) == "整场 · 详述 · 精简"
    assert task_scope(assembled) == "整场 · 分章汇编"
    assert summary_scope({"code": "PT-010", "page": -1}) is None
    assert task_scope(Task(kind="live.summary", input_manifest={"semantic_inputs": {}})) is None


def test_summary_output_keeps_display_fields_and_drops_refs() -> None:
    chapter = summary_from_output(
        {
            "title": "办公室相配与表态顾虑的补充",
            "brief": "办公室宜与身份相称。",
            "brief_anchor_refs": ["hidden"],
            "sections": [
                {
                    "heading": "要点｜办公室相配",
                    "text": "办公室不必金碧辉煌。",
                    "anchor_refs": ["hidden"],
                    "kind": "creator_statement",
                }
            ],
            "limitations": ["未做事实核查"],
        }
    )
    assert chapter is not None
    title, brief, sections = chapter
    assert title == "办公室相配与表态顾虑的补充"
    assert brief == "办公室宜与身份相称。"
    assert [section.model_dump() for section in sections] == [
        {"heading": "要点｜办公室相配", "text": "办公室不必金碧辉煌。"}
    ]
    assert "hidden" not in format_summary_text(title, brief, sections)
    rebuild = summary_from_output(
        {
            "entries": [
                {
                    "heading": "酒店直播布置与网友指点",
                    "summary": "主播谈酒店房间灯光。",
                    "anchor_refs": ["hidden"],
                }
            ],
            "coverage_notes": [],
        }
    )
    assert rebuild is not None
    assert rebuild[0] == "重建 1 个主题"
    assert rebuild[1] is None
    assert rebuild[2][0].heading == "酒店直播布置与网友指点"
    content = uuid4()
    published = summary_from_view(
        {
            "content_id": str(content),
            "title": "稳定市场看平衡，入市先学习",
            "brief": {"heading": "主题摘要", "text": "主播认为稳定市场需平衡。"},
            "sections": [{"heading": "结论｜平衡为要", "text": "当日盘面整体偏强。"}],
        },
        content,
    )
    assert published is not None
    assert published[1] == "主播认为稳定市场需平衡。"
    assert summary_from_view({"content_id": str(uuid4()), "title": "其他场次"}, content) is None
    assert summary_from_output({"anchor_refs": ["hidden"]}) is None


def test_attempt_duration_needs_ordered_recorded_timestamps() -> None:
    start = datetime(2026, 12, 20, 23, 59, 59, tzinfo=UTC)
    attempt = TaskAttempt(id=uuid4(), attempt_no=1, state="SUCCEEDED", started_at=start)
    assert _attempt_dto(attempt).duration_ms is None
    attempt.ended_at = start + timedelta(milliseconds=10043)
    assert _attempt_dto(attempt).duration_ms == 10043
    attempt.ended_at = start - timedelta(seconds=1)
    assert _attempt_dto(attempt).duration_ms is None


def test_review_detail_is_typed_and_only_exposed_for_task_detail() -> None:
    baseline_id = "00000000-0000-4000-8000-000000000801"
    report = {
        "mode": "provider",
        "task_code": "PT-003",
        "sample_version_ids": ["00000000-0000-4000-8000-000000000802"],
        "baseline": {
            "valid": True,
            "output": {"operations": []},
            "reason": None,
            "elapsed_ms": 4382,
            "model": "deepseek-flash",
            "agent_run_id": baseline_id,
            "input_tokens": 3795,
            "output_tokens": 176,
            "cost_cny": "0.00899800",
            "cost_unknown": False,
        },
        "candidate": {
            "valid": False,
            "output": {"operations": [{"op": "add"}]},
            "reason": "缺少闭合引用",
            "elapsed_ms": 2279,
            "model": "deepseek-flash",
            "agent_run_id": None,
            "input_tokens": 4090,
            "output_tokens": 144,
            "cost_cny": "0.00933200",
            "cost_unknown": False,
        },
        "safe_to_review": False,
    }
    task = Task(kind="prompt.test.topics", result_manifest={"prompt_review": report})

    assert task_review_detail(task, detail=False) is None
    detail = task_review_detail(task, detail=True)
    assert detail is not None
    assert detail.mode == "provider"
    assert detail.safe_to_review is False
    assert detail.baseline.output == {"operations": []}
    assert detail.candidate.reason == "缺少闭合引用"
    assert detail.candidate.agent_run_id is None

    task.result_manifest = {"prompt_review": {**report, "unexpected": "hidden"}}
    assert task_review_detail(task, detail=True) is None
    task.result_manifest = {"prompt_review": report}
    task.kind = "live.topics"
    assert task_review_detail(task, detail=True) is None


def test_local_recovery_is_distinguished_from_paid_generation() -> None:
    task = Task(
        kind="transcript.reading_layout", result_manifest={"reading_mode": "settled_fallback"}
    )
    assert result_summary(task) == "已按原文句末和中断位置补充分段，未再次调用模型"
    task.result_manifest = {"reading_mode": "deterministic"}
    assert result_summary(task) == "按原文边界分段，无需调用模型"
    task.result_manifest = {}
    assert result_summary(task) is None
    task.kind = "live.summary"
    task.input_manifest = {
        "external_side_effects": False,
        "semantic_inputs": {"summary_stage": "chapters", "recovered_from_task_id": str(uuid4())},
    }
    assert task_scope(task) == "分章整理 · 已处理 0 页"
    task.state = "PARTIAL_SUCCESS"
    steps = {
        "chapter_page:0": {"run_id": str(uuid4())},
        "chapter_page:1": {"local": True},
        "chapter_merge:1:1": {"local": True},
    }
    task.result_manifest = {"workflows": {"summary-v1": {"steps": steps}}}
    # 只有本地标记与运行编号，未保存可归属本次输入的正文或引用。
    assert task_scope(task) == "分章整理 · 已处理 0 页"
    task.input_manifest["semantic_inputs"]["summary_stage"] = "overview"
    assert task_scope(task) == "已核验分章 · 本地汇编与发布"


def test_partial_summary_separates_frozen_coverage_and_local_generation() -> None:
    assert partial_summary_scope(["未登记说明"], None) is None
    assert partial_summary_scope([], True) == "材料覆盖不完整"
    assert partial_summary_scope([LOCAL_ASSEMBLY_NOTE], False) == "按已核验分章本地汇编"
    assert partial_summary_scope([LOCAL_CHAPTER_NOTE], True) == (
        "部分分章使用本地摘录 · 材料覆盖不完整"
    )


def test_summary_requests_use_profile_labels_but_keep_legacy_editions() -> None:
    task = Task(kind="live.summary", result_manifest={})
    for key, stage, expected in (
        ("chapter_page:0", "chapters", "分章分页 · 第 1 页"),
        ("chapter_merge:2:3", "chapters", "中间归并 · 第 2 层 · 第 4 组"),
        ("overview", "overview", "概览"),
        ("detail:1", "detail", "详述 · 第 2 组"),
    ):
        task.input_manifest = {"semantic_inputs": {"request_key": key, "summary_stage": stage}}
        assert task_scope(task) == expected

    for edition in ("综述", "补充", "概览", "详述"):
        task.input_manifest = {"semantic_inputs": {"code": "PT-010", "page": 3, "edition": edition}}
        assert task_scope(task) == f"整场 · {edition}"


def test_timeline_warning_only_marks_the_batch_that_published_excerpts() -> None:
    import asyncio
    from unittest.mock import AsyncMock

    from finintel.runtime.task_context import read_registered_results

    content, version = uuid4(), uuid4()
    plain = "本次登记版本包含 1 个主题节点"
    fallback = "本批主题分析未完成，已发布逐字稿摘录。" + plain
    for warning, heading, expected in (
        ("SETTLED_ANALYSIS_FAILED", "逐字稿摘录（主题待重建）", fallback),
        ("ANCHOR_COVERAGE", "逐字稿摘录（主题待重建）", fallback),
        (None, "逐字稿摘录（主题待重建）", plain),
        ("SETTLED_ANALYSIS_FAILED", "新主题", plain),
    ):
        task = Task(
            id=uuid4(),
            kind="live.topics",
            content_id=content,
            state="SUCCESS",
            result_manifest={"result_version_ids": [str(version)], "timeline_warning": warning},
        )
        for detail in (False, True):
            db = AsyncMock()
            db.execute.side_effect = [
                [(version, content, "timeline", "timeline-live-v1", {})],
                [(version, heading, "原始文字", 0, 1000)],
            ]
            results = asyncio.run(read_registered_results(db, [task], detail=detail))
            preview, result = results[task.id]
            assert preview == expected
            if detail:
                assert result is not None
                assert result.brief == expected
                assert result.text.endswith("原始文字")
            else:
                assert result is None
