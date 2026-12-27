from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from finintel.ai.errors import SchemaValidationError, SemanticValidationError, StrictJSONError
from finintel.ai.models import (
    ApprovalSet,
    PromptAnchor,
    PromptEnvelope,
    PromptEvidence,
    RunMode,
)
from finintel.ai.resources import AIResources
from finintel.ai.strict_json import parse_strict_json
from finintel.ai.tools import ToolRegistry
from finintel.ai.validation import OutputValidator, SemanticContext

ROOT = Path(__file__).resolve().parents[2]


def validator() -> OutputValidator:
    resources = AIResources(ROOT)
    return OutputValidator(resources, ToolRegistry(resources))


def approvals() -> ApprovalSet:
    return ApprovalSet(
        task_allowed_tools=frozenset({"resolve_security", "calculate"}),
        planning_tools=frozenset({"search_web"}),
        user_authorized_tools=frozenset({"resolve_security", "calculate", "search_web"}),
        provider_capabilities=frozenset({"knowledge", "compute", "search", "fetch", "financial"}),
    )


def test_strict_json_rejects_duplicate_keys_and_non_finite_numbers() -> None:
    with pytest.raises(StrictJSONError, match="duplicate"):
        parse_strict_json('{"x":1,"x":2}')
    with pytest.raises(StrictJSONError, match="non-finite"):
        parse_strict_json('{"x":NaN}')
    with pytest.raises(StrictJSONError, match="non-finite"):
        parse_strict_json('{"x":1e999}')


def test_schema_validator_rejects_extra_fields() -> None:
    with pytest.raises(SchemaValidationError, match="Additional"):
        validator().parse(
            '{"sections":[],"limitations":[],"followups":[],"fabricated":1}',
            schema_path="schemas/ai/answer.schema.json",
        )


def test_semantic_validator_rejects_fake_anchor() -> None:
    envelope = PromptEnvelope(
        task_code="PT-020",
        mode=RunMode.KNOWLEDGE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 1, 1, tzinfo=UTC),
        payload={"question": "成交量如何？", "retrieval_results": []},
        anchors=(PromptAnchor(ref="a1", text="成交量需要观察", location={}),),
    )
    output = {
        "sections": [
            {
                "heading": "观点",
                "text": "需要观察成交量",
                "anchor_refs": ["fake"],
                "evidence_refs": [],
                "kind": "creator_statement",
            }
        ],
        "limitations": [],
        "followups": [],
    }
    with pytest.raises(SemanticValidationError, match="unknown_ref"):
        validator().semantic(
            "PT-020",
            output,
            SemanticContext(
                envelope=envelope,
                base_version_ref=None,
                approvals=approvals(),
            ),
            schema_path="schemas/ai/answer.schema.json",
        )


def test_transcript_edits_must_replay_and_preserve_numbers() -> None:
    envelope = PromptEnvelope(
        task_code="PT-001",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=None,
        payload={
            "segments": [
                {"segment_ref": "s1", "raw_text": "上涨2%。"},
            ]
        },
    )
    output = {
        "segments": [
            {
                "segment_ref": "s1",
                "corrected_text": "上涨20%。",
                "edits": [],
                "uncertain_terms": [],
            }
        ]
    }
    with pytest.raises(SemanticValidationError, match="unsupported_numeric_correction"):
        validator().semantic(
            "PT-001",
            output,
            SemanticContext(envelope=envelope, base_version_ref=None, approvals=approvals()),
            schema_path="schemas/ai/transcript-correction.schema.json",
        )


def test_verification_rejects_future_and_missing_evidence() -> None:
    envelope = PromptEnvelope(
        task_code="PT-009",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 1, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 1, 1, tzinfo=UTC),
        payload={"claim_ref": "c1", "claim": {"statement": "示例"}, "verification_mode": "as_of"},
        evidence=(
            PromptEvidence(
                ref="ev1",
                text="事后公告",
                metadata={"published_at": "2026-01-02T00:00:00Z"},
            ),
        ),
    )
    output = {
        "claim_ref": "c1",
        "mode": "as_of",
        "verdict": "confirmed",
        "reason": "公告支持",
        "supporting_evidence_refs": ["ev1"],
        "opposing_evidence_refs": [],
        "limitations": [],
    }
    with pytest.raises(SemanticValidationError, match="future_evidence"):
        validator().semantic(
            "PT-009",
            output,
            SemanticContext(envelope=envelope, base_version_ref=None, approvals=approvals()),
            schema_path="schemas/ai/verification-result.schema.json",
        )


