from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

import pytest

from finintel.ai.errors import SemanticValidationError
from finintel.ai.models import ApprovalSet, PromptAnchor, PromptEnvelope, RunMode
from finintel.ai.prompt_governance import (
    SINGLE_LIVE_WINDOW_MARKER,
    SINGLE_LIVE_WINDOW_POLICY,
    SINGLE_LIVE_WINDOW_REQUIREMENTS,
    candidate_owns_business_rules,
)
from finintel.ai.resources import AIResources
from finintel.ai.tools import ToolRegistry
from finintel.ai.validation import OutputValidator, SemanticContext
from finintel.timeline.delta import Batch, Evidence, reduce_delta
from finintel.timeline.live_summary import single_live_window_payload

ROOT = Path(__file__).resolve().parents[2]


def output(*operations: dict[str, object]) -> dict[str, object]:
    return {"base_version_ref": None, "operations": list(operations), "continuity_notes": []}


def append(refs: list[str], state: str = "closed") -> dict[str, object]:
    return {
        "op": "APPEND",
        "local_key": "window",
        "entry": {
            "heading": "整窗市场回顾",
            "summary": "主播回顾市场变化并说明后续观察条件。",
            "anchor_refs": refs,
            "state": state,
        },
    }


def validate(value: dict[str, object]) -> None:
    resources = AIResources(ROOT)
    envelope = PromptEnvelope(
        task_code="PT-003",
        mode=RunMode.PIPELINE,
        as_of=datetime(2026, 12, 23, tzinfo=UTC),
        knowledge_cutoff=None,
        anchors=(
            PromptAnchor(ref="a1", text="市场回调后需要观察成交变化。", location={}),
            PromptAnchor(ref="a2", text="主播提示不要追逐短期反弹。", location={}),
        ),
        payload={
            "allowed_operations": ["APPEND"],
            "window_output_policy": SINGLE_LIVE_WINDOW_POLICY,
        },
    )
    OutputValidator(resources, ToolRegistry(resources)).semantic(
        "PT-003",
        value,
        SemanticContext(
            envelope,
            None,
            ApprovalSet(
                task_allowed_tools=frozenset(),
                user_authorized_tools=frozenset(),
                provider_capabilities=frozenset(),
            ),
        ),
        schema_path="schemas/ai/timeline-delta.schema.json",
    )


def test_single_window_accepts_one_closed_append_covering_every_anchor() -> None:
    validate(output(append(["a1", "a2"])))


@pytest.mark.parametrize(
    ("value", "code"),
    [
        (output(append(["a1"]), append(["a2"])), "window_single_append"),
        (
            output(
                {
                    "op": "UPDATE",
                    "entry_ref": "old",
                    "entry": append(["a1", "a2"], "open")["entry"],
                }
            ),
            "window_single_append",
        ),
        (output(append(["a1", "a2"], "open")), "window_closed_entry"),
    ],
)
def test_single_window_rejects_multiple_or_revisable_units(
    value: dict[str, object], code: str
) -> None:
    with pytest.raises(SemanticValidationError, match=code):
        validate(value)


def test_single_window_policy_overrides_old_published_rules_and_keeps_compatibility() -> None:
    payload = {
        "allowed_operations": ["APPEND", "UPDATE", "EXTEND"],
        "requirements": "旧业务要求",
    }
    legacy = single_live_window_payload(payload, "旧的长窗口提示词")
    assert legacy["allowed_operations"] == ["APPEND"]
    assert legacy["window_output_policy"] == SINGLE_LIVE_WINDOW_POLICY
    assert legacy["requirements"] == f"旧业务要求\n{SINGLE_LIVE_WINDOW_REQUIREMENTS}"

    current = single_live_window_payload({}, f"{SINGLE_LIVE_WINDOW_MARKER}，只概括整窗。")
    assert current["allowed_operations"] == ["APPEND"]
    assert "requirements" not in current


def test_source_prompt_owns_the_single_window_protocol() -> None:
    resources = AIResources(ROOT)
    template = resources.manifest.template("PT-003")
    body = resources.path(template.path).read_text(encoding="utf-8")
    assert template.version == "1.3.3"
    assert candidate_owns_business_rules("PT-003", body, {})
    assert candidate_owns_business_rules("PT-003", body.replace("整段主线", "整窗主线"), {})
    assert not candidate_owns_business_rules("PT-003", body.replace("整段主线", ""), {})
    assert SINGLE_LIVE_WINDOW_MARKER in body
    assert 'allowed_operations` 只能为 `["APPEND"]`' in body


def test_one_validated_append_reduces_to_one_closed_timeline_unit() -> None:
    anchors = (uuid4(), uuid4())
    refs = {
        anchors[0]: Evidence(uuid4(), 1, 0, 30_000),
        anchors[1]: Evidence(uuid4(), 1, 30_000, 60_000),
    }
    data = Batch(
        session_id=uuid4(),
        fence=1,
        anchor_ids=anchors,
        delta=output(append([str(item) for item in anchors])),
    )
    entries, mapping = reduce_delta((), data, refs)
    assert mapping == {}
    assert len(entries) == 1
    assert entries[0].anchors == anchors
    assert entries[0].state == "closed"
