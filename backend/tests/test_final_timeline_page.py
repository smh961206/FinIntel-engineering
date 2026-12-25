import asyncio
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock
from uuid import uuid4

import pytest

from finintel.ai.errors import SemanticValidationError
from finintel.ai.models import ApprovalSet, PromptAnchor, PromptEnvelope, RunMode
from finintel.ai.resources import AIResources
from finintel.ai.tools import ToolRegistry
from finintel.ai.validation import OutputValidator, SemanticContext
from finintel.db.models import Task
from finintel.runtime.service import TaskDraft
from finintel.timeline.coverage import Line
from finintel.timeline.page_recovery import (
    page_excerpt_draft,
    page_revision_draft,
    recover_page_draft,
)
from finintel.timeline.review import legacy_page_payload
from finintel.timeline.transcript_final import excerpt_page, page_payload

ROOT = Path(__file__).resolve().parents[2]
NO_TOOLS = ApprovalSet(
    task_allowed_tools=frozenset(),
    user_authorized_tools=frozenset(),
    provider_capabilities=frozenset(),
)


def envelope(*anchors: PromptAnchor) -> PromptEnvelope:
    return PromptEnvelope(
        task_code="PT-004",
        mode=RunMode.PIPELINE,
        as_of=datetime.now(UTC),
        knowledge_cutoff=None,
        payload={},
        anchors=anchors,
    )


def line(start: int, end: int, text: str) -> Line:
    return Line(
        anchor_id=uuid4(),
        raw_version_id=uuid4(),
        corrected_version_id=None,
        start_ms=start,
        end_ms=end,
        precision="PTS",
        raw_text=text,
        text=text,
    )


def check(output: dict[str, Any], env: PromptEnvelope) -> None:
    OutputValidator(AIResources(ROOT), ToolRegistry(AIResources(ROOT))).semantic(
        "PT-004",
        output,
        SemanticContext(env, None, NO_TOOLS),
        schema_path="schemas/ai/timeline-final.schema.json",
    )


def test_runtime_requires_ordered_closed_page() -> None:
    first = PromptAnchor(ref="a", text="甲", location={"start_ms": 0, "end_ms": 10})
    second = PromptAnchor(ref="b", text="乙", location={"start_ms": 10, "end_ms": 20})
    env = envelope(first, second)
    closed = {
        "entries": [
            {
                "heading": "主题",
                "summary": "覆盖两段",
                "anchor_refs": ["a", "b"],
                "state": "closed",
            }
        ],
        "coverage_notes": [],
    }
    check(closed, env)
    with pytest.raises(SemanticValidationError, match="有序闭合"):
        check({**closed, "entries": [{**closed["entries"][0], "anchor_refs": ["a"]}]}, env)
    with pytest.raises(SemanticValidationError, match="有序闭合"):
        check({**closed, "entries": [{**closed["entries"][0], "state": "open"}]}, env)


def test_runtime_rejects_theme_across_gap() -> None:
    first = PromptAnchor(ref="a", text="甲", location={"start_ms": 0, "end_ms": 10})
    second = PromptAnchor(ref="b", text="乙", location={"start_ms": 20, "end_ms": 30})
    env = envelope(first, second)
    crossed = {
        "entries": [
            {
                "heading": "跨缺口",
                "summary": "不应合并",
                "anchor_refs": ["a", "b"],
                "state": "closed",
            }
        ],
        "coverage_notes": [],
    }
    with pytest.raises(SemanticValidationError, match="缺失区间"):
        check(crossed, env)
    split = {
        "entries": [
            {**crossed["entries"][0], "anchor_refs": ["a"]},
            {**crossed["entries"][0], "heading": "后段", "anchor_refs": ["b"]},
        ],
        "coverage_notes": [],
    }
    check(split, env)


def test_runtime_accepts_multiple_big_topics_inside_one_interval() -> None:
    anchors = tuple(
        PromptAnchor(ref=ref, text=text, location={"start_ms": start, "end_ms": end})
        for ref, text, start, end in (
            ("a", "甲", 0, 10),
            ("b", "乙", 10, 20),
            ("c", "丙", 20, 30),
            ("d", "丁", 30, 40),
        )
    )
    output = {
        "entries": [
            {
                "heading": "大主题一",
                "summary": "前两段",
                "anchor_refs": ["a", "b"],
                "state": "closed",
            },
            {
                "heading": "大主题二",
                "summary": "后两段",
                "anchor_refs": ["c", "d"],
                "state": "closed",
            },
        ],
        "coverage_notes": [],
    }
    check(output, envelope(*anchors))


def test_page_guidance_groups_big_topics_without_forcing_one_entry_per_interval() -> None:
    lines = (
        line(0, 10, "甲"),
        line(10, 20, "乙"),
        line(30, 40, "丙"),
        line(40, 50, "丁"),
    )
    payload = page_payload(lines)
    requirements = payload["requirements"]
    assert len(payload["continuous_groups"]) == 2
    assert "恰好2条" not in requirements
    assert "不得跨区间合并主题" in requirements
    assert "大主题" in requirements