def test_semantic_time_checks_use_knowledge_cutoff_not_as_of() -> None:
    envelope = PromptEnvelope(
        task_code="PT-020",
        mode=RunMode.KNOWLEDGE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 1, 1, tzinfo=UTC),
        payload={"question": "示例", "retrieval_results": []},
    )
    with pytest.raises(SemanticValidationError, match="future_evidence"):
        validator().semantic(
            "PT-020",
            {
                "sections": [],
                "limitations": [],
                "followups": [],
                "event_at": "2026-01-01T12:00:00Z",
            },
            SemanticContext(
                envelope=envelope,
                base_version_ref=None,
                approvals=approvals(),
            ),
            schema_path="schemas/ai/answer.schema.json",
        )


def test_prediction_review_conflicts_with_deterministic_program_outcome() -> None:
    envelope = PromptEnvelope(
        task_code="PT-015",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 1, 2, tzinfo=UTC),
        payload={"prediction_ref": "p1"},
    )
    with pytest.raises(SemanticValidationError, match="calculation_conflict"):
        validator().semantic(
            "PT-015",
            {
                "prediction_ref": "p1",
                "calculation_ref": None,
                "suggested_outcome": "fulfilled",
                "explanation": "模型建议",
                "evidence_refs": [],
                "limitations": [],
            },
            SemanticContext(
                envelope=envelope,
                base_version_ref=None,
                approvals=approvals(),
                program_outcome="not_fulfilled",
            ),
            schema_path="schemas/ai/prediction-review.schema.json",
        )


def test_live_summary_semantics_participate_in_model_repair() -> None:
    envelope = PromptEnvelope(
        task_code="PT-010",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 1, tzinfo=UTC),
        knowledge_cutoff=None,
        payload={
            "timeline": [
                {"heading": "甲", "summary": "第一段", "anchor_refs": ["a1"]},
                {"heading": "乙", "summary": "第二段", "anchor_refs": ["a2"]},
            ]
        },
        anchors=(
            PromptAnchor(ref="a1", text="第一段原文", location={}),
            PromptAnchor(ref="a2", text="第二段原文", location={}),
        ),
    )
    output: dict[str, Any] = {
        "title": "主题",
        "brief": "概述",
        "brief_anchor_refs": ["a1"],
        "brief_evidence_refs": [],
        "sections": [
            {
                "heading": "甲",
                "text": "第一段概括",
                "kind": "creator_statement",
                "anchor_refs": ["a1"],
                "evidence_refs": [],
            }
        ],
        "limitations": [],
    }
    with pytest.raises(SemanticValidationError, match="uncited_timeline"):
        validator().semantic(
            "PT-010",
            output,
            SemanticContext(envelope=envelope, base_version_ref=None, approvals=approvals()),
            schema_path="schemas/ai/report.schema.json",
        )
    output["sections"].append(
        {
            "heading": "乙",
            "text": "第二段概括",
            "kind": "creator_statement",
            "anchor_refs": ["a2"],
            "evidence_refs": [],
        }
    )
    validator().semantic(
        "PT-010",
        output,
        SemanticContext(envelope=envelope, base_version_ref=None, approvals=approvals()),
        schema_path="schemas/ai/report.schema.json",
    )


def test_reading_layout_semantics_participate_in_model_repair() -> None:
    envelope = PromptEnvelope(
        task_code="PT-026",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=None,
        payload={
            "candidates": [
                {"boundary_ref": "s1:3", "kind": "terminal", "required": False},
                {"boundary_ref": "s1:12", "kind": "fragment", "required": True},
            ],
            "boundary_refs": ["s1:3", "s1:12"],
        },
    )
    context = SemanticContext(
        envelope=envelope,
        base_version_ref=None,
        approvals=approvals(),
    )
    with pytest.raises(SemanticValidationError, match="missing_required_boundary"):
        validator().semantic(
            "PT-026",
            {"sentence_end_refs": ["s1:3"], "paragraph_end_refs": []},
            context,
            schema_path="schemas/ai/transcript-reading-boundaries.schema.json",
        )
    validator().semantic(
        "PT-026",
        {
            "sentence_end_refs": ["s1:3", "s1:12"],
            "paragraph_end_refs": ["s1:12"],
        },
        context,
        schema_path="schemas/ai/transcript-reading-boundaries.schema.json",
    )


