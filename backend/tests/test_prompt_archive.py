"""提示词评测归档白名单。"""

from uuid import uuid4

import pytest

from finintel.db.models import Task
from finintel.live_policy import LIVE_REVIEW_KINDS
from finintel.runtime.exception_review import reviewable


@pytest.mark.parametrize("kind", LIVE_REVIEW_KINDS.values())
@pytest.mark.parametrize(
    ("reason", "side", "allowed"),
    [
        ("PROMPT_REVIEW_INCOMPLETE", "confirmed", True),
        ("PROMPT_REVIEW_SOURCE_UNAVAILABLE", "not_sent", True),
        ("PROMPT_REVIEW_INCOMPLETE", "unknown", False),
        ("PROMPT_REVIEW_INCOMPLETE", "submitted", False),
        ("PROMPT_REVIEW_PRIOR_USAGE", "confirmed", False),
        ("PROMPT_REVIEW_UNKNOWN_USAGE", "confirmed", False),
    ],
)
def test_review_archive(kind: str, reason: str, side: str, allowed: bool) -> None:
    task = Task(
        kind=kind,
        state="FAILED",
        content_id=uuid4(),
        control_reason=reason,
        result_manifest={"failure": {"code": reason, "side_effect_state": side}},
    )
    assert reviewable(task) is allowed
    task.state = "RUNNING"
    assert not reviewable(task)
    task.state = "FAILED"
    task.result_manifest["manual_reconciliation_required"] = True
    assert not reviewable(task)
    task.result_manifest = {}
    assert not reviewable(task)
