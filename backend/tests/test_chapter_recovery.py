"""分章校验失败只汇编已校验主题，不重发和伪造整场结论。"""

import asyncio
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import pytest

from finintel.db.models import Task
from finintel.runtime.service import TaskDraft
from finintel.timeline.coverage import Coverage
from finintel.timeline.hierarchy import SummaryNode
from finintel.timeline.summary_plan import Pending, resolve_node, settled_failures


@pytest.mark.parametrize("state", ["unknown", "reserved", "submitted", "settled"])
def test_chapter_fallback(state: str) -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="summary",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "branch": "b"},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="FAILED",
        control_reason="ANALYSIS_FAILED",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )
    db = AsyncMock()
    row = (
        task.id,
        "settled",
        {"finish_reason": "stop"},
        "reported",
        {"side_effect_state": "none"},
        None,
    )
    db.execute.return_value = [row, (task.id, state, *row[2:])]
    truncated, invalid = asyncio.run(settled_failures(db, [task]))
    assert not truncated
    assert invalid == ({key} if state == "settled" else set())
    payload = {"timeline": [{"heading": "主题", "summary": "原文摘要", "anchor_refs": ["a"]}]}
    for root in (True, False):
        output = resolve_node(
            Mock(spec=Coverage),
            draft,
            SummaryNode((), payload, root),
            {key: task},
            truncated,
            [],
            invalid=invalid,
        )
        if root or state != "settled":
            assert isinstance(output, Pending)
        else:
            assert isinstance(output, dict)
            assert output["brief_anchor_refs"] == ["a"]
            assert output["brief"] == "原文摘要"
            assert "未通过校验" in output["limitations"][-1]


def test_unexecuted_two_topic_node_splits_before_call() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="summary",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "page": 2},
    )
    lines = (
        Mock(anchor_id="a", text="甲" * 160),
        Mock(anchor_id="b", text="乙" * 160),
    )
    payload = {
        "timeline": [
            {"heading": "前段", "summary": "前段摘要", "anchor_refs": ["a"], "state": "closed"},
            {"heading": "后段", "summary": "后段摘要", "anchor_refs": ["b"], "state": "closed"},
        ],
        "coverage_notes": [],
    }
    coverage = Mock(spec=Coverage)
    coverage.content_id = uuid4()
    coverage.lines = lines
    pending = resolve_node(
        coverage,
        draft,
        SummaryNode(lines, payload, False),
        {},
        set(),
        [],
    )
    assert isinstance(pending, Pending)
    assert pending.job.semantic_inputs.get("branch")
    assert pending.job.idempotency_key() != draft.idempotency_key()


@pytest.mark.parametrize("side_effect_state", ["none", "confirmed"])
def test_settled_invalid_chapter_uses_validated_timeline_fallback(
    side_effect_state: str,
) -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="summary",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "branch": "invalid"},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="FAILED",
        control_reason="INVALID_ANALYSIS",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )
    db = AsyncMock()
    db.execute.return_value = [
        (
            task.id,
            "settled",
            {"finish_reason": "stop"},
            "reported",
            {"side_effect_state": side_effect_state},
            None,
        )
    ]
    truncated, invalid = asyncio.run(settled_failures(db, [task]))
    assert not truncated
    assert invalid == {key}
    output = resolve_node(
        Mock(spec=Coverage),
        draft,
        SummaryNode(
            (), {"timeline": [{"heading": "主题", "summary": "原文", "anchor_refs": ["a"]}]}, False
        ),
        {key: task},
        truncated,
        [],
        invalid=invalid,
    )
    assert isinstance(output, dict)
    assert output["brief_anchor_refs"] == ["a"]


def test_settled_truncation_then_invalid_chapter_uses_local_excerpt() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="summary",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "page": 5},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="FAILED",
        control_reason="ANALYSIS_FAILED",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )
    error = {"side_effect_state": "confirmed"}
    db = AsyncMock()
    db.execute.return_value = [
        (task.id, "settled", {"finish_reason": "length"}, "reported", error, None),
        (task.id, "settled", {"finish_reason": "stop"}, "reported", error, None),
    ]

    truncated, invalid = asyncio.run(settled_failures(db, [task]))

    # 修复轮已返回 stop：以最终不可用响应为准，不能再把同一任务留在
    # truncated 与 invalid 中互相抵消，导致后续扫描没有可执行计划。
    assert not truncated
    assert invalid == {key}
    output = resolve_node(
        Mock(spec=Coverage),
        draft,
        SummaryNode(
            (), {"timeline": [{"heading": "主题", "summary": "原文", "anchor_refs": ["a"]}]}, False
        ),
        {key: task},
        truncated,
        [],
        invalid=invalid,
    )
    assert isinstance(output, dict)
    assert output["brief_anchor_refs"] == ["a"]
    assert "未通过校验" in output["limitations"][-1]