def test_reading_layout_repair_rejects_clause_as_complete_sentence() -> None:
    envelope = PromptEnvelope(
        task_code="PT-026",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=None,
        payload={
            "candidates": [
                {"boundary_ref": "s0:10", "kind": "clause", "required": False},
                {"boundary_ref": "s1:8", "kind": "terminal", "required": True},
            ],
            "boundary_refs": ["s0:10", "s1:8"],
        },
    )
    context = SemanticContext(
        envelope=envelope,
        base_version_ref=None,
        approvals=approvals(),
    )
    with pytest.raises(SemanticValidationError, match="complete_sentence_boundary"):
        validator().semantic(
            "PT-026",
            {"sentence_end_refs": ["s0:10", "s1:8"], "paragraph_end_refs": ["s1:8"]},
            context,
            schema_path="schemas/ai/transcript-reading-boundaries.schema.json",
        )


def test_live_timeline_delta_domain_errors_participate_in_model_repair() -> None:
    envelope = PromptEnvelope(
        task_code="PT-003",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=None,
        payload={"allowed_operations": ["APPEND"]},
        anchors=(
            PromptAnchor(ref="a", text="第一段", location={}),
            PromptAnchor(ref="b", text="第二段", location={}),
        ),
    )
    context = SemanticContext(envelope, "base", approvals())
    valid: dict[str, Any] = {
        "base_version_ref": "base",
        "operations": [
            {
                "op": "APPEND",
                "local_key": "topic-1",
                "entry": {
                    "heading": "主题",
                    "summary": "两段属于同一主题",
                    "anchor_refs": ["a", "b"],
                    "state": "closed",
                },
            }
        ],
        "continuity_notes": [],
    }
    validator().semantic(
        "PT-003", valid, context, schema_path="schemas/ai/timeline-delta.schema.json"
    )

    missing = {
        **valid,
        "operations": [
            {
                **valid["operations"][0],
                "entry": {**valid["operations"][0]["entry"], "anchor_refs": ["a"]},
            }
        ],
    }
    with pytest.raises(SemanticValidationError, match="完整且仅引用一次"):
        validator().semantic(
            "PT-003", missing, context, schema_path="schemas/ai/timeline-delta.schema.json"
        )

    duplicate = {
        **valid,
        "operations": [
            {
                **valid["operations"][0],
                "entry": {**valid["operations"][0]["entry"], "anchor_refs": ["a", "a"]},
            }
        ],
    }
    with pytest.raises(SemanticValidationError, match="完整且仅引用一次"):
        validator().semantic(
            "PT-003", duplicate, context, schema_path="schemas/ai/timeline-delta.schema.json"
        )

    disallowed = {
        **valid,
        "operations": [{**valid["operations"][0], "op": "UPDATE", "entry_ref": "old"}],
    }
    with pytest.raises(SemanticValidationError, match="不允许该时间轴操作"):
        validator().semantic(
            "PT-003", disallowed, context, schema_path="schemas/ai/timeline-delta.schema.json"
        )


def test_research_plan_rejects_unregistered_tool() -> None:
    envelope = PromptEnvelope(
        task_code="PT-023",
        mode=RunMode.DEEP,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=datetime(2026, 1, 1, tzinfo=UTC),
        payload={"question": "研究", "scope": {}},
    )
    output = {
        "goal": "研究",
        "steps": [
            {
                "local_key": "q1",
                "goal": "执行任意代码",
                "tool_name": "exec_shell",
                "arguments": {},
                "depends_on": [],
            }
        ],
        "limitations": [],
    }
    with pytest.raises(SemanticValidationError, match="invalid_tool_plan"):
        validator().semantic(
            "PT-023",
            output,
            SemanticContext(
                envelope=envelope,
                base_version_ref=None,
                approvals=ApprovalSet(
                    task_allowed_tools=frozenset(),
                    planning_tools=frozenset({"search_web"}),
                    user_authorized_tools=frozenset({"search_web"}),
                    provider_capabilities=frozenset({"search", "fetch"}),
                ),
            ),
            schema_path="schemas/ai/research-plan.schema.json",
        )