def test_legacy_page_payload_rebuilds_frozen_host_requirements() -> None:
    lines = (line(0, 10, "甲"), line(20, 30, "乙"))
    current = page_payload(lines)
    legacy = legacy_page_payload(current)
    assert legacy["continuous_groups"] == current["continuous_groups"]
    assert legacy["ordered_segments"] == current["ordered_segments"]
    assert "恰好2条 entries" in legacy["requirements"]
    assert "严禁跨组" in legacy["requirements"]
    assert "大主题" not in legacy["requirements"]


def test_excerpt_page_keeps_continuous_groups() -> None:
    lines = (line(0, 10, "前段"), line(20, 30, "后段"))
    output = excerpt_page(lines)
    assert [entry["anchor_refs"] for entry in output["entries"]] == [
        [str(lines[0].anchor_id)],
        [str(lines[1].anchor_id)],
    ]
    assert all(entry["state"] == "closed" for entry in output["entries"])
    assert all(entry["heading"] == "逐字稿摘录" for entry in output["entries"])
    assert output["coverage_notes"] == ["SETTLED_ANALYSIS_FAILED"]


def test_page_recovery_drafts_change_identity_only() -> None:
    failed = uuid4()
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="transcript_final_v1",
        workflow_version="1",
        scope_key="session",
        node_id="PT-004",
        semantic_inputs={"code": "PT-004", "page": 1, "digest": "abc"},
        config_signature="live-analysis-tree-v4",
        external_side_effects=True,
    )
    revision = page_revision_draft(draft, failed)
    excerpt = page_excerpt_draft(draft, failed)
    assert revision.idempotency_key() != draft.idempotency_key()
    assert excerpt.idempotency_key() != revision.idempotency_key()
    assert revision.external_side_effects is True
    assert excerpt.external_side_effects is False
    assert revision.semantic_inputs["page_after"] == str(failed)
    assert excerpt.semantic_inputs["page_excerpt_after"] == str(failed)


def test_settled_page_publication_failure_uses_local_excerpt() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="transcript_final_v1",
        workflow_version="1",
        scope_key="session",
        node_id="PT-004",
        semantic_inputs={"code": "PT-004", "page": 1, "digest": "abc"},
        config_signature="live-analysis-tree-v4",
        external_side_effects=True,
    )
    original = Task(
        id=uuid4(),
        kind="live.summary",
        state="FAILED",
        control_reason="PUBLICATION_FAILED",
        idempotency_key=draft.idempotency_key(),
        input_manifest={"semantic_inputs": draft.semantic_inputs},
    )
    db = AsyncMock()
    db.scalar.side_effect = [original, "VALIDATED"]
    result = MagicMock()
    result.all.return_value = [("settled", "reported")]
    db.execute.return_value = result
    recovered = asyncio.run(recover_page_draft(db, draft))
    assert recovered.external_side_effects is False
    assert recovered.semantic_inputs["page_excerpt_after"] == str(original.id)


def test_preflight_invalid_page_recovers_without_model_or_reservation() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="transcript_final_v1",
        workflow_version="1",
        scope_key="session",
        node_id="PT-004",
        semantic_inputs={"code": "PT-004", "page": 0, "digest": "abc"},
        config_signature="live-analysis-tree-v4",
        external_side_effects=True,
    )
    original = Task(
        id=uuid4(),
        kind="live.summary",
        state="FAILED",
        control_reason="INVALID_ANALYSIS",
        idempotency_key=draft.idempotency_key(),
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        result_manifest={
            "failure": {
                "code": "INVALID_ANALYSIS",
                "side_effect_state": "none",
                "retryable": False,
            }
        },
    )
    db = AsyncMock()
    db.scalar.side_effect = [original, None]
    result = MagicMock()
    result.all.return_value = []
    db.execute.return_value = result
    recovered = asyncio.run(recover_page_draft(db, draft))
    assert recovered.idempotency_key() != draft.idempotency_key()
    assert recovered.external_side_effects is True
    assert recovered.semantic_inputs["page_after"] == str(original.id)


@pytest.mark.parametrize(
    ("side_effect_state", "usage"),
    [
        ("confirmed", []),
        ("unknown", []),
        ("none", [("reserved", None)]),
    ],
)
def test_invalid_page_recovery_requires_proven_zero_side_effect(
    side_effect_state: str, usage: list[tuple[str, str | None]]
) -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="transcript_final_v1",
        workflow_version="1",
        scope_key="session",
        node_id="PT-004",
        semantic_inputs={"code": "PT-004", "page": 0, "digest": "abc"},
        config_signature="live-analysis-tree-v4",
        external_side_effects=True,
    )
    original = Task(
        id=uuid4(),
        kind="live.summary",
        state="FAILED",
        control_reason="INVALID_ANALYSIS",
        idempotency_key=draft.idempotency_key(),
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        result_manifest={
            "failure": {
                "code": "INVALID_ANALYSIS",
                "side_effect_state": side_effect_state,
                "retryable": False,
            }
        },
    )
    db = AsyncMock()
    db.scalar.side_effect = [original, None]
    result = MagicMock()
    result.all.return_value = usage
    db.execute.return_value = result
    assert asyncio.run(recover_page_draft(db, draft)) == draft