def test_settled_publication_failure_can_use_local_chapter_excerpt() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="summary",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "branch": "publication"},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="FAILED",
        control_reason="PUBLICATION_FAILED",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )
    result = Mock()
    result.all.return_value = [(task.id, 1, "VALIDATED", "settled", "reported")]
    db = AsyncMock()
    db.execute.side_effect = [[], result]
    truncated, invalid = asyncio.run(settled_failures(db, [task]))
    assert not truncated
    assert invalid == {key}


def test_reconciled_unknown_response_uses_local_chapter_excerpt() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="summary",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "branch": "reconciled"},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="FAILED",
        control_reason="ANALYSIS_FAILED",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )
    db = AsyncMock()
    db.execute.return_value = [
        (
            task.id,
            "settled",
            {"finish_reason": None},
            "reconciled",
            {"side_effect_state": "unknown"},
            None,
        )
    ]
    truncated, invalid = asyncio.run(settled_failures(db, [task]))
    assert not truncated
    assert invalid == {key}


def test_reconciled_retry_waiting_chapter_also_uses_local_excerpt() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="summary",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "branch": "waiting-reconciled"},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="RETRY_WAITING",
        control_reason="unknown_external_side_effect",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )
    db = AsyncMock()
    db.execute.return_value = [
        (task.id, "settled", {}, "reconciled", {"side_effect_state": "unknown"}, None)
    ]
    truncated, invalid = asyncio.run(settled_failures(db, [task]))
    assert not truncated
    assert invalid == {key}


def test_settled_invalid_edition_is_not_blocked_as_terminal_failure() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="transcript_final_v1",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "page": 9, "edition": "综述"},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="FAILED",
        control_reason="ANALYSIS_FAILED",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )
    error = {"side_effect_state": "confirmed"}
    db = AsyncMock()
    db.execute.return_value = [
        (task.id, "settled", {"finish_reason": "length"}, "reported", error, None),
        (task.id, "settled", {"finish_reason": "stop"}, "reported", error, None),
    ]

    truncated, invalid = asyncio.run(settled_failures(db, [task]))

    assert not truncated
    assert invalid == {key}


def test_reconciled_edition_response_uses_local_fallback() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="transcript_final_v1",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "page": 9, "edition": "综述"},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="FAILED",
        control_reason="ANALYSIS_FAILED",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )
    db = AsyncMock()
    db.execute.return_value = [
        (task.id, "settled", {}, "reconciled", {"side_effect_state": "unknown"}, None)
    ]

    truncated, invalid = asyncio.run(settled_failures(db, [task]))

    assert not truncated
    assert invalid == {key}


def test_settled_invalid_merge_uses_validated_children_without_resend() -> None:
    draft = TaskDraft(
        kind="live.summary",
        queue="batch_analysis",
        workflow_key="transcript_final_v1",
        workflow_version="1",
        scope_key=str(uuid4()),
        node_id="PT-010",
        config_signature="v",
        semantic_inputs={"code": "PT-010", "page": 8, "branch": "merge"},
    )
    key = draft.idempotency_key()
    task = Task(
        id=uuid4(),
        kind=draft.kind,
        state="FAILED",
        control_reason="INVALID_ANALYSIS",
        input_manifest={"semantic_inputs": draft.semantic_inputs},
        idempotency_key=key,
    )

    output = resolve_node(
        Mock(spec=Coverage),
        draft,
        SummaryNode(
            (),
            {"timeline": [{"heading": "子主题", "summary": "已校验摘要", "anchor_refs": ["a"]}]},
            False,
        ),
        {key: task},
        set(),
        [],
        merged_input=True,
        invalid={key},
    )

    assert isinstance(output, dict)
    assert output["brief"] == "已校验摘要"
    assert output["sections"][0]["anchor_refs"] == ["a"]
    assert "未通过校验" in output["limitations"][-1]