def test_partial_report_requires_anchor_and_limitations() -> None:
    envelope = PromptEnvelope(
        task_code="PT-027",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 2, tzinfo=UTC),
        knowledge_cutoff=None,
        payload={"content_meta": {"partial": True}, "timeline": [], "coverage": {}},
        anchors=(PromptAnchor(ref="a1", text="当前只取得开头片段。", location={}),),
    )
    output = {
        "title": "直播摘录（部分报告）",
        "brief": "当前只取得开头片段。",
        "brief_anchor_refs": ["a1"],
        "brief_evidence_refs": [],
        "sections": [
            {
                "heading": "开头 · 原稿",
                "text": "当前只取得开头片段。",
                "anchor_refs": ["a1"],
                "evidence_refs": [],
                "kind": "creator_statement",
            }
        ],
        "limitations": ["其余范围尚未覆盖，这不是最终整场报告。"],
    }
    context = SemanticContext(envelope=envelope, base_version_ref=None, approvals=approvals())
    validator().semantic("PT-027", output, context, schema_path="schemas/ai/report.schema.json")

    missing = {**output, "limitations": []}
    with pytest.raises(SemanticValidationError, match="部分报告必须说明覆盖范围或尚缺内容"):
        validator().semantic(
            "PT-027", missing, context, schema_path="schemas/ai/report.schema.json"
        )


@pytest.mark.parametrize("field", ["final_transcript", "chapters"])
def test_compact_summary_rejects_verbatim_material_in_repair_and_review(field: str) -> None:
    from finintel.ai.prompt_review import validate_domain

    text = "校对后与原始语音不同的内容"
    envelope = PromptEnvelope(
        task_code="PT-010",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 1, 1, tzinfo=UTC),
        knowledge_cutoff=None,
        payload={
            "edition": "详述",
            "timeline": [{"heading": "主题", "anchor_refs": ["s1"]}],
            field: [{"ref": "s1", "text": text}] if field == "final_transcript" else [text],
        },
        anchors=(PromptAnchor(ref="s1", text="未校对原文", location={}),),
    )
    output = {
        "title": "供需变化",
        "brief": "讨论市场需求",
        "brief_anchor_refs": ["s1"],
        "brief_evidence_refs": [],
        "sections": [
            {
                "heading": "详述｜观点｜条件",
                "text": text,
                "kind": "creator_statement",
                "anchor_refs": ["s1"],
                "evidence_refs": [],
            }
        ],
        "limitations": [],
    }
    with pytest.raises(SemanticValidationError, match="summary_edition"):
        validator().semantic(
            "PT-010",
            output,
            SemanticContext(envelope=envelope, base_version_ref=None, approvals=approvals()),
            schema_path="schemas/ai/report.schema.json",
        )
    with pytest.raises(ValueError, match="专题格式"):
        validate_domain("PT-010", envelope, output)


@pytest.mark.parametrize(
    ("raw", "hint"),
    [
        ('{"output":{"text":"}{"}', "缺少一个右花括号"),
        ('{"output":{}} }  ', "多出一个右花括号"),
        ('{"output":{}}{"decision":"refuse"}', "还有非空白内容"),
        ('{"output":{}}private', "还有非空白内容"),
    ],
)
def test_boundary_diagnostic_never_accepts_or_echoes_output(raw: str, hint: str) -> None:
    with pytest.raises(StrictJSONError, match=hint) as exc:
        parse_strict_json(raw)
    assert "private" not in str(exc.value)
    assert "column" in str(exc.value)


@pytest.mark.parametrize("raw", ['{"x":{"a":1', '{"x":[1', '{"x":1 "y":2}', '{"x":1,"x":2'])
def test_no_single_brace_diagnosis_for_other_failures(raw: str) -> None:
    with pytest.raises(StrictJSONError) as exc:
        parse_strict_json(raw)
    assert "右花括号" not in str(exc.value)
